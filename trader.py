"""
Автоторговля на Bybit (USDT-фьючерсы, one-way режим).

Модуль самостоятельный: main.py его подключает, а сам он ничего из main.py не импортирует.

Правила:
  • Размер позиции считается так, чтобы убыток по стоп-лоссу (вместе с комиссиями) был ≈ RISK_PCT % депозита.
    Если на таком размере биржа не даёт открыть позицию (минимальный лот больше), сделка пропускается —
    риск никогда не округляется вверх.
  • У каждой позиции есть стоп-лосс и тейк-профит. Если после входа стопа на позиции нет, его
    ставят повторно, а если не вышло — позицию закрывают по рынку.
  • Когда подряд (или всего, см. LOSS_MODE) накопилось MAX_LOSSES убыточных сделок,
    новые входы блокируются до ручной команды /trade_reset.
"""

import hashlib
import hmac
import json
import logging
import os
import threading
import time
from decimal import Decimal, ROUND_DOWN, ROUND_HALF_UP, InvalidOperation
from urllib.parse import urlencode

import requests

log = logging.getLogger("signal_bot.trader")

RECV_WINDOW = "5000"
RESULT_TIMEOUT_SEC = 600   # если за 10 минут не нашли результат закрытой сделки — безопасная остановка
HISTORY_LIMIT = 30


class BybitError(Exception):
    def __init__(self, message, code=None, ambiguous=False):
        super().__init__(message)
        self.code = code
        self.ambiguous = ambiguous  # True: запрос мог дойти до биржи, но ответа мы не получили


# ═════════════════════════ BYBIT API ═════════════════════════

class Bybit:
    def __init__(self, api_key, api_secret, testnet=True):
        self.key, self.secret = api_key, api_secret
        self.testnet = testnet
        self.base = "https://api-testnet.bybit.com" if testnet else "https://api.bybit.com"
        self._offset_ms = 0   # поправка на часы устройства

    def _sync_time(self):
        try:
            r = requests.get(self.base + "/v5/market/time", timeout=10)
            server_ms = int(r.json()["time"])
            self._offset_ms = server_ms - int(time.time() * 1000)
        except (requests.RequestException, ValueError, KeyError):
            pass

    def _call(self, method, path, params, _retry=True):
        params = params or {}
        ts = str(int(time.time() * 1000) + self._offset_ms)
        if method == "GET":
            payload = urlencode(params)
        else:
            payload = json.dumps(params, separators=(",", ":"))
        sign = hmac.new(self.secret.encode(), (ts + self.key + RECV_WINDOW + payload).encode(),
                        hashlib.sha256).hexdigest()
        headers = {
            "X-BAPI-API-KEY": self.key, "X-BAPI-TIMESTAMP": ts,
            "X-BAPI-SIGN": sign, "X-BAPI-RECV-WINDOW": RECV_WINDOW,
        }
        url = self.base + path
        try:
            if method == "GET":
                r = requests.get(url + ("?" + payload if payload else ""), headers=headers, timeout=15)
            else:
                headers["Content-Type"] = "application/json"
                r = requests.post(url, data=payload, headers=headers, timeout=15)
        except requests.RequestException as e:
            raise BybitError(f"нет связи с Bybit ({e.__class__.__name__})", ambiguous=(method == "POST"))
        if r.status_code == 403:
            raise BybitError("Bybit отклонил запрос (403): API недоступен с этого IP или из этой страны")
        try:
            data = r.json()
        except ValueError:
            raise BybitError(f"Bybit ответил кодом {r.status_code} без данных", ambiguous=(method == "POST"))
        code = data.get("retCode")
        if code == 10002 and _retry:   # часы на устройстве уходят — подстроиться и повторить
            self._sync_time()
            return self._call(method, path, params, _retry=False)
        if code != 0:
            hint = ""
            if code in (10003, 10004, 33004):
                hint = (" Проверьте ключи: для testnet они создаются на testnet.bybit.com, "
                        "для реальной торговли — на bybit.com.") if self.testnet else \
                       " Проверьте ключи и их права (нужна торговля по деривативам)."
            raise BybitError(f"{data.get('retMsg', 'ошибка')} (код {code}).{hint}", code=code)
        return data.get("result") or {}

    def get(self, path, **params):
        return self._call("GET", path, params)

    def post(self, path, **params):
        return self._call("POST", path, params)


# ═════════════════════════ ЧИСЛА ═════════════════════════

def D(x):
    try:
        return Decimal(str(x))
    except InvalidOperation:
        return Decimal(0)


def round_step(value, step, rounding=ROUND_DOWN):
    value, step = D(value), D(step)
    if step <= 0:
        return value
    return (value / step).to_integral_value(rounding=rounding) * step


def dstr(x):
    return format(D(x).normalize(), "f")


def calc_qty(equity, risk_pct, price, sl_dist, fee_rate, leverage, info):
    """
    Количество контрактов так, чтобы убыток по стопу (+ комиссии входа и выхода) не превышал risk_pct % депозита.
    Возвращает (qty | None, risk_usdt, причина_отказа | None).
    """
    equity, price, sl_dist = D(equity), D(price), D(sl_dist)
    risk_usdt = equity * D(risk_pct) / 100
    if equity <= 0 or price <= 0 or sl_dist <= 0:
        return None, risk_usdt, "нет данных для расчёта"
    loss_per_unit = sl_dist + 2 * D(fee_rate) * price          # убыток на 1 контракт: ход цены до стопа + 2 комиссии
    qty = risk_usdt / loss_per_unit
    max_by_margin = equity * D(leverage) * D("0.9") / price      # не занимать больше 90% депозита под маржу
    if qty > max_by_margin:
        qty = max_by_margin
    qty = round_step(qty, info["qty_step"])
    if info.get("max_qty") and qty > D(info["max_qty"]):
        qty = round_step(info["max_qty"], info["qty_step"])
    if qty < D(info["min_qty"]):
        return None, risk_usdt, (f"минимальный лот {dstr(info['min_qty'])} больше, чем даёт риск "
                                 f"{risk_pct}% (≈{risk_usdt:.2f} USDT)")
    if info.get("min_notional") and qty * price < D(info["min_notional"]):
        return None, risk_usdt, f"сумма сделки меньше минимума биржи ({dstr(info['min_notional'])} USDT)"
    return qty, risk_usdt, None


# ═════════════════════════ ТРЕЙДЕР ═════════════════════════

DEFAULT_STATE = {
    "enabled": False,
    "halted": False,
    "halt_reason": "",
    "loss_streak": 0,       # убытков подряд
    "loss_total": 0,        # убытков с последнего /trade_reset
    "wins": 0, "losses": 0, "breakeven": 0, "pnl": 0.0,   # статистика за всё время
    "open": [],             # открытые сделки
    "last_signal": {},      # symbol -> время свечи, по которой уже входили
    "history": [],
}


class Trader:
    def __init__(self, cfg, notify, state_path):
        """cfg: api_key, api_secret, testnet, risk_pct, max_losses, loss_mode, leverage, sl_atr, tp_atr,
        fee_rate, max_open. notify(text) отправляет сообщение владельцу."""
        self.cfg = cfg
        self.notify = notify
        self.state_path = state_path
        self.lock = threading.RLock()
        self.client = Bybit(cfg["api_key"], cfg["api_secret"], cfg["testnet"]) if self.configured_keys else None
        self._info_cache = {}
        self._lev_set = set()
        self._notified = {}
        self.state = self._load()

    # ---------- состояние ----------

    @property
    def configured_keys(self):
        return bool(self.cfg.get("api_key") and self.cfg.get("api_secret"))

    def configured(self):
        return self.client is not None

    def _load(self):
        state = json.loads(json.dumps(DEFAULT_STATE))
        try:
            with open(self.state_path, encoding="utf-8") as f:
                state.update(json.load(f))
        except (FileNotFoundError, ValueError):
            pass
        return state

    def _save(self):
        tmp = self.state_path + ".tmp"
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self.state, f, ensure_ascii=False, indent=1)
            os.replace(tmp, self.state_path)
        except OSError as e:
            log.warning("Не удалось сохранить состояние автоторговли: %s", e)

    def _notify_once(self, key, text, cooldown=1800):
        """Одинаковые сообщения об ошибках не чаще раза в 30 минут, чтобы не засыпать чат."""
        now = time.time()
        if now - self._notified.get(key, 0) >= cooldown:
            self._notified[key] = now
            self.notify(text)

    @property
    def mode_label(self):
        return "TESTNET (деньги не настоящие)" if self.cfg["testnet"] else "РЕАЛЬНЫЙ СЧЁТ"

    def losses_counter(self):
        return self.state["loss_streak"] if self.cfg["loss_mode"] == "streak" else self.state["loss_total"]

    # ---------- команды владельца ----------

    def enable(self):
        """Включает торговлю после проверки ключей. Возвращает текст для пользователя."""
        with self.lock:
            if not self.configured():
                return "⚠️ Не заданы ключи Bybit. Добавьте BYBIT_API_KEY и BYBIT_API_SECRET в .env и перезапустите бота."
            if self.state["halted"]:
                return (f"🛑 Торговля остановлена: {self.state['halt_reason']}\n"
                        "Разберитесь, что пошло не так, затем /trade_reset и снова /trade_on.")
            try:
                equity = self.equity()
            except BybitError as e:
                return f"⚠️ Не удалось проверить счёт: {e}"
            self.state["enabled"] = True
            self._save()
            risk = equity * D(self.cfg["risk_pct"]) / 100
            return (f"✅ <b>Автоторговля включена</b> · {self.mode_label}\n"
                    f"Депозит: {equity:.2f} USDT · риск на сделку {self.cfg['risk_pct']}% ≈ {risk:.2f} USDT\n"
                    f"Остановка: {self.cfg['max_losses']} убыточных сделок "
                    f"{'подряд' if self.cfg['loss_mode'] == 'streak' else 'всего'}.")

    def disable(self):
        with self.lock:
            self.state["enabled"] = False
            self._save()
        n = len(self.state["open"])
        extra = f"\nОткрытых сделок: {n} — они закроются сами по стопу или тейку." if n else ""
        return "⏸ Автоторговля выключена: новые сделки не открываются." + extra

    def reset(self):
        with self.lock:
            self.state.update(halted=False, halt_reason="", loss_streak=0, loss_total=0)
            self._save()
        return "🔄 Счётчик убытков сброшен. Чтобы возобновить торговлю, отправьте /trade_on."

    def status(self):
        s, cfg = self.state, self.cfg
        if not self.configured():
            return "🤖 <b>Автоторговля не настроена.</b> Добавьте BYBIT_API_KEY и BYBIT_API_SECRET в .env."
        if s["halted"]:
            state_line = f"🛑 <b>Остановлена</b>: {s['halt_reason']}"
        else:
            state_line = "🟢 <b>Работает</b>" if s["enabled"] else "⏸ <b>Выключена</b> (включить: /trade_on)"
        try:
            bal = f"{self.equity():.2f} USDT"
        except BybitError as e:
            bal = f"недоступен ({e})"
        lines = [
            f"🤖 <b>Автоторговля</b> · {self.mode_label}", state_line, "",
            f"Депозит: {bal}",
            f"Риск на сделку: {cfg['risk_pct']}% (с учётом комиссий)",
            f"Убытки: {self.losses_counter()} из {cfg['max_losses']} "
            f"({'подряд' if cfg['loss_mode'] == 'streak' else 'всего'})",
            f"Открыто сделок: {len(s['open'])} из {cfg['max_open']}",
        ]
        for t in s["open"]:
            lines.append(f"  • {t['symbol']} {'LONG' if t['side'] == 'Buy' else 'SHORT'} {t['qty']} · "
                         f"вход {t['entry']} · стоп {t['sl']} · тейк {t['tp']}")
        total = s["wins"] + s["losses"] + s["breakeven"]
        if total:
            lines += ["", f"Итого сделок: {total} · ✅ {s['wins']} · ❌ {s['losses']} · ➖ {s['breakeven']}",
                      f"Результат: {s['pnl']:+.2f} USDT"]
        return "\n".join(lines)

    # ---------- запросы к бирже ----------

    def equity(self):
        r = self.client.get("/v5/account/wallet-balance", accountType=self.cfg["account_type"], coin="USDT")
        for acc in r.get("list") or []:
            for c in acc.get("coin") or []:
                if c.get("coin") == "USDT":
                    return D(c.get("equity") or c.get("walletBalance") or 0)
        raise BybitError("на счёте нет USDT")

    def instrument(self, symbol):
        if symbol not in self._info_cache:
            r = self.client.get("/v5/market/instruments-info", category="linear", symbol=symbol)
            items = r.get("list") or []
            if not items:
                raise BybitError(f"пара {symbol} не найдена на Bybit")
            it = items[0]
            lot = it.get("lotSizeFilter") or {}
            self._info_cache[symbol] = {
                "qty_step": lot.get("qtyStep", "0.001"),
                "min_qty": lot.get("minOrderQty", "0.001"),
                "max_qty": lot.get("maxMktOrderQty") or lot.get("maxOrderQty"),
                "min_notional": lot.get("minNotionalValue"),
                "tick": (it.get("priceFilter") or {}).get("tickSize", "0.01"),
            }
        return self._info_cache[symbol]

    def last_price(self, symbol):
        r = self.client.get("/v5/market/tickers", category="linear", symbol=symbol)
        items = r.get("list") or []
        if not items:
            raise BybitError(f"нет цены по {symbol}")
        return D(items[0]["lastPrice"])

    def position(self, symbol):
        r = self.client.get("/v5/position/list", category="linear", symbol=symbol)
        for p in r.get("list") or []:
            if D(p.get("size") or 0) > 0:
                return p
        return None

    def order_status(self, symbol, order_id):
        r = self.client.get("/v5/order/realtime", category="linear", symbol=symbol, orderId=order_id)
        items = r.get("list") or []
        return items[0] if items else None

    def closed_pnl(self, symbol, since_ms):
        r = self.client.get("/v5/position/closed-pnl", category="linear", symbol=symbol,
                            startTime=str(since_ms), limit="50")
        return r.get("list") or []

    def _set_leverage(self, symbol):
        if symbol in self._lev_set:
            return
        lev = str(self.cfg["leverage"])
        try:
            self.client.post("/v5/position/set-leverage", category="linear", symbol=symbol,
                             buyLeverage=lev, sellLeverage=lev)
        except BybitError as e:
            if e.code != 110043:    # 110043 — «плечо уже такое»
                raise
        self._lev_set.add(symbol)

    # ---------- вход в сделку ----------

    def open_signal(self, symbol, side, atr, signal_ts, score):
        """
        Пытается открыть сделку по сигналу. side: 'Buy' | 'Sell'.
        Возвращает 'opened' | 'limit' | 'halted' | 'off' | 'skip'.
        'limit', 'halted' и 'off' означают, что перебирать остальные сигналы смысла нет.
        """
        with self.lock:
            s, cfg = self.state, self.cfg
            if not self.configured() or not s["enabled"]:
                return "off"
            if s["halted"]:
                return "halted"
            if len(s["open"]) >= cfg["max_open"]:
                return "limit"
            if any(t["symbol"] == symbol for t in s["open"]):
                return "skip"
            if s["last_signal"].get(symbol) == int(signal_ts):
                return "skip"          # по этой свече уже входили
            try:
                return self._open(symbol, side, D(atr), int(signal_ts), score)
            except BybitError as e:
                log.warning("Не удалось открыть %s: %s", symbol, e)
                self._notify_once(f"open:{symbol}:{e}", f"⚠️ Не удалось открыть сделку {symbol}: {e}")
                return "skip"

    def _open(self, symbol, side, atr, signal_ts, score):
        s, cfg = self.state, self.cfg
        info = self.instrument(symbol)
        price = self.last_price(symbol)
        sl_dist = D(cfg["sl_atr"]) * atr
        tp_dist = D(cfg["tp_atr"]) * atr
        if sl_dist / price < D("0.0005"):
            log.info("%s: стоп слишком близко (%s%%), пропуск", symbol, sl_dist / price * 100)
            return "skip"
        equity = self.equity()
        qty, risk_usdt, why = calc_qty(equity, cfg["risk_pct"], price, sl_dist, cfg["fee_rate"],
                                       cfg["leverage"], info)
        if qty is None:
            self._notify_once(f"size:{symbol}", f"ℹ️ {symbol}: сделка пропущена — {why}.", cooldown=6 * 3600)
            return "skip"

        buy = side == "Buy"
        sl = round_step(price - sl_dist if buy else price + sl_dist, info["tick"], ROUND_HALF_UP)
        tp = round_step(price + tp_dist if buy else price - tp_dist, info["tick"], ROUND_HALF_UP)
        self._set_leverage(symbol)

        link_id = f"sb{int(time.time() * 1000)}"
        order_id = None
        try:
            r = self.client.post("/v5/order/create", category="linear", symbol=symbol, side=side,
                                 orderType="Market", qty=dstr(qty), stopLoss=dstr(sl), takeProfit=dstr(tp),
                                 tpslMode="Full", positionIdx=0, orderLinkId=link_id)
            order_id = r.get("orderId")
        except BybitError as e:
            if not e.ambiguous:
                raise
            # запрос мог дойти до биржи — проверим, нет ли позиции
            time.sleep(2)
            if not self.position(symbol):
                raise

        entry = self._wait_fill(symbol, order_id)
        pos = self.position(symbol)
        if pos is None and entry is None:
            self._halt(f"не удалось подтвердить исполнение ордера по {symbol}. Проверьте позиции на Bybit вручную")
            return "halted"

        trade = {
            "id": link_id, "symbol": symbol, "side": side, "qty": dstr(qty),
            "entry": dstr(entry or (pos or {}).get("avgPrice") or price),
            "sl": dstr(sl), "tp": dstr(tp), "risk": f"{risk_usdt:.2f}",
            "opened_ms": int(time.time() * 1000) - 3000, "checks": 0, "flat_since": None,
        }
        s["open"].append(trade)
        s["last_signal"][symbol] = signal_ts
        self._save()

        self._ensure_protected(trade)   # может остановить торговлю, если защитить позицию не удалось
        self.notify(
            f"{'🟢' if buy else '🔴'} <b>Открыта сделка {symbol} · {'LONG' if buy else 'SHORT'}</b>\n"
            f"Объём: {trade['qty']} · вход ≈ {trade['entry']}\n"
            f"🛑 Стоп: {trade['sl']}   🎯 Тейк: {trade['tp']}\n"
            f"Риск ≈ {trade['risk']} USDT ({cfg['risk_pct']}% депозита) · сила сигнала {abs(score)}/6 · {self.mode_label}")
        return "opened"

    def _wait_fill(self, symbol, order_id):
        """Ждёт исполнения рыночного ордера. Возвращает среднюю цену входа или None."""
        if not order_id:
            return None
        for _ in range(8):
            time.sleep(1)
            try:
                o = self.order_status(symbol, order_id)
            except BybitError:
                continue
            if not o:
                continue
            st = o.get("orderStatus")
            if st == "Filled":
                return D(o.get("avgPrice") or 0) or None
            if st in ("Rejected", "Cancelled", "Deactivated"):
                raise BybitError(f"ордер не исполнен: {o.get('rejectReason') or st}")
        return None

    def _ensure_protected(self, trade):
        """У позиции обязательно должен быть стоп. Нет стопа — ставим; не вышло — закрываем по рынку."""
        symbol = trade["symbol"]
        try:
            pos = self.position(symbol)
            if pos is None:
                return                        # уже закрылась (стоп/тейк) — результат разберёт monitor()
            if D(pos.get("stopLoss") or 0) > 0:
                return
            self.client.post("/v5/position/trading-stop", category="linear", symbol=symbol, tpslMode="Full",
                             positionIdx=0, stopLoss=trade["sl"], takeProfit=trade["tp"])
            pos = self.position(symbol)
            if pos is None or D(pos.get("stopLoss") or 0) > 0:
                return
        except BybitError as e:
            log.error("Не удалось проверить стоп по %s: %s", symbol, e)
        self._emergency_close(trade)

    def _emergency_close(self, trade):
        symbol = trade["symbol"]
        try:
            pos = self.position(symbol)
            if pos:
                self.client.post("/v5/order/create", category="linear", symbol=symbol,
                                 side="Sell" if trade["side"] == "Buy" else "Buy", orderType="Market",
                                 qty=pos["size"], reduceOnly=True, positionIdx=0)
            self._halt(f"у позиции {symbol} не получилось выставить стоп-лосс, позиция закрыта по рынку")
        except BybitError as e:
            self._halt(f"у позиции {symbol} нет стоп-лосса и закрыть её не удалось ({e}). "
                       "ЗАКРОЙТЕ ПОЗИЦИЮ НА BYBIT ВРУЧНУЮ")

    # ---------- сопровождение сделок ----------

    def monitor(self):
        """Проверяет открытые сделки: закрылась ли, каков результат. Вызывать раз в 15–30 секунд."""
        with self.lock:
            if not self.configured():
                return
            for trade in list(self.state["open"]):
                try:
                    self._check_trade(trade)
                except BybitError as e:
                    log.warning("Проверка сделки %s: %s", trade["symbol"], e)
                    self._notify_once(f"mon:{e}", f"⚠️ Не удаётся проверить сделку {trade['symbol']}: {e}")

    def _check_trade(self, trade):
        symbol = trade["symbol"]
        pos = self.position(symbol)
        if pos is not None:
            trade["flat_since"] = None
            self._ensure_protected(trade)
            return
        now = time.time()
        trade["flat_since"] = trade.get("flat_since") or now
        recs = [r for r in self.closed_pnl(symbol, trade["opened_ms"])
                if int(r.get("updatedTime") or 0) >= trade["opened_ms"]]
        if not recs:
            if now - trade["flat_since"] > RESULT_TIMEOUT_SEC:
                self.state["open"].remove(trade)
                self._save()
                self._halt(f"позиция {symbol} закрыта, но результат сделки не найден. "
                           "Посмотрите историю на Bybit и затем /trade_reset")
            return
        pnl = sum(D(r.get("closedPnl") or 0) for r in recs)
        exit_price = recs[0].get("avgExitPrice")
        self.state["open"].remove(trade)
        self._register_result(trade, float(pnl), exit_price)

    def _register_result(self, trade, pnl, exit_price):
        s, cfg = self.state, self.cfg
        s["pnl"] = round(s["pnl"] + pnl, 4)
        if pnl < 0:
            s["losses"] += 1
            s["loss_streak"] += 1
            s["loss_total"] += 1
            icon, word = "❌", "Убыток"
        elif pnl > 0:
            s["wins"] += 1
            s["loss_streak"] = 0
            icon, word = "✅", "Прибыль"
        else:
            s["breakeven"] += 1
            icon, word = "➖", "В ноль"
        s["history"].append({"symbol": trade["symbol"], "side": trade["side"], "pnl": round(pnl, 4),
                             "t": int(time.time())})
        s["history"] = s["history"][-HISTORY_LIMIT:]
        self._save()

        counter = self.losses_counter()
        text = (f"{icon} <b>{word}: {pnl:+.2f} USDT</b> · {trade['symbol']} "
                f"{'LONG' if trade['side'] == 'Buy' else 'SHORT'}\n"
                f"Убытков: {counter} из {cfg['max_losses']} "
                f"({'подряд' if cfg['loss_mode'] == 'streak' else 'всего'}) · итог {s['pnl']:+.2f} USDT")
        self.notify(text)
        if counter >= cfg["max_losses"]:
            kind = "подряд" if cfg["loss_mode"] == "streak" else "всего"
            self._halt(f"{counter} убыточных сделок {kind}")

    def _halt(self, reason):
        s = self.state
        s["halted"] = True
        s["enabled"] = False
        s["halt_reason"] = reason
        self._save()
        self.notify(f"🛑 <b>Автоторговля остановлена:</b> {reason}.\n"
                    "Новые сделки не открываются. Открытые позиции закроются по своим стопам и тейкам.\n"
                    "Когда будете готовы: /trade_reset, затем /trade_on.")
