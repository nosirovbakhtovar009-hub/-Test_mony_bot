"""Тесты: напоминание перед выходом (journal + main), статистика экспираций, выход по времени на Bybit (trader + main)."""
import importlib.util
import os
import sys
import tempfile
import time
import types
from datetime import timedelta, timezone

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, REPO)
sys.path.insert(0, SCR)
spec = importlib.util.spec_from_file_location("botmain", REPO + "/main.py")
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)
import journal as J
import trader as T
from fake_bybit import FakeBybit

ok = True


def check(name, cond, extra=""):
    global ok
    print(("PASS" if cond else "FAIL"), name, extra)
    ok &= bool(cond)


tmp = tempfile.mkdtemp(prefix="exrem_")
cnt = [0]


def path(name):
    cnt[0] += 1
    return os.path.join(tmp, f"{name}{cnt[0]}.json")


# ═══════════════════════ ЖУРНАЛ: напоминания ═══════════════════════
BAR = 1_700_000_100 - 1_700_000_100 % 300      # открытие сигнальной свечи (кратно 5 минутам)
CLOSE = BAR + 300                              # закрытие сигнальной свечи
DUE = BAR + 4 * 300                            # выход: закрытие свечи BAR + 3×5 мин
SENT = CLOSE + 3


def res(bar=BAR, d="BUY", symbol="BTCUSDT", entry=100.0, source="bybit", score=6):
    return {"symbol": symbol, "tf": "5", "dir": d, "source": source, "closed_at": bar + 300,
            "cd": {"t": [bar - 300, bar], "c": [99.0, entry]}, "ev": {"score": score if d == "BUY" else -score}}


jr = J.Journal(path("j"), lambda *a: {"t": [0], "c": [0]})
jr.add(res(), "auto", 3, now=SENT, chat=7)
check("в записи нет лишних полей напоминаний сразу после добавления", "reminded" not in jr.entries[0])
check("exit = DUE: _due совпадает с расчётом", J.Journal._due(jr.entries[0]) == DUE)

for dt, want in ((-300, 0), (-61, 0), (-60, 1), (-30, 1), (-3, 1), (-2, 0), (0, 0)):
    n = len(jr.pending_reminders(now=DUE + dt, lead=60))
    check(f"окно напоминания: за {-dt} с до выхода → {want}", n == want, f"получено {n}")

check("lead=0 — напоминаний нет", jr.pending_reminders(now=DUE - 30, lead=0) == [])
jr.mark_reminded([(7, jr.entries[0]["id"])])
check("после mark_reminded чат больше не получает напоминание", jr.pending_reminders(now=DUE - 30, lead=60) == [])
check("mark_reminded сохраняется в файл", J.Journal(jr.path, None).entries[0]["reminded"] == [7])

# второй чат получил тот же сигнал позже: напомнить нужно только ему
jr.add(res(), "manual", 3, now=SENT + 5, chat=8)
due_now = jr.pending_reminders(now=DUE - 30, lead=60)
check("новый чат того же сигнала получает напоминание, старый — нет", [c for c, _ in due_now] == [8], str(due_now))

# демо-ставки и уже проверенные записи не напоминают, поздний сигнал — тоже
jr2 = J.Journal(path("j"), None)
jr2.add(res(symbol="ETHUSDT"), "paper", 3, now=SENT, chat=1)
jr2.add(res(symbol="SOLUSDT"), "auto", 3, now=DUE - 70, chat=1)          # пришёл за 70 с до выхода: напоминать нечего
jr2.add(res(symbol="XRPUSDT"), "auto", 3, now=DUE - 75, chat=1)          # ровно на границе: lead+15 = 75 → напомнить можно
jr2.add(res(symbol="LTCUSDT"), "auto", 3, now=SENT, chat=1)
jr2.entries[-1]["result"] = "win"
names = sorted(e["symbol"] for _, e in jr2.pending_reminders(now=DUE - 30, lead=60))
check("демо-ставка, слишком поздний сигнал и проверенная запись пропущены", names == ["XRPUSDT"], str(names))

# ═══════════════════════ ЖУРНАЛ: исходы по срокам ═══════════════════════
NOWJ = [BAR + 300]
candles = {BAR + h * 300: c for h, c in enumerate([100.0, 101.0, 99.0, 100.0, 102.0, 100.5, 98.0, 97.0])}
fcalls = []


def fetch(symbol, source, tf):
    fcalls.append((symbol, source, tf))
    ts = [t for t in sorted(candles) if t + 300 <= NOWJ[0]]
    return {"t": ts, "c": [candles[t] for t in ts]}


jh = J.Journal(path("jh"), fetch)
jh.add(res(entry=100.0), "auto", 3, now=SENT, chat=1)
check("до закрытия первой свечи исходов нет и к источнику не ходим", jh.settle_horizons(now=NOWJ[0]) == 0 and not fcalls)
NOWJ[0] = BAR + 2 * 300 + 300 + J.MARGIN          # закрылись свечи выхода для 1 и 2 свечей (BAR+300, BAR+600)
n = jh.settle_horizons(now=NOWJ[0])
e = jh.entries[0]
check("через 2 свечи известны исходы для 1 и 2 свечей", e["by_h"] == {"1": "win", "2": "loss"} and n == 2, str(e.get("by_h")))
NOWJ[0] = BAR + 7 * 300 + J.MARGIN
fcalls.clear()
jh.settle_horizons(now=NOWJ[0])
check("все сроки посчитаны: win, loss, tie, win, loss", [e["by_h"][str(h)] for h in J.HORIZONS] ==
      ["win", "loss", "tie", "win", "loss"] and e.get("h_done") is True, str(e["by_h"]))
check("сигнал без нового исхода больше не запрашивает свечи", (fcalls.clear(), jh.settle_horizons(now=NOWJ[0]), not fcalls)[2])
jh.settle(now=NOWJ[0])
check("исход при экспирации 3 свечи в by_h совпадает с итогом settle()", e["result"] == "tie" and e["by_h"]["3"] == "tie")
check("by_h сохранён в файл", J.Journal(jh.path, None).entries[0]["by_h"]["6"] == "loss")

# SELL: знак меняется
jh.add(res(bar=BAR, d="SELL", symbol="ETHUSDT", entry=100.0), "manual", 3, now=SENT, chat=1)
jh.settle_horizons(now=NOWJ[0])
sell = next(x for x in jh.entries if x["symbol"] == "ETHUSDT")
check("SELL: рост цены — поражение, падение — победа", sell["by_h"]["1"] == "loss" and sell["by_h"]["2"] == "win", str(sell["by_h"]))

stats = jh.horizon_stats()
check("horizon_stats считает обе записи", stats[1] == (1, 1, 0) and stats[3] == (0, 0, 2), str(stats))

# старая запись (старше окна) помечается и не запрашивает свечи; демо-ставки пропускаются
jo = J.Journal(path("jo"), fetch)
old_bar = NOWJ[0] - J.HORIZON_WINDOW - 3600
old_bar -= old_bar % 300
jo.add(res(bar=old_bar), "auto", 3, now=old_bar + 303, chat=1)
jo.add(res(bar=BAR, symbol="SOLUSDT"), "paper", 3, now=SENT, chat=1)
fcalls.clear()
jo.settle_horizons(now=NOWJ[0])
check("старая запись: h_done без by_h и без запроса свечей", jo.entries[0].get("h_done") and "by_h" not in jo.entries[0] and not fcalls)
check("демо-ставка не получает by_h", "by_h" not in jo.entries[1] and not jo.entries[1].get("h_done"))
check("horizon_stats не считает демо-ставки и старые записи", all(v == (0, 0, 0) for v in jo.horizon_stats().values()))

# свечи выхода нет, а более новая есть → void; источник недоступен → ничего не меняется
gap = {BAR + h * 300: 100.0 + h for h in (0, 2, 3, 4, 5, 6, 7)}       # нет свечи h=1


def fetch_gap(symbol, source, tf):
    ts = sorted(t for t in gap if t + 300 <= NOWJ[0])
    return {"t": ts, "c": [gap[t] for t in ts]}


jg = J.Journal(path("jg"), fetch_gap)
jg.add(res(), "auto", 3, now=SENT, chat=1)
jg.settle_horizons(now=NOWJ[0])
check("нет свечи выхода при более новой свече → void", jg.entries[0]["by_h"]["1"] == "void" and jg.entries[0]["by_h"]["2"] == "win")


def fetch_fail(*a):
    raise RuntimeError("нет связи")


jf = J.Journal(path("jf"), fetch_fail)
jf.add(res(), "auto", 3, now=SENT, chat=1)
check("сбой источника: исходов нет, запись не помечена выполненной", jf.settle_horizons(now=NOWJ[0]) == 0 and not jf.entries[0].get("h_done"))

# ═══════════════════════ main: напоминания ═══════════════════════
SEND = []
FAIL = {}


def fake_send(chat, text, kb=None):
    SEND.append((chat, text))
    return FAIL.get(chat, {"ok": True})


m.send = fake_send
m.REMIND_SEC = 60
m.JOURNAL = J.Journal(path("mj"), None)
m.JOURNAL.add(res(symbol="BTCUSDT"), "auto", m.EXPIRY_CANDLES, now=SENT, chat=7)
m.JOURNAL.add(res(symbol="ETHUSDT", d="SELL", entry=3500.5), "auto", m.EXPIRY_CANDLES, now=SENT, chat=7)
m.JOURNAL.add(res(symbol="BTCUSDT"), "auto", m.EXPIRY_CANDLES, now=SENT, chat=9)
check("EXPIRY_CANDLES в тесте равен 3 (так считали DUE)", m.EXPIRY_CANDLES == 3)

check("до окна ничего не отправляется", m.notify_reminders(DUE - 90) == 0 and not SEND)
sent = m.notify_reminders(DUE - 55)
by = {}
for c, t in SEND:
    by.setdefault(c, []).append(t)
check("два чата → два сообщения, чат 7 получил один сигнал-список из двух пар", sent == 2 and len(SEND) == 2 and len(by[7]) == 1, str(SEND))
t7 = by[7][0]
check("текст: заголовок, обе пары, направления, время экспирации и остаток",
      "Скоро выход" in t7 and "BTCUSDT" in t7 and "ETHUSDT" in t7 and "вверх" in t7 and "вниз" in t7
      and m.fmt_hms(DUE) in t7 and "через 55 с" in t7 and "3 500.50" in t7.replace("3500.50", "3 500.50"), t7)
SEND.clear()
check("повторная проверка в том же окне не шлёт повторно", m.notify_reminders(DUE - 50) == 0 and not SEND)

# ошибка сети: повтор на следующей проверке; 403: больше не повторяем
m.JOURNAL = J.Journal(path("mj"), None)
m.JOURNAL.add(res(symbol="SOLUSDT"), "auto", 3, now=SENT, chat=21)
m.JOURNAL.add(res(symbol="SOLUSDT"), "auto", 3, now=SENT, chat=22)
FAIL[21] = {"ok": False, "error_code": 500}
FAIL[22] = {"ok": False, "error_code": 403}
SEND.clear()
check("сбой 500 и блокировка 403 — ничего не доставлено", m.notify_reminders(DUE - 55) == 0 and len(SEND) == 2)
SEND.clear()
FAIL.clear()
check("повтор: 500 → отправится снова, 403 → не повторяется", m.notify_reminders(DUE - 50) == 1 and [c for c, _ in SEND] == [21], str(SEND))
m.REMIND_SEC = 0
SEND.clear()
m.JOURNAL.add(res(symbol="XRPUSDT"), "auto", 3, now=SENT, chat=31)
check("REMIND_SEC=0 — напоминаний нет", m.notify_reminders(DUE - 30) == 0 and not SEND)
m.REMIND_SEC = 60

# больше RESULT_MAX_LINES сигналов: уходят частями по минуте
m.JOURNAL = J.Journal(path("mj"), None)
for i in range(m.RESULT_MAX_LINES + 3):
    m.JOURNAL.add(res(symbol=f"PAIR{i:02d}USDT"), "auto", 3, now=SENT + i % 3, chat=5)
SEND.clear()
m.notify_reminders(DUE - 40)
m.notify_reminders(DUE - 35)
all_text = "\n".join(t for _, t in SEND)
check("20 сигналов: два сообщения, каждый сигнал упомянут один раз",
      len(SEND) == 2 and all(all_text.count(f"PAIR{i:02d}USDT") == 1 for i in range(m.RESULT_MAX_LINES + 3)))

src = open(REPO + "/main.py", encoding="utf-8").read()
check("reminder_loop запускается вместе с журналом", "target=reminder_loop" in src and "settle_horizons" in src)
check("текст /auto упоминает напоминание", "⏰ За" in src)

# ═══════════════════════ main: раздел «какая экспирация лучше» ═══════════════════════
check("пустая статистика — раздела нет", m.horizon_lines({h: (0, 0, 0) for h in J.HORIZONS}) == [])
few = "\n".join(m.horizon_lines({1: (3, 2, 0), 2: (2, 3, 0), 3: (4, 1, 0), 4: (0, 0, 0), 6: (0, 0, 0)}))
check("мало данных: нет выбора лучшего, сказано сколько нужно",
      "нужно хотя бы 30" in few and "ничего не подбирает" in few and "◀ сейчас" in few and "лучшая" not in few.lower(), few)
many = "\n".join(m.horizon_lines({1: (25, 10, 0), 2: (20, 15, 0), 3: (18, 17, 0), 4: (0, 0, 0), 6: (0, 0, 0)}))
check("много данных и сильный срок: названы сроки выше безубытка и оговорка про выбор по тем же данным",
      "Выше безубытка" in many and "1 св." in many and "по тем же данным" in many, many)
flat = "\n".join(m.horizon_lines({1: (18, 17, 0), 2: (17, 18, 0), 3: (19, 16, 0), 4: (16, 19, 0), 6: (15, 20, 0)}))
check("много данных, но ничего не доказано: сказано про случайность", "в пределах случайности" in flat, flat)

m.JOURNAL = J.Journal(path("mj"), None)
m.JOURNAL.add(res(), "auto", 3, now=SENT, chat=1)
m.JOURNAL.entries[0].update(result="win", exit=102.0, by_h={"1": "win", "2": "loss", "3": "win", "4": "win", "6": "loss"})
jtxt = m.format_journal()
check("/journal содержит раздел про сроки", "Какая экспирация работает лучше" in jtxt and "3 св. (15 мин)" in jtxt, jtxt[-700:])

# ═══════════════════════ trader: выход по времени ═══════════════════════
NOW = [1_700_000_000.0]
clock = lambda: NOW[0]


def make(**kw):
    fake = FakeBybit(clock)
    tr = T.Trader(path("t"), "KEY123", "SECRET456", session=fake, clock=clock, tz=timezone(timedelta(hours=5)), **kw)
    tr.set("enabled", True)
    tr.set("amount", 30)
    return tr, fake


def sig(sid="SOLUSDT|5|1700000000|BUY", exit_after=900, **kw):
    s = {"id": sid, "symbol": "SOLUSDT", "dir": "BUY", "tf": "5", "score": 6, "price": 150.0, "atr": 1.0,
         "closed_at": int(NOW[0]) - 5, "exit_at": int(NOW[0]) - 5 + exit_after}
    s.update(kw)
    return s


def open_trade(tr, **kw):
    out = tr.try_open(sig(**kw))
    assert out["status"] == "opened", out
    return out["trade"]


# настройка time_exit
check("time_exit по умолчанию включён", T.DEFAULTS["time_exit"] is True)
check("clean(time_exit): off/вкл/0/1", (T.Trader.clean("time_exit", "off"), T.Trader.clean("time_exit", "вкл"),
                                       T.Trader.clean("time_exit", 0), T.Trader.clean("time_exit", 1)) == (False, True, False, True))
try:
    T.Trader.clean("time_exit", "может")
    check("clean(time_exit): мусор → ValueError", False)
except ValueError:
    check("clean(time_exit): мусор → ValueError", True)

tr, fake = make()
rec = open_trade(tr)
check("exit_at записан в сделку", rec["exit_at"] == int(NOW[0]) - 5 + 900)
n0 = len(fake.calls)
NOW[0] += 800
check("до срока close_due ничего не делает и не ходит на биржу", tr.close_due() == [] and len(fake.calls) == n0)
NOW[0] = rec["exit_at"] + 1
evs = tr.close_due()
check("в срок отправлен один закрывающий ордер", len(fake.reduce_calls) == 1 and [e["event"] for e in evs] == ["filled"], str(evs))
rc = fake.reduce_calls[0]
check("ордер: Market, reduceOnly, сторона обратная, объём сделки, positionIdx 0",
      rc["orderType"] == "Market" and rc["reduceOnly"] is True and rc["side"] == "Sell" and rc["qty"] == rec["qty"]
      and rc["positionIdx"] == 0 and rc["symbol"] == "SOLUSDT", str(rc))
check("номер ордера выхода: sbx-…, не длиннее 36 символов, не равен номеру входа",
      rc["orderLinkId"].startswith("sbx-") and len(rc["orderLinkId"]) <= 36 and rc["orderLinkId"] != rec["link_id"])
check("в ордере выхода нет стоп-лосса и тейк-профита", "stopLoss" not in rc and "takeProfit" not in rc)
check("позиция на «бирже» закрыта", fake.positions == [])
check("состояние: filled, exit_ms и номер ордера записаны", rec["exit_state"] == "filled" and rec["exit_ms"] and rec["exit_order"].startswith("oid-"))
n1 = len(fake.calls)
check("повторный вызов после завершения выхода ничего не делает", tr.close_due() == [] and len(fake.calls) == n1)
done = tr.sync_closed()
check("sync_closed: сделка закрыта с PnL из строки нашего ордера", len(done) == 1 and rec["status"] == "closed" and rec["pnl"] == 0.5
      and rec["exit"] == 150.0, str(rec))
check("форматирование: «закрыта по времени»", "по времени" in m.format_trade_closed(rec))

# выход по времени выключен — ни одного запроса
tr, fake = make()
rec = open_trade(tr)
tr.set("time_exit", False)
NOW[0] = rec["exit_at"] + 5
n0 = len(fake.calls)
check("time_exit=выкл: close_due ничего не делает", tr.close_due() == [] and len(fake.calls) == n0 and not fake.reduce_calls)
tr.set("time_exit", True)
tr.set("enabled", False)
check("автоторговля выключена, но выход по времени работает", [e["event"] for e in tr.close_due()] == ["filled"] and len(fake.reduce_calls) == 1)

# без ключей
tr0 = T.Trader(path("t"), "", "", session=FakeBybit(clock), clock=clock)
check("без ключей close_due → []", tr0.close_due() == [])

# MIN_HOLD: до выхода меньше 30 секунд — по времени не закрываем
tr, fake = make()
rec = open_trade(tr, exit_after=20)
check("срок слишком близко: exit_at сброшен, сделка живёт до SL/TP", rec["exit_at"] is None)
NOW[0] += 5000
check("и по времени не закрывается", tr.close_due() == [] and not fake.reduce_calls)
tr, fake = make()
rec = tr.try_open({k: v for k, v in sig().items() if k != "exit_at"})["trade"]
check("сигнал без exit_at (старый формат): сделка без времени выхода", rec["exit_at"] is None)

# позицию уже закрыл стоп-лосс
tr, fake = make()
rec = open_trade(tr)
fake.positions.clear()
fake.closed.append({"symbol": "SOLUSDT", "closedPnl": "-1.2", "avgExitPrice": "148.5", "updatedTime": str(int(NOW[0] * 1000) + 60000), "orderId": "sl-1"})
NOW[0] = rec["exit_at"] + 2
evs = tr.close_due()
check("позиции нет (сработал стоп) → «gone», ордер не отправляется", [e["event"] for e in evs] == ["gone"] and not fake.reduce_calls)
done = tr.sync_closed()
check("sync_closed показывает убыток стопа, без пометки «по времени»", done and rec["pnl"] == -1.2 and "по времени" not in m.format_trade_closed(rec))

# позиция в другую сторону / более новая — не трогаем
tr, fake = make()
rec = open_trade(tr)
fake.positions[0]["side"] = "Sell"
NOW[0] = rec["exit_at"] + 2
evs = tr.close_due()
check("позиция в другую сторону: «foreign», ордера нет", [e["event"] for e in evs] == ["foreign"] and not fake.reduce_calls and rec["status"] == "open")
check("после «foreign» повторов нет", tr.close_due() == [])
tr, fake = make()
rec = open_trade(tr)
fake.positions[0]["createdTime"] = str(rec["opened_ms"] + 5 * 60000)
NOW[0] = rec["exit_at"] + 2
check("позиция создана позже нашей: «foreign»", [e["event"] for e in tr.close_due()] == ["foreign"] and not fake.reduce_calls)
tr, fake = make()
rec = open_trade(tr)
fake.positions[0]["createdTime"] = str(rec["opened_ms"] - 300)
NOW[0] = rec["exit_at"] + 2
check("createdTime нашей позиции (чуть раньше записи) не мешает", [e["event"] for e in tr.close_due()] == ["filled"])

# объём: закрываем только свой
tr, fake = make()
rec = open_trade(tr)
fake.positions[0]["size"] = "0.5"
NOW[0] = rec["exit_at"] + 2
tr.close_due()
check("в позиции больше нашего объёма: закрываем только свой", fake.reduce_calls[0]["qty"] == rec["qty"] and fake.positions and float(fake.positions[0]["size"]) > 0.29)
tr, fake = make()
rec = open_trade(tr)
fake.positions[0]["size"] = "0.1"
NOW[0] = rec["exit_at"] + 2
tr.close_due()
check("в позиции меньше нашего объёма: закрываем сколько есть", fake.reduce_calls[0]["qty"] == "0.1" and not fake.positions)

# потерянный ответ на ордер выхода
tr, fake = make()
rec = open_trade(tr)
fake.lose_reply_on_reduce = True
NOW[0] = rec["exit_at"] + 2
evs = tr.close_due()
check("ответ потерян: событий нет, ордер дошёл", evs == [] and len(fake.reduce_calls) == 1 and rec.get("exit_link"))
evs = tr.close_due()
check("следующая проверка: позиции нет, ордер найден по номеру → «filled»", [e["event"] for e in evs] == ["filled"] and rec["exit_state"] == "filled"
      and len(fake.reduce_calls) == 1, str(evs))
check("exit_order взят у найденного ордера", rec["exit_order"].startswith("oid-"))
done = tr.sync_closed()
check("sync_closed: PnL строки этого ордера", done and rec["pnl"] == 0.5)

# ответ потерян и ордер НЕ дошёл: повтор с тем же номером
tr, fake = make()
rec = open_trade(tr)
fake.fail_once["/v5/order/create"] = __import__("requests").ConnectionError("нет сети")
NOW[0] = rec["exit_at"] + 2
check("ордер не дошёл: события нет, состояние не меняется", tr.close_due() == [] and not fake.reduce_calls and rec.get("exit_state") is None)
evs = tr.close_due()
check("повтор отправляет ордер с тем же номером", [e["event"] for e in evs] == ["filled"] and fake.reduce_calls[0]["orderLinkId"] == rec["exit_link"])

# биржа повторно отклоняет дубль (110072) → считаем отправленным
tr, fake = make()
rec = open_trade(tr)
NOW[0] = rec["exit_at"] + 2
link = T.Trader._exit_link(rec)
fake.orders[link] = {"orderId": "oid-dup", "orderLinkId": link, "orderStatus": "New", "symbol": "SOLUSDT"}
evs = tr.close_due()
check("110072 (дубль) → состояние «sent», без падения", [e["event"] for e in evs] == ["sent"] and rec["exit_state"] == "sent", str(evs))

# ордер выхода отклонён биржей: новая попытка с новым номером
tr, fake = make()
rec = open_trade(tr)
fake.reduce_status = "Rejected"
NOW[0] = rec["exit_at"] + 2
e1 = tr.close_due()
check("первый ордер отклонён биржей: событие «sent», позиция на месте", [e["event"] for e in e1] == ["sent"] and fake.positions)
e2 = tr.close_due()
check("следующая проверка видит отказ, сбрасывает состояние и считает попытку", e2 == [] and rec["exit_state"] is None and rec["exit_attempt"] == 1)
fake.reduce_status = "Filled"
e3 = tr.close_due()
links = [c["orderLinkId"] for c in fake.reduce_calls]
check("третья проверка: новый номер ордера, позиция закрыта", [e["event"] for e in e3] == ["filled"] and len(set(links)) == 2 and not fake.positions, str(links))

# сбои связи: предупреждение после 3-й неудачи, отказ после EXIT_GIVE_UP
tr, fake = make()
rec = open_trade(tr)
fake.fail["/v5/position/list"] = (10006, "rate limit")
NOW[0] = rec["exit_at"] + 2
got = [tr.close_due() for _ in range(5)]
kinds = [[e["event"] for e in g] for g in got]
check("неудачи 1–2 молчат, 3-я предупреждает один раз, 4–5 снова молчат", kinds == [[], [], ["retry"], [], []], str(kinds))
NOW[0] = rec["exit_at"] + T.EXIT_GIVE_UP + 1
g = tr.close_due()
check("после EXIT_GIVE_UP — «failed» и больше попыток нет", [e["event"] for e in g] == ["failed"] and rec["exit_state"] == "failed" and tr.close_due() == [])
del fake.fail["/v5/position/list"]
check("после «failed» биржа не получает закрывающих ордеров", not fake.reduce_calls and rec["status"] == "open")

# сбой, потом успех: счётчики не мешают
tr, fake = make()
rec = open_trade(tr)
fake.fail_once["/v5/position/list"] = (10006, "rate limit")
NOW[0] = rec["exit_at"] + 2
check("одиночный сбой — молча, затем выход проходит", tr.close_due() == [] and [e["event"] for e in tr.close_due()] == ["filled"])

# 110017 при гонке: позиция исчезла между запросами → gone; а если позиция есть — это ошибка
tr, fake = make()
rec = open_trade(tr)
NOW[0] = rec["exit_at"] + 2
orig = fake.request


def racy(method, url, data=None, headers=None, timeout=None):
    if url.endswith("/v5/order/create") and "reduceOnly" in (data or ""):
        fake.positions.clear()            # позиция закрылась (стоп) за мгновение до нашего ордера
    return orig(method, url, data=data, headers=headers, timeout=timeout)


fake.request = racy
evs = tr.close_due()
check("гонка со стопом: 110017 и позиции нет → «gone»", [e["event"] for e in evs] == ["gone"] and rec["exit_state"] == "gone", str(evs))

tr, fake = make()
rec = open_trade(tr)
NOW[0] = rec["exit_at"] + 2
fake.fail_once["/v5/order/create"] = (110017, "orderQty will be truncated to zero")
check("110017 при живой позиции — ошибка с повтором, а не «позиции нет»", tr.close_due() == [] and rec.get("exit_state") is None and rec["exit_tries"] == 1)
check("и следующая попытка закрывает", [e["event"] for e in tr.close_due()] == ["filled"])

# две сделки по одному символу подряд: PnL не путаются
tr, fake = make()
a = open_trade(tr)
NOW[0] = a["exit_at"] + 1
tr.close_due()
NOW[0] += 4
b = open_trade(tr, sid="SOLUSDT|5|1700000900|BUY")
check("новая сделка по тому же символу открыта сразу после выхода", b["status"] == "open" and len(fake.positions) == 1)
done = tr.sync_closed()
check("sync_closed закрывает только первую сделку и берёт её PnL", [t["id"] for t in done] == [a["id"]] and a["pnl"] == 0.5 and b["status"] == "open")
fake.positions.clear()
fake.closed.append({"symbol": "SOLUSDT", "closedPnl": "-2.0", "avgExitPrice": "148.0", "updatedTime": str(int(NOW[0] * 1000) + 90000), "orderId": "sl-b"})
NOW[0] += 100
done = tr.sync_closed()
check("вторая сделка получает только свой PnL (−2.0), а не сумму с первой", done and b["pnl"] == -2.0, str(b.get("pnl")))

# сохранение
tr, fake = make()
rec = open_trade(tr)
tr.set("time_exit", False)
tr2 = T.Trader(tr.path, "KEY123", "SECRET456", session=fake, clock=clock)
check("time_exit=выкл переживает перезапуск, exit_at в записи сохранён", tr2.settings["time_exit"] is False and tr2.trades[0]["exit_at"] == rec["exit_at"])
tr3 = T.Trader(path("t"), "KEY123", "SECRET456", session=fake, clock=clock, defaults={"time_exit": 0})
check("env TRADE_TIME_EXIT=0 выключает по умолчанию", tr3.settings["time_exit"] is False)

# ═══════════════════════ main: меню и сообщения ═══════════════════════
OWNER, STRANGER = 111, 222
m.OWNER_ID = OWNER
MSG = []
m.send = lambda chat, text, kb=None: (MSG.append((chat, text, kb)), {"ok": True})[1]
m.typing = lambda chat: None
NOWM = NOW
fake2 = FakeBybit(clock)
m.TRADER = T.Trader(path("t"), "KEY123", "SECRET456", session=fake2, clock=clock, tz=m.TZ)
m.TRADER.set("amount", 30)


def btns(kb):
    return [(b["text"], b["callback_data"]) for row in (kb or {}).get("inline_keyboard", []) for b in row]


txt = m.trade_text()
check("панель: строка о выходе по времени (включён), указаны минуты", "Выход по времени: <b>включён</b>" in txt and f"через {m.exit_minutes()} мин" in txt)
check("кнопка переключения выхода по времени в панели", ("⏱ Выход по времени: ✅ вкл", "trade:tx") in btns(m.trade_keyboard()))
check("подтверждение включения упоминает выход по времени", "выход по времени" in m.confirm_text())
MSG.clear()
m.handle_callback(OWNER, "trade:tx")
check("кнопка выключает выход по времени", m.TRADER.settings["time_exit"] is False and "Выход по времени выключен" in MSG[-1][1]
      and "Выход по времени: выкл" in MSG[-1][1] and ("⏱ Выход по времени: выкл", "trade:tx") in btns(MSG[-1][2]), MSG[-1][1][:200])
check("подтверждение при выключенном выходе его не упоминает", "выход по времени" not in m.confirm_text())
m.handle_text(OWNER, "/trade exit on")
check("/trade exit on включает", m.TRADER.settings["time_exit"] is True and "Выход по времени включён" in MSG[-1][1])
m.handle_text(OWNER, "/trade exit off")
check("/trade exit off выключает", m.TRADER.settings["time_exit"] is False)
m.handle_text(OWNER, "/trade exit abc")
check("/trade exit abc — подсказка, настройка не меняется", m.TRADER.settings["time_exit"] is False and "/trade exit on" in MSG[-1][1])
m.handle_text(OWNER, "/trade tx")
check("/trade tx без аргумента переключает", m.TRADER.settings["time_exit"] is True)
n = len(MSG)
m.handle_callback(STRANGER, "trade:tx")
m.handle_text(STRANGER, "/trade exit off")
check("чужой не может менять выход по времени", m.TRADER.settings["time_exit"] is True and all("только владельцу" in t or "Автоторговля" in t for _, t, _ in MSG[n:]), str(MSG[n:]))

rec = {"id": "x", "symbol": "SOLUSDT", "dir": "BUY", "tf": "5", "score": 6, "entry": 150.0, "qty": "0.2", "amount": 30.0, "leverage": 1,
       "sl": "148.5", "tp": "153", "exit_at": 1_700_000_900}
check("сообщение об открытии: время выхода по времени", f"закроет позицию по времени в {m.fmt_hms(1_700_000_900)}" in m.format_trade_opened(rec))
m.TRADER.set("time_exit", False)
check("при выключенном выходе в сообщении об открытии строки нет", "по времени" not in m.format_trade_opened(rec))
m.TRADER.set("time_exit", True)
closed = dict(rec, status="closed", pnl=-0.4, exit=149.6, exit_state="filled")
check("сообщение о закрытии: «Закрыта ботом по времени»", "Закрыта ботом по времени" in m.format_trade_closed(closed))
check("без exit_state строки нет", "по времени" not in m.format_trade_closed(dict(closed, exit_state=None)))
check("без PnL тоже пометка", "по времени" in m.format_trade_closed(dict(closed, pnl=None)))
check("список позиций упоминает выход по времени", "по времени" in m.format_positions([{"side": "Buy", "symbol": "SOLUSDT", "size": "0.2"}]))

r = {"symbol": "SOLUSDT", "tf": "5", "dir": "BUY", "cd": {"t": [1_700_000_000], "last": 150.0}, "ev": {"score": 5, "atr": 1.0},
     "closed_at": 1_700_000_300}
check("trade_signal: exit_at = закрытие свечи + экспирация", m.trade_signal(r)["exit_at"] == 1_700_000_300 + 5 * 60 * m.EXPIRY_CANDLES)

# handle_time_exits: уведомления владельцу только о проблемах
OWN = []
m.notify_owner = lambda text, kb=None: OWN.append(text)
tr, fk = m.TRADER, fake2
tr.set("enabled", True)
rec = tr.try_open(sig(sid="SOLUSDT|5|1700001000|BUY"))["trade"]
assert rec["status"] == "open", rec
NOW[0] = rec["exit_at"] + 2
fk.fail["/v5/position/list"] = (10006, "rate limit")
for _ in range(3):
    ev = m.handle_time_exits()
check("3-я неудача: владелец получает предупреждение", len(OWN) == 1 and "Не получается закрыть по времени" in OWN[0] and "SOLUSDT" in OWN[0], str(OWN))
NOW[0] = rec["exit_at"] + T.EXIT_GIVE_UP + 1
m.handle_time_exits()
check("отказ: владелец получает сообщение с просьбой закрыть вручную", len(OWN) == 2 and "Не удалось закрыть по времени" in OWN[1] and "вручную" in OWN[1])
del fk.fail["/v5/position/list"]
fk.positions.clear()
OWN.clear()
NOW[0] += 10
tr2 = tr.try_open(sig(sid="SOLUSDT|5|1700002000|SELL", dir="SELL", price=150.0, closed_at=int(NOW[0]) - 5, exit_at=int(NOW[0]) + 895))
rec2 = tr2["trade"]
fk.positions[0]["side"] = "Buy"        # чужая позиция в другую сторону
NOW[0] = rec2["exit_at"] + 2
m.handle_time_exits()
check("чужая позиция: владельцу — спокойная справка, что бот её не трогает", len(OWN) == 1 and "По времени не закрываю" in OWN[0] and "ручная" in OWN[0], str(OWN))
fk.positions.clear()

# trade_loop: один оборот — закрытие по времени и сообщение о закрытой сделке
tr, fk = make()
m.TRADER = tr
rec = open_trade(tr, sid="SOLUSDT|5|1700003000|BUY")
NOW[0] = rec["exit_at"] + 2
OWN.clear()


class Stop(Exception):
    pass


real_sleep = time.sleep
sleeps = []


def fake_sleep(sec):
    sleeps.append(sec)
    raise Stop


time.sleep = fake_sleep
try:
    m.trade_loop()
except Stop:
    pass
finally:
    time.sleep = real_sleep
check("trade_loop: сделка закрыта по времени и владелец получил итог с пометкой", len(fk.reduce_calls) == 1 and rec["status"] == "closed"
      and any("Закрыта ботом по времени" in t for t in OWN), str(OWN))
check("trade_loop спит TRADE_TICK секунд между проверками", sleeps == [m.TRADE_TICK] and m.TRADE_TICK <= 10)

print("\nИТОГО:", "ALL OK" if ok else "ЕСТЬ ОШИБКИ")
sys.exit(0 if ok else 1)
