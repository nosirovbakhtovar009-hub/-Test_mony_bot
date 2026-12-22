import json
import os
import sys
import tempfile
from datetime import timezone, timedelta
from decimal import Decimal

import requests

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, REPO)
sys.path.insert(0, SCR)
import trader as T
from fake_bybit import FakeBybit

ok = True


def check(name, cond, extra=""):
    global ok
    print(("PASS" if cond else "FAIL"), name, extra)
    ok &= bool(cond)


NOW = [1_700_000_000.0]
clock = lambda: NOW[0]
tmp = tempfile.mkdtemp(prefix="trtest_")


def make(path=None, enabled=True, **kw):
    fake = FakeBybit(clock)
    tr = T.Trader(path or os.path.join(tmp, f"t{len(os.listdir(tmp))}.json"), "KEY123", "SECRET456",
                  session=fake, clock=clock, tz=timezone(timedelta(hours=5)), **kw)
    if enabled:
        tr.set("enabled", True)
        tr.set("amount", 30)      # у SOL минимальный объём 0.1 монеты = 15 USDT, поэтому 10 USDT по умолчанию мало
    return tr, fake


def sig(**kw):
    s = {"id": "SOLUSDT|5|1700000000|BUY", "symbol": "SOLUSDT", "dir": "BUY", "tf": "5", "score": 5,
         "price": 150.0, "atr": 1.0, "closed_at": int(NOW[0]) - 60}
    s.update(kw)
    return s


# ───────────────────────── чистые функции ─────────────────────────
ins = {"step": Decimal("0.1"), "min_qty": Decimal("0.1"), "max_qty": Decimal("1000"), "min_notional": Decimal("5")}
check("size_order: 30 USDT ×1 при цене 150 → 0.2", T.plain(T.size_order(30, 1, 150.0, ins)) == "0.2")
check("size_order: плечо 5 → 1", T.plain(T.size_order(30, 5, 150.0, ins)) == "1")
check("size_order округляет вниз: 44 USDT → 0.2, не 0.3", T.plain(T.size_order(44, 1, 150.0, ins)) == "0.2")
btc = {"step": Decimal("0.001"), "min_qty": Decimal("0.001"), "max_qty": Decimal("100"), "min_notional": Decimal("5")}
try:
    T.size_order(10, 1, 97000.0, btc)
    check("size_order: 10 USDT на BTC — отказ", False)
except T.Skip as e:
    check("size_order: 10 USDT на BTC — отказ с суммой «нужно от 97.00»", "97.00" in str(e), str(e))
try:
    T.size_order(10, 1, 2.2, {**ins, "min_qty": Decimal("0.1"), "min_notional": Decimal("50")})
    check("size_order: меньше минимальной стоимости — отказ", False)
except T.Skip as e:
    check("size_order: меньше минимальной стоимости — отказ", "минимума биржи" in str(e), str(e))
check("size_order: больше максимума → обрезается до максимума",
      T.plain(T.size_order(1_000_000, 1, 150.0, {**ins, "max_qty": Decimal("500")})) == "500")
check("size_order: нет Exponent-записи в числах (1E+2)", "E" not in T.plain(T.size_order(15000, 1, 150.0, ins)))

sl, tp = T.make_levels("BUY", 100.0, 2.0, 2, Decimal("0.01"))
check("уровни BUY, тейк 2: SL 97.00, TP 106.00", (float(sl), float(tp)) == (97.0, 106.0), f"{sl} {tp}")
sl, tp = T.make_levels("SELL", 100.0, 2.0, 1, Decimal("0.01"))
check("уровни SELL, тейк 1: SL 103.00, TP 97.00", (float(sl), float(tp)) == (103.0, 97.0), f"{sl} {tp}")
sl, tp = T.make_levels("BUY", 97000.0, 150.0, 2, Decimal("0.1"))
check("округление до шага цены 0.1", float(sl) == 96775.0 and float(tp) == 97450.0, f"{sl} {tp}")
for atr in (0.0, 0.0004):
    try:
        T.make_levels("BUY", 100.0, atr, 2, Decimal("0.01"))
        check(f"уровни при ATR {atr} — отказ", False)
    except T.Skip:
        check(f"уровни при ATR {atr} (схлопываются в цену) — отказ", True)
try:
    T.make_levels("BUY", 1.0, 5.0, 2, Decimal("0.0001"))
    check("SL ниже нуля — отказ", False)
except T.Skip:
    check("SL ниже нуля — отказ", True)

d = T.describe_key({"readOnly": 0, "ips": ["*"], "permissions": {"ContractTrade": ["Order"], "Wallet": ["AccountTransfer"]}})
check("describe_key: торговля есть, вывода нет", d["can_trade"] is True and d["can_withdraw"] is False and d["read_only"] is False)
d = T.describe_key({"readOnly": 0, "permissions": {"ContractTrade": ["Order"], "Wallet": ["AccountTransfer", "Withdraw"]}})
check("describe_key: вывод средств замечен", d["can_withdraw"] is True)
d = T.describe_key({"readOnly": 1, "permissions": {"ContractTrade": [], "Wallet": []}})
check("describe_key: только чтение, торговли нет", d["read_only"] is True and d["can_trade"] is False)
d = T.describe_key({})
check("describe_key: пустой ответ → «не удалось определить»", d["can_trade"] is None and d["can_withdraw"] is None and d["read_only"] is None)

# ───────────────────────── настройки ─────────────────────────
tr, fake = make(enabled=False)
check("по умолчанию автоторговля выключена", tr.enabled is False and tr.settings["enabled"] is False)
check("значения по умолчанию", (tr.settings["amount"], tr.settings["leverage"], tr.settings["max_positions"],
                                tr.settings["daily_loss"], tr.settings["tp"]) == (10.0, 1, 3, 20.0, 2))
tr2 = T.Trader(os.path.join(tmp, "defaults.json"), "k", "s", defaults={"amount": 25, "enabled": True, "leverage": "abc", "tp": 1})
check("env-значения подхватываются, мусор игнорируется", tr2.settings["amount"] == 25.0 and tr2.settings["tp"] == 1 and tr2.settings["leverage"] == 1)
check("enabled из env-значений не берётся", tr2.settings["enabled"] is False)
for name, bad in (("amount", "abc"), ("amount", "nan"), ("amount", "0"), ("amount", "inf"), ("leverage", "0"), ("leverage", "101"),
                  ("leverage", "2.5"), ("max_positions", "0"), ("daily_loss", "-5"), ("tp", "3"), ("amount", None)):
    try:
        tr.set(name, bad)
        check(f"{name}={bad!r} отклоняется", False)
    except ValueError as e:
        check(f"{name}={bad!r} отклоняется понятным текстом", all(ord(c) > 127 or c in " ()," or c.isdigit() for c in str(e).replace("USDT", "")) or "от" in str(e) or "нужно" in str(e), str(e))
check("значения не изменились после отказов", tr.settings["amount"] == 10.0 and tr.settings["leverage"] == 1)
check("set('amount','25,5' нельзя, '25.5' можно)", tr.set("amount", "25.5") == 25.5)
path = os.path.join(tmp, "persist.json")
a, _ = make(path)
a.set("amount", 50)
a.set("leverage", 3)
b = T.Trader(path, "k", "s", defaults={"amount": 99})
check("настройки пережили перезапуск, env их не перебивает", b.settings["amount"] == 50.0 and b.settings["leverage"] == 3)
check("включённость пережила перезапуск (если есть ключи)", b.settings["enabled"] is True and b.enabled is True)
c = T.Trader(path, "", "")
check("без ключей автоторговля включённой не считается", c.settings["enabled"] is True and c.enabled is False and c.configured is False)
check("файл .tmp не остаётся", not os.path.exists(path + ".tmp"))
open(path, "w").write("{не json")
d_ = T.Trader(path, "k", "s")
check("испорченный файл → значения по умолчанию", d_.settings["amount"] == 10.0 and d_.trades == [])
open(path, "w").write(json.dumps({"settings": {"amount": "-7", "leverage": 4, "zzz": 1}, "trades": [{"id": "a", "status": "sending"}, "мусор", {"нет id": 1}]}))
e_ = T.Trader(path, "k", "s")
check("недопустимые сохранённые значения отбрасываются", e_.settings["amount"] == 10.0 and e_.settings["leverage"] == 4 and "zzz" not in e_.settings)
check("«sending» после перезапуска → «unknown», мусор в trades отброшен", [t["status"] for t in e_.trades] == ["unknown"])
check("pop_unreported отдаёт один раз", len(e_.pop_unreported()) == 1 and e_.pop_unreported() == [])

# ───────────────────────── подпись, часы ─────────────────────────
tr, fake = make()
eq, av = tr.balance()
check("баланс разобран (подпись GET принята биржей)", (eq, av) == (1000.5, 900.25), f"{eq} {av}")
check("ключ принят: query-api", tr.key_info()["can_trade"] is True)
bad = T.Trader(os.path.join(tmp, "badkey.json"), "KEY123", "НЕВЕРНЫЙ_СЕКРЕТ", session=fake, clock=clock)
try:
    bad.balance()
    check("неверный секрет → ошибка", False)
except T.TradeError as e:
    check("неверный секрет → понятная ошибка про подпись", e.code == 10004 and "BYBIT_API_SECRET" in str(e), str(e))
fake.offset_ms = 30_000     # часы телефона отстали на 30 с — окно запроса 10 с
tr3 = T.Trader(os.path.join(tmp, "skew.json"), "KEY123", "SECRET456", session=fake, clock=clock)
check("отставшие часы: бот сверяется с биржей и запрос проходит", tr3.balance()[0] == 1000.5 and abs(tr3._offset - 30_000) < 5)
fake.offset_ms = 0
tr4 = T.Trader(os.path.join(tmp, "skew2.json"), "KEY123", "SECRET456", session=fake, clock=clock)
tr4._synced = True
fake.offset_ms = 60_000     # часы разошлись уже после первой синхронизации
check("часы разошлись позже: ошибка 10002 → повторная сверка → успех", tr4.balance()[0] == 1000.5)
fake.offset_ms = 0
nokey = T.Trader(os.path.join(tmp, "nokey.json"), "", "", session=fake, clock=clock)
try:
    nokey.balance()
    check("без ключей — ошибка", False)
except T.TradeError as e:
    check("без ключей — понятная ошибка", "BYBIT_API_KEY" in str(e))
fake.fail["/v5/account/wallet-balance"] = 403
try:
    tr.balance()
    check("HTTP 403 → ошибка", False)
except T.TradeError as e:
    check("HTTP 403 → «доступ закрыт»", "403" in str(e))
fake.fail["/v5/account/wallet-balance"] = requests.ConnectionError("нет сети")
try:
    tr.balance()
    check("нет сети → NetworkError", False)
except T.NetworkError:
    check("нет сети → NetworkError", True)
fake.fail.clear()
fake.account = {"list": [{"totalEquity": "", "totalAvailableBalance": "", "coin": [{"coin": "USDT", "equity": "12", "walletBalance": "12", "availableToWithdraw": "7"}]}]}
check("пустые поля баланса: берётся USDT-монета", tr.balance() == (12.0, 7.0), str(tr.balance()))
fake.account = {"list": [{"totalEquity": "1000.5", "totalAvailableBalance": "900.25", "coin": []}]}

# ───────────────────────── открытие сделки ─────────────────────────
tr, fake = make()
tr.set("amount", 30)
out = tr.try_open(sig())
check("сделка открыта", out["status"] == "opened", str(out))
orders = fake.posts("/v5/order/create")
check("отправлен ровно один ордер", len(orders) == 1)
o = orders[0][2]
check("ордер: рыночный Buy, linear, positionIdx 0", (o["category"], o["side"], o["orderType"], o["positionIdx"]) == ("linear", "Buy", "Market", 0))
check("объём 30/150 = 0.2", o["qty"] == "0.2", o["qty"])
check("SL 148.50 и TP 153.00 от цены 150 (ATR 1, тейк 2)", o["stopLoss"] == "148.5" and o["takeProfit"] == "153", f'{o["stopLoss"]} {o["takeProfit"]}')
check("SL/TP на бирже: Full, по LastPrice", o["tpslMode"] == "Full" and o["tpTriggerBy"] == "LastPrice" and o["slTriggerBy"] == "LastPrice")
check("orderLinkId детерминированный и короткий", o["orderLinkId"].startswith("sb-") and len(o["orderLinkId"]) <= 36)
check("плечо выставлено до ордера", [c[1] for c in fake.calls if c[0] == "POST"][:1] == ["/v5/position/set-leverage"] and fake.posts("/v5/position/set-leverage")[0][2]["buyLeverage"] == "1")
rec = out["trade"]
check("запись сделки: статус open, order_id, qty, sl, tp, entry", rec["status"] == "open" and rec["order_id"] == "oid-1" and rec["qty"] == "0.2" and rec["entry"] == 150.0)
check("запись сохранена в файл", any(t["id"] == sig()["id"] and t["status"] == "open" for t in json.load(open(tr.path))["trades"]))
out2 = tr.try_open(sig())
check("тот же сигнал второй раз — duplicate, нового ордера нет", out2["status"] == "duplicate" and len(fake.posts("/v5/order/create")) == 1)
tr_re = T.Trader(tr.path, "KEY123", "SECRET456", session=fake, clock=clock)
check("после «перезапуска» тот же сигнал тоже не торгуется", tr_re.try_open(sig())["status"] == "duplicate")

# SELL
tr, fake = make()
tr.set("tp", 1)
tr.set("amount", 30)
out = tr.try_open(sig(id="x|SELL", dir="SELL"))
o = fake.posts("/v5/order/create")[0][2]
check("SELL: Sell, SL выше, TP ниже", o["side"] == "Sell" and o["stopLoss"] == "151.5" and o["takeProfit"] == "148.5", f'{o["stopLoss"]} {o["takeProfit"]}')

# плечо
tr, fake = make()
tr.set("leverage", 3)
tr.set("amount", 10)
fake.same_leverage = True
out = tr.try_open(sig())
check("плечо уже такое (110043) — не ошибка; объём = 10×3/150 → 0.2", out["status"] == "opened" and fake.posts("/v5/order/create")[0][2]["qty"] == "0.2")

# ───────────────────────── отказы по правилам риска ─────────────────────────
def expect_skip(name, setup, s=None, contains="", limit=False):
    tr, fake = make()
    tr.set("amount", 30)
    setup(tr, fake)
    out = tr.try_open(s or sig())
    nothing = not fake.posts("/v5/order/create")
    check(f"отказ: {name}", out["status"] == "skipped" and nothing and contains in out.get("reason", "")
          and bool(out.get("limit")) == limit, f"{out.get('status')} {out.get('reason')}")
    return tr, fake, out


def disabled(tr, fake):
    tr.set("enabled", False)
expect_skip("автоторговля выключена", disabled, contains="выключена")
expect_skip("сигнал устарел", lambda tr, f: None, sig(closed_at=int(NOW[0]) - 1500), "устарел")
expect_skip("цена ушла (ATR 1, цена 151.2)", lambda tr, f: f.tickers.update(SOLUSDT="151.2"), None, "ушла")
expect_skip("позиция по паре уже есть", lambda tr, f: f.positions.append({"symbol": "SOLUSDT", "size": "1"}), None, "уже есть")
expect_skip("позиций больше лимита", lambda tr, f: (tr.set("max_positions", 1), f.positions.append({"symbol": "ETHUSDT", "size": "1"})), None, "1 позиций из 1")
expect_skip("пары нет на Bybit", lambda tr, f: None, sig(symbol="NOPEUSDT", id="n"), "нет бессрочного")
expect_skip("торги по паре не идут", lambda tr, f: f.tickers.update(DEADUSDT="1"), sig(symbol="DEADUSDT", id="d"), "не идут")
expect_skip("не хватает свободных USDT", lambda tr, f: f.account["list"][0].update(totalAvailableBalance="10"), None, "свободно 10.00")
expect_skip("BTC при 30 USDT ×1 — меньше минимального объёма", lambda tr, f: None,
            sig(symbol="BTCUSDT", id="b", price=97000.0, atr=300.0), "нужно от 97.00")
expect_skip("плечо больше максимального", lambda tr, f: (tr.set("leverage", 100), f.instruments["SOLUSDT"]["leverageFilter"].update(maxLeverage="10")), None, "максимального")
expect_skip("ATR 0 — нельзя поставить стоп", lambda tr, f: None, sig(atr=0.0), "ушла" if False else "стоп-лосс")
tr, fake, out = expect_skip("дневной лимит убытка", lambda tr, f: f.closed.append(
    {"symbol": "ETHUSDT", "closedPnl": "-25.5", "updatedTime": str(int(NOW[0] * 1000) - 1000)}), None, "лимит убытка", limit=True)
check("дневной лимит: автоторговля выключилась", tr.settings["enabled"] is False and tr.enabled is False)
tr, fake = make()
fake.closed.append({"symbol": "ETHUSDT", "closedPnl": "-25.5", "updatedTime": str(int(NOW[0] * 1000) - 3 * 86400 * 1000)})
check("убыток трёхдневной давности лимит не задевает", tr.try_open(sig())["status"] == "opened")
tr, fake = make()
fake.closed += [{"symbol": "A", "closedPnl": "-15", "updatedTime": str(int(NOW[0] * 1000) - 5)},
                {"symbol": "B", "closedPnl": "+10", "updatedTime": str(int(NOW[0] * 1000) - 5)}]
check("убыток −15 и прибыль +10 за день (−5 при лимите 20) — торгуем", tr.try_open(sig())["status"] == "opened")
check("дневной лимит считается с начала суток по часовому поясу бота (UTC+5)", tr.day_start_ms() == (int(NOW[0]) + 5 * 3600) // 86400 * 86400 * 1000 - 5 * 3600 * 1000)

# ───────────────────────── сбои ─────────────────────────
tr, fake = make()
fake.fail["/v5/order/create"] = (110007, "ab not enough for new order")
out = tr.try_open(sig())
check("биржа отказала (110007) → error с понятным текстом", out["status"] == "error" and "не хватает средств" in out["reason"], str(out.get("reason")))
check("повторно тот же сигнал не пробуем", tr.try_open(sig())["status"] == "duplicate")

tr, fake = make()
fake.lose_reply_on_create = True
out = tr.try_open(sig())
check("ответ на ордер потерян, но ордер дошёл → считаем открытым", out["status"] == "opened" and out["trade"]["order_id"] == "oid-1" and out["trade"]["opened_ms"] > 0, str(out.get("reason")))
check("ордер не продублирован", len(fake.orders) == 1)

tr, fake = make()
fake.fail["/v5/order/create"] = requests.ConnectionError("обрыв")
out = tr.try_open(sig())
check("ордер не дошёл (обрыв до биржи) → error «не дошёл»", out["status"] == "error" and "не дошёл" in out["reason"], str(out.get("reason")))

tr, fake = make()
fake.fail["/v5/order/create"] = requests.ConnectionError("обрыв")
fake.fail["/v5/order/realtime"] = requests.ConnectionError("обрыв")
out = tr.try_open(sig())
check("не удалось выяснить судьбу ордера → unknown", out["status"] == "unknown" and "приложении Bybit" in out["reason"], str(out.get("reason")))
check("unknown отдаётся владельцу один раз", len(tr.pop_unreported()) == 1 and tr.pop_unreported() == [])

tr, fake = make()
fake.lose_reply_on_create = True
orig = fake.orders
fake.orders = {}
fake_request = fake.request
def rejected(method, url, data=None, headers=None, timeout=None):
    r = fake_request(method, url, data, headers, timeout) if "order/create" not in url else None
    return r
def create_then_lose(method, url, data=None, headers=None, timeout=None):
    if url.endswith("/v5/order/create"):
        fake.calls.append((method, "/v5/order/create", json.loads(data)))
        link = json.loads(data)["orderLinkId"]
        fake.orders[link] = {"orderId": "r1", "orderStatus": "Rejected"}
        raise requests.ConnectionError("потерян")
    return fake_request(method, url, data, headers, timeout)
fake.request = create_then_lose
out = tr.try_open(sig())
check("ордер дошёл, но биржа его отклонила → error", out["status"] == "error" and "Rejected" in out["reason"], str(out.get("reason")))

tr, fake = make()
fake.fail["/v5/position/list"] = requests.ConnectionError("нет сети")
out = tr.try_open(sig())
check("нет связи до ордера → error, ордера нет", out["status"] == "error" and not fake.posts("/v5/order/create"))

# ───────────────────────── закрытие сделок ─────────────────────────
tr, fake = make()
tr.try_open(sig())
check("пока позиция на бирже — сделка открыта", tr.sync_closed() == [] and tr.trades[0]["status"] == "open")
fake.positions.clear()
NOW[0] += 120
check("позиции нет, записи о PnL ещё нет → ждём", tr.sync_closed() == [] and tr.trades[0]["status"] == "open")
fake.closed.append({"symbol": "SOLUSDT", "closedPnl": "0.6", "avgExitPrice": "153.0", "updatedTime": str(int(NOW[0] * 1000))})
done = tr.sync_closed()
check("PnL появился → сделка закрыта с прибылью", len(done) == 1 and done[0]["status"] == "closed" and done[0]["pnl"] == 0.6 and done[0]["exit"] == 153.0, str(done))
check("закрытая сделка второй раз не сообщается", tr.sync_closed() == [])

tr, fake = make()
tr.try_open(sig())
fake.positions.clear()
NOW[0] += 60
tr.sync_closed()
NOW[0] += T.CLOSE_WAIT + 10
done = tr.sync_closed()
check("записи о PnL так и нет спустя 15 мин → закрыта без результата", len(done) == 1 and done[0]["pnl"] is None)

tr, fake = make()
tr.try_open(sig())
fake.positions.clear()
fake.closed.append({"symbol": "SOLUSDT", "closedPnl": "-9", "avgExitPrice": "100", "updatedTime": str(int(NOW[0] * 1000) - 7 * 24 * 3600 * 1000)})
check("старая запись о закрытии той же пары не засчитывается как результат этой сделки", tr.sync_closed() == [])

tr, fake = make()
tr.try_open(sig())
fake.positions.clear()
fake.closed += [{"symbol": "SOLUSDT", "closedPnl": "-1.0", "avgExitPrice": "148.5", "updatedTime": str(int(NOW[0] * 1000) + 10)},
                {"symbol": "SOLUSDT", "closedPnl": "-0.5", "avgExitPrice": "148.5", "updatedTime": str(int(NOW[0] * 1000) + 20)}]
done = tr.sync_closed()
check("закрытие частями: PnL суммируется", len(done) == 1 and done[0]["pnl"] == -1.5)

# recent / хранение
tr, fake = make()
for i in range(7):
    tr.try_open(sig(id=f"id{i}", symbol="SOLUSDT" if i == 0 else "NOPEUSDT"))
    NOW[0] += 1
rc = tr.recent(5)
check("recent: 5 записей, новые первыми", len(rc) == 5 and rc[0]["id"] == "id6")
tr.trades += [{"id": f"old{i}", "status": "closed", "at": i} for i in range(T.MAX_TRADES + 20)]
tr._save()
check("журнал сделок ограничен, открытые не теряются", len(tr.trades) <= T.MAX_TRADES and any(t["id"] == "id0" for t in tr.trades))

# check_connection
tr, fake = make()
info = tr.check_connection()
check("check_connection: всё есть", info["configured"] and info["key"]["can_trade"] and info["equity"] == 1000.5 and "error" not in info)
fake.fail["/v5/user/query-api"] = (10003, "API key is invalid")
info = tr.check_connection()
check("check_connection: ошибка ключа → в поле error, без исключения", "ключ API не найден" in info["error"])
info = T.Trader(os.path.join(tmp, "n.json"), "", "").check_connection()
check("check_connection без ключей", info["configured"] is False)

print("\nИТОГО:", "ALL OK" if ok else "ЕСТЬ ОШИБКИ")
sys.exit(0 if ok else 1)
