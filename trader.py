"""Автоторговля на Bybit (бессрочные контракты USDT, API v5).

Модуль ничего не знает ни про Telegram, ни про индикаторы: main.py передаёт ему готовый сигнал, а он проверяет
лимиты риска, считает объём, выставляет рыночный ордер сразу со стоп-лоссом и тейк-профитом (они хранятся на бирже и
сработают, даже если бот или телефон выключены) и ведёт журнал своих сделок в trader.json.

Ключи API берутся только из .env. В чат Telegram их вводить нельзя: переписка остаётся у Telegram навсегда.
"""

import hashlib
import hmac
import json
import logging
import os
import threading
import time
from datetime import datetime, timezone
from decimal import ROUND_DOWN, ROUND_HALF_UP, Decimal, InvalidOperation
from urllib.parse import urlencode

import requests

log = logging.getLogger("trader")

LIVE_URL = "https://api.bybit.com"
TEST_URL = "https://api-testnet.bybit.com"
RECV_WINDOW = "10000"          # на сколько мс запрос считается «свежим»; телефонные часы часто отстают
UA = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) SignalBot/1.0"}

SL_ATR = 1.5                   # стоп-лосс — столько ATR от цены входа (так же, как в сигнале)
TP_ATR = {1: 1.5, 2: 3.0}      # тейк 1 и тейк 2 из сигнала
MAX_DRIFT_ATR = 0.5            # если цена за время доставки сигнала ушла дальше, чем на столько ATR, не входим
MAX_DELAY = 600                # сигнал старше стольки секунд (с закрытия свечи) уже не торгуем
MAX_TRADES = 500               # столько записей хранится в trader.json
CLOSE_WAIT = 15 * 60           # сколько ждать закрытого PnL после исчезновения позиции, секунд
INSTR_TTL = 6 * 3600           # как долго помнить параметры контракта (шаг объёма и т.п.)

DEFAULTS = {"enabled": False, "amount": 10.0, "leverage": 1, "max_positions": 3, "daily_loss": 20.0, "tp": 2}

ERROR_HINTS = {
    10002: "часы на телефоне расходятся с биржей: включите автоматическое время",
    10003: "ключ API не найден или неверный",
    10004: "подпись не сошлась: проверьте BYBIT_API_SECRET",
    10005: "у ключа нет нужных прав",
    10006: "слишком много запросов, повторю позже",
    10010: "IP-адрес телефона не входит в список разрешённых для этого ключа",
    33004: "срок действия ключа API истёк",
    110007: "не хватает средств для ордера",
    110017: "позиции нет, закрывать нечего",
}


class TradeError(Exception):
    """Ошибка биржи или связи; code — retCode Bybit, если он был."""

    def __init__(self, message, code=None):
        super().__init__(message)
        self.code = code


class NetworkError(TradeError):
    """Нет связи: неизвестно, дошёл ли запрос до биржи."""


class Skip(Exception):
    """Сделку не открываем по правилам риска. Это не ошибка."""


class LimitHit(Skip):
    """Достигнут дневной лимит убытка: автоторговлю нужно выключить."""


def _f(x, default=0.0):
    try:
        return float(x)
    except (TypeError, ValueError):
        return default


def _dec(x):
    try:
        return Decimal(str(x))
    except InvalidOperation:
        raise Skip(f"странное число от биржи: {x!r}")


def plain(d):
    """Decimal → строка без экспоненты, без лишних нулей."""
    s = format(d.normalize(), "f")
    return s


def size_order(amount, leverage, price, ins):
    """Объём ордера в монетах: amount USDT маржи × плечо / цена, округлённый вниз до шага контракта.
    ins — параметры контракта: step, min_qty, max_qty, min_notional."""
    if price <= 0:
        raise Skip("нет цены для расчёта объёма")
    step = ins["step"]
    qty = (_dec(amount * leverage / price) / step).to_integral_value(ROUND_DOWN) * step
    if qty < ins["min_qty"]:
        need = ins["min_qty"] * _dec(price) / leverage
        raise Skip(f"сумма {amount:g} USDT при плече {leverage} даёт объём меньше минимального "
                   f"({plain(ins['min_qty'])}); нужно от {float(need):.2f} USDT")
    if qty * _dec(price) < ins["min_notional"]:
        need = ins["min_notional"] / leverage
        raise Skip(f"позиция меньше минимума биржи ({plain(ins['min_notional'])} USDT); нужно от {float(need):.2f} USDT")
    if ins["max_qty"] and qty > ins["max_qty"]:
        qty = ins["max_qty"]
    return qty


def make_levels(direction, price, atr, tp_choice, tick):
    """Стоп-лосс и тейк-профит от цены входа, округлённые до шага цены. Возвращает (sl, tp) как Decimal."""
    sgn = 1 if direction == "BUY" else -1
    p = _dec(price)
    raw_sl = p - sgn * _dec(SL_ATR * atr)
    raw_tp = p + sgn * _dec(TP_ATR[tp_choice] * atr)

    def snap(x):
        return (x / tick).to_integral_value(ROUND_HALF_UP) * tick

    sl, tp = snap(raw_sl), snap(raw_tp)
    ok = sl > 0 and ((sl < p < tp) if sgn == 1 else (tp < p < sl))
    if not ok:
        raise Skip("не получилось выставить стоп-лосс и тейк-профит: ATR слишком мал или цена слишком низкая")
    return sl, tp


def describe_key(info):
    """Разбирает ответ /v5/user/query-api: что умеет ключ. Что не удалось определить, остаётся None."""
    perms = info.get("permissions") if isinstance(info.get("permissions"), dict) else None
    flat = []
    if perms:
        for v in perms.values():
            if isinstance(v, list):
                flat += [str(x) for x in v]
    contract = perms.get("ContractTrade") if perms else None
    return {
        "read_only": bool(_f(info.get("readOnly"), 0)) if "readOnly" in info else None,
        "can_trade": bool(contract) if perms is not None else None,
        "can_withdraw": any("withdraw" in x.lower() for x in flat) if perms is not None else None,
        "ips": ",".join(info.get("ips") or []) if isinstance(info.get("ips"), list) else "",
        "expires": info.get("expiredAt") or None,
    }


class Trader:
    def __init__(self, path, key="", secret="", testnet=False, defaults=None, session=None,
                 clock=time.time, tz=timezone.utc):
        self.path = path
        self.key, self.secret = (key or "").strip(), (secret or "").strip()
        self.testnet = bool(testnet)
        self.base = TEST_URL if self.testnet else LIVE_URL
        self.http = session or requests.Session()
        self.clock, self.tz = clock, tz
        self.lock = threading.RLock()
        self._offset = 0                # поправка к часам телефона, мс
        self._synced = False
        self._instr = {}
        self.settings = dict(DEFAULTS)
        for k, v in (defaults or {}).items():
            try:
                self.settings[k] = self.clean(k, v)
            except (ValueError, KeyError):
                pass
        self.settings["enabled"] = False   # включённость берётся только из сохранённого файла, не из .env
        self.trades = []
        self._load()

    # ───────────── настройки и файл ─────────────

    @staticmethod
    def clean(name, value):
        """Проверяет значение настройки и возвращает его в нужном виде; ValueError с понятным текстом, если оно недопустимо."""
        if name == "enabled":
            return bool(value)

        def num(cast):
            try:
                v = cast(value)
            except (TypeError, ValueError):
                raise ValueError("нужно число" + (" (целое)" if cast is int else ""))
            if v != v or v in (float("inf"), float("-inf")):
                raise ValueError("нужно обычное число")
            return v

        if name == "amount":
            v = num(float)
            if not 1 <= v <= 100000:
                raise ValueError("сумма сделки от 1 до 100000 USDT")
            return round(v, 2)
        if name == "leverage":
            v = num(int)
            if not 1 <= v <= 100:
                raise ValueError("плечо от 1 до 100")
            return v
        if name == "max_positions":
            v = num(int)
            if not 1 <= v <= 50:
                raise ValueError("позиций от 1 до 50")
            return v
        if name == "daily_loss":
            v = num(float)
            if not 1 <= v <= 1000000:
                raise ValueError("лимит убытка от 1 до 1000000 USDT")
            return round(v, 2)
        if name == "tp":
            v = num(int)
            if v not in TP_ATR:
                raise ValueError("тейк 1 или 2")
            return v
        raise KeyError(name)

    def _load(self):
        try:
            with open(self.path, encoding="utf-8") as f:
                data = json.load(f)
        except (FileNotFoundError, ValueError, OSError):
            return
        if not isinstance(data, dict):
            return
        saved = data.get("settings") if isinstance(data.get("settings"), dict) else {}
        for k, v in saved.items():
            try:
                self.settings[k] = self.clean(k, v)
            except (ValueError, KeyError):
                pass
        trades = data.get("trades")
        if isinstance(trades, list):
            self.trades = [t for t in trades if isinstance(t, dict) and "id" in t]
        for t in self.trades:
            if t.get("status") == "sending":    # бот остановился посреди открытия сделки: что с ордером, неизвестно
                t["status"] = "unknown"
                t["reason"] = "бот остановился во время открытия сделки, проверьте позиции в приложении Bybit"

    def _save(self):
        """Сохраняет настройки и сделки. Вызывать, держа self.lock."""
        if len(self.trades) > MAX_TRADES:
            keep = [t for t in self.trades if t.get("status") in ("open", "sending", "unknown")]
            rest = [t for t in self.trades if t not in keep]
            self.trades = sorted(rest + keep, key=lambda t: t.get("at", 0))[-MAX_TRADES:]
        tmp = self.path + ".tmp"
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump({"settings": self.settings, "trades": self.trades}, f, ensure_ascii=False)
            os.replace(tmp, self.path)
        except OSError as e:
            log.warning("Не удалось сохранить trader.json: %s", e)

    def set(self, name, value):
        """Меняет настройку и сохраняет. ValueError — недопустимое значение."""
        v = self.clean(name, value)
        with self.lock:
            self.settings[name] = v
            self._save()
        return v

    @property
    def configured(self):
        return bool(self.key and self.secret)

    @property
    def enabled(self):
        return bool(self.settings["enabled"]) and self.configured

    # ───────────── запросы к бирже ─────────────

    def _now_ms(self):
        return int(self.clock() * 1000) + self._offset

    def sync_time(self):
        """Сверяет часы с биржей: подпись запроса зависит от времени."""
        data = self._request("GET", "/v5/market/time", auth=False, retry=False)
        server = int(data.get("_time") or 0)
        if server:
            self._offset = server - int(self.clock() * 1000)
            self._synced = True

    def _request(self, method, path, params=None, auth=True, retry=True):
        params = {k: v for k, v in (params or {}).items() if v is not None}
        headers = dict(UA)
        if method == "GET":
            qs = urlencode(params)
            url = self.base + path + ("?" + qs if qs else "")
            body = None
        else:
            qs = ""
            body = json.dumps(params, separators=(",", ":"))
            url = self.base + path
            headers["Content-Type"] = "application/json"
        if auth:
            if not self.configured:
                raise TradeError("ключи Bybit не заданы (BYBIT_API_KEY и BYBIT_API_SECRET в .env)")
            if not self._synced:
                try:
                    self.sync_time()
                except TradeError:
                    pass
            ts = str(self._now_ms())
            payload = ts + self.key + RECV_WINDOW + (qs if method == "GET" else body)
            sign = hmac.new(self.secret.encode(), payload.encode(), hashlib.sha256).hexdigest()
            headers.update({"X-BAPI-API-KEY": self.key, "X-BAPI-TIMESTAMP": ts,
                            "X-BAPI-SIGN": sign, "X-BAPI-RECV-WINDOW": RECV_WINDOW})
        try:
            r = self.http.request(method, url, data=body, headers=headers, timeout=15)
        except requests.RequestException as e:
            raise NetworkError(f"нет связи с Bybit ({e.__class__.__name__})") from e
        if r.status_code in (401, 403):
            raise TradeError(f"Bybit отклонил запрос ({r.status_code}): доступ с этого IP или из этой страны закрыт, "
                             "либо ключ без нужных прав", r.status_code)
        try:
            data = r.json()
        except ValueError:
            raise TradeError(f"Bybit ответил кодом {r.status_code}, ответ не разобрать")
        code = data.get("retCode")
        if code != 0:
            if code == 10002 and auth and retry:      # часы разошлись: сверяемся и повторяем один раз
                self.sync_time()
                return self._request(method, path, params, auth, retry=False)
            msg = str(data.get("retMsg", ""))
            hint = ERROR_HINTS.get(code)
            raise TradeError((f"{hint} [{code}]" if hint else f"{msg} [{code}]"), code)
        out = data.get("result") or {}
        if isinstance(out, dict):
            out = dict(out)
            out["_time"] = data.get("time")
        return out

    # ───────────── что умеет биржа ─────────────

    def key_info(self):
        return describe_key(self._request("GET", "/v5/user/query-api"))

    def balance(self):
        """(капитал, свободно) в USDT."""
        last = None
        for acc in ("UNIFIED", "CONTRACT"):
            try:
                res = self._request("GET", "/v5/account/wallet-balance", {"accountType": acc, "coin": "USDT"})
            except NetworkError:
                raise
            except TradeError as e:
                last = e
                continue
            rows = res.get("list") or []
            if not rows:
                continue
            row = rows[0]
            coin = next((c for c in row.get("coin") or [] if c.get("coin") == "USDT"), {})
            equity = _f(row.get("totalEquity")) or _f(coin.get("equity")) or _f(coin.get("walletBalance"))
            avail = (_f(row.get("totalAvailableBalance")) if row.get("totalAvailableBalance") not in (None, "")
                     else _f(coin.get("availableToWithdraw")) or _f(coin.get("walletBalance")))
            return equity, avail
        if last:
            raise last
        return 0.0, 0.0

    def instrument(self, symbol):
        hit = self._instr.get(symbol)
        if hit and self.clock() - hit[0] < INSTR_TTL:
            return hit[1]
        res = self._request("GET", "/v5/market/instruments-info", {"category": "linear", "symbol": symbol}, auth=False)
        rows = res.get("list") or []
        if not rows:
            raise Skip(f"{symbol}: на Bybit нет бессрочного контракта USDT")
        row = rows[0]
        if row.get("status") != "Trading":
            raise Skip(f"{symbol}: торги по контракту сейчас не идут ({row.get('status')})")
        lot, price = row.get("lotSizeFilter") or {}, row.get("priceFilter") or {}
        ins = {
            "step": _dec(lot.get("qtyStep") or "0.001"),
            "min_qty": _dec(lot.get("minOrderQty") or "0.001"),
            "max_qty": _dec(lot.get("maxMktOrderQty") or lot.get("maxOrderQty") or "0"),
            "min_notional": _dec(lot.get("minNotionalValue") or "5"),
            "tick": _dec(price.get("tickSize") or "0.01"),
            "max_leverage": _f((row.get("leverageFilter") or {}).get("maxLeverage"), 1),
        }
        if ins["step"] <= 0 or ins["tick"] <= 0:
            raise Skip(f"{symbol}: биржа вернула неполные параметры контракта")
        self._instr[symbol] = (self.clock(), ins)
        return ins

    def ticker(self, symbol):
        res = self._request("GET", "/v5/market/tickers", {"category": "linear", "symbol": symbol}, auth=False)
        rows = res.get("list") or []
        price = _f(rows[0].get("lastPrice")) if rows else 0.0
        if price <= 0:
            raise TradeError(f"нет текущей цены {symbol}")
        return price

    def positions(self):
        res = self._request("GET", "/v5/position/list", {"category": "linear", "settleCoin": "USDT", "limit": 200})
        return [p for p in res.get("list") or [] if _f(p.get("size")) > 0]

    def closed_pnl(self, start_ms):
        res = self._request("GET", "/v5/position/closed-pnl",
                            {"category": "linear", "startTime": int(start_ms), "limit": 100})
        return res.get("list") or []

    def day_start_ms(self):
        now = datetime.fromtimestamp(self.clock(), self.tz)
        return int(now.replace(hour=0, minute=0, second=0, microsecond=0).timestamp() * 1000)

    def today_pnl(self):
        """Сумма закрытого PnL по всему аккаунту с начала дня по вашему часовому поясу."""
        start = self.day_start_ms()
        rows = self.closed_pnl(start)
        return sum(_f(r.get("closedPnl")) for r in rows if int(_f(r.get("updatedTime"), start)) >= start)

    def set_leverage(self, symbol, lev):
        try:
            self._request("POST", "/v5/position/set-leverage", {
                "category": "linear", "symbol": symbol, "buyLeverage": str(lev), "sellLeverage": str(lev)})
        except TradeError as e:
            if e.code != 110043:         # 110043: плечо уже такое — это не ошибка
                raise

    def find_order(self, symbol, link_id):
        res = self._request("GET", "/v5/order/realtime", {"category": "linear", "symbol": symbol,
                                                          "orderLinkId": link_id})
        rows = res.get("list") or []
        return rows[0] if rows else None

    def check_connection(self):
        """Проверка подключения для кнопки «Проверить»: словарь с результатами. Ошибки не бросает, а кладёт в 'error'."""
        out = {"testnet": self.testnet, "configured": self.configured}
        if not self.configured:
            return out
        try:
            out["key"] = self.key_info()
            out["equity"], out["available"] = self.balance()
        except TradeError as e:
            out["error"] = str(e)
        return out

    # ───────────── сделки ─────────────

    def _link_id(self, sid):
        return "sb-" + hashlib.sha1(sid.encode()).hexdigest()[:24]

    def _update(self, rec, **kw):
        with self.lock:
            rec.update(kw)
            self._save()

    def try_open(self, sig):
        """Пробует открыть сделку по сигналу. sig: id, symbol, dir (BUY/SELL), tf, score, price, atr, closed_at.
        Возвращает {"status": "opened" | "skipped" | "error" | "unknown" | "duplicate", ...}."""
        sid = sig["id"]
        now = int(self.clock())
        with self.lock:
            if any(t["id"] == sid for t in self.trades):
                return {"status": "duplicate"}
            rec = {"id": sid, "symbol": sig["symbol"], "dir": sig["dir"], "tf": sig["tf"], "score": sig["score"],
                   "status": "sending", "at": now}
            self.trades.append(rec)
            self._save()
        try:
            self._open(sig, rec, now)
        except LimitHit as e:
            self._update(rec, status="skipped", reason=str(e))
            self.set("enabled", False)
            return {"status": "skipped", "reason": str(e), "limit": True, "trade": rec}
        except Skip as e:
            self._update(rec, status="skipped", reason=str(e))
            return {"status": "skipped", "reason": str(e), "trade": rec}
        except NetworkError as e:
            if rec.get("order_sent"):
                return self._after_lost_reply(rec, e)
            self._update(rec, status="error", reason=str(e))
            return {"status": "error", "reason": str(e), "trade": rec}
        except TradeError as e:
            self._update(rec, status="error", reason=str(e))
            return {"status": "error", "reason": str(e), "trade": rec}
        return {"status": "opened", "trade": rec}

    def _after_lost_reply(self, rec, err):
        """Ордер отправлен, а ответ не пришёл: выясняем, дошёл ли он, чтобы не остаться в неизвестности."""
        try:
            found = self.find_order(rec["symbol"], rec["link_id"])
        except TradeError:
            found = False
        if found and found.get("orderStatus") in ("Rejected", "Cancelled", "Deactivated"):
            self._update(rec, status="error", reason=f"биржа не приняла ордер ({found.get('orderStatus')})")
            return {"status": "error", "reason": rec["reason"], "trade": rec}
        if found:
            self._update(rec, status="open", order_id=found.get("orderId", ""), opened_ms=self._now_ms())
            return {"status": "opened", "trade": rec}
        if found is None:
            self._update(rec, status="error", reason="ордер не дошёл до биржи: " + str(err))
            return {"status": "error", "reason": rec["reason"], "trade": rec}
        self._update(rec, status="unknown", reason="ответ биржи не получен, проверьте позиции в приложении Bybit")
        return {"status": "unknown", "reason": rec["reason"], "trade": rec}

    def _open(self, sig, rec, now):
        s = self.settings
        symbol, direction = sig["symbol"], sig["dir"]
        if not self.enabled:
            raise Skip("автоторговля выключена")
        age = now - sig.get("closed_at", now)
        if age > MAX_DELAY:
            raise Skip(f"сигнал устарел: свеча закрылась {age // 60} мин назад")
        ins = self.instrument(symbol)
        last = self.ticker(symbol)
        if abs(last - sig["price"]) > MAX_DRIFT_ATR * sig["atr"]:
            raise Skip(f"цена уже ушла от сигнала ({sig['price']:g} → {last:g}), входить поздно")
        open_pos = self.positions()
        if any(p.get("symbol") == symbol for p in open_pos):
            raise Skip(f"по {symbol} уже есть открытая позиция")
        if len(open_pos) >= s["max_positions"]:
            raise Skip(f"открыто {len(open_pos)} позиций из {s['max_positions']} разрешённых")
        pnl = self.today_pnl()
        if pnl <= -s["daily_loss"]:
            raise LimitHit(f"дневной лимит убытка достигнут: {pnl:+.2f} USDT при лимите {s['daily_loss']:g}")
        _, avail = self.balance()
        if avail < s["amount"]:
            raise Skip(f"свободно {avail:.2f} USDT, а сумма сделки {s['amount']:g}")
        if s["leverage"] > ins["max_leverage"]:
            raise Skip(f"плечо {s['leverage']} больше максимального для {symbol} ({ins['max_leverage']:g})")
        qty = size_order(s["amount"], s["leverage"], last, ins)
        sl, tp = make_levels(direction, last, sig["atr"], s["tp"], ins["tick"])
        self.set_leverage(symbol, s["leverage"])
        link = self._link_id(sig["id"])
        self._update(rec, link_id=link, qty=plain(qty), sl=plain(sl), tp=plain(tp), entry=last,
                     amount=s["amount"], leverage=s["leverage"], order_sent=True)
        res = self._request("POST", "/v5/order/create", {
            "category": "linear", "symbol": symbol, "side": "Buy" if direction == "BUY" else "Sell",
            "orderType": "Market", "qty": plain(qty), "positionIdx": 0, "orderLinkId": link,
            "takeProfit": plain(tp), "stopLoss": plain(sl), "tpslMode": "Full",
            "tpTriggerBy": "LastPrice", "slTriggerBy": "LastPrice"})
        self._update(rec, status="open", order_id=res.get("orderId", ""), opened_ms=self._now_ms())

    def sync_closed(self):
        """Сверяет наши открытые сделки с биржей. Возвращает список сделок, закрывшихся с прошлой проверки."""
        with self.lock:
            opened = [t for t in self.trades if t.get("status") == "open"]
        if not opened:
            return []
        still = {p.get("symbol") for p in self.positions()}
        gone = [t for t in opened if t["symbol"] not in still]
        if not gone:
            return []
        rows = self.closed_pnl(max(0, min(t.get("opened_ms", 0) for t in gone) - 60000))
        now = self.clock()
        done = []
        for t in gone:
            mine = [r for r in rows if r.get("symbol") == t["symbol"]
                    and int(_f(r.get("updatedTime"))) >= t.get("opened_ms", 0) - 5000]
            if mine:
                pnl = sum(_f(r.get("closedPnl")) for r in mine)
                self._update(t, status="closed", pnl=round(pnl, 4), exit=_f(mine[0].get("avgExitPrice")),
                             closed_at=int(now))
                done.append(dict(t))
            else:
                first = t.setdefault("gone_at", now)
                if now - first > CLOSE_WAIT:   # позиции нет, а записи о PnL так и нет
                    self._update(t, status="closed", pnl=None, exit=None, closed_at=int(now))
                    done.append(dict(t))
                else:
                    self._update(t, gone_at=first)
        return done

    def recent(self, n=5):
        with self.lock:
            return [dict(t) for t in sorted(self.trades, key=lambda t: t.get("at", 0))[-n:]][::-1]

    def pop_unreported(self):
        """Сделки со статусом «unknown» (неизвестно, открылся ли ордер), о которых владельцу ещё не сообщали."""
        with self.lock:
            fresh = [t for t in self.trades if t.get("status") == "unknown" and not t.get("reported")]
            for t in fresh:
                t["reported"] = True
            if fresh:
                self._save()
            return [dict(t) for t in fresh]
