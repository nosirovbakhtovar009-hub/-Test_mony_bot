import importlib.util
import os
import re
import sys
import tempfile
import threading
import time as real_time

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)
spec = importlib.util.spec_from_file_location("botmain", REPO + "/main.py")
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)

ok = True


def check(name, cond, extra=""):
    global ok
    print(("PASS" if cond else "FAIL"), name, extra)
    ok &= bool(cond)


tmp = tempfile.mkdtemp(prefix="demotest_")
BAR = (int(real_time.time()) // 300) * 300 - 3600
CLK = [BAR + 330]
clock = lambda: CLK[0]
CANDLES = {}
SENT = []
SEND_RESULT = [{"ok": True}]


def fake_send(chat, text, kb=None):
    SENT.append((chat, text, kb))
    return dict(SEND_RESULT[0])


m.send = fake_send
m.typing = lambda chat: None


class Wake:
    def __init__(self):
        self.n = 0

    def set(self):
        self.n += 1

    def clear(self):
        pass

    def wait(self, t):
        raise SystemExit


m._wake = Wake()
cnt = [0]


def fetch(symbol, source, tf):
    if (symbol, tf) not in CANDLES:
        raise RuntimeError("нет свечей")
    return CANDLES[(symbol, tf)]


def new_paper(**kw):
    cnt[0] += 1
    a = m.paper.PaperAccount(os.path.join(tmp, f"p{cnt[0]}.json"), os.path.join(tmp, f"t{cnt[0]}.json"), fetch, 3,
                             payout=85.0, clock=clock, **kw)
    m.PAPER = a
    return a


def say(chat, text):
    n = len(SENT)
    m.handle_text(chat, text)
    return SENT[n:]


def press(chat, data):
    n = len(SENT)
    m.handle_callback(chat, data)
    return SENT[n:]


def btns(kb):
    return [(b["text"], b["callback_data"]) for row in (kb or {}).get("inline_keyboard", []) for b in row]


def mk(symbol="EURUSD", d="BUY", source="yahoo", stale=False, edge=None, entry=1.1, score=5, closed=None):
    return {"symbol": symbol, "source": source, "tf": "5", "dir": d, "raw_dir": d, "stale": stale, "closed_at": closed if closed is not None else BAR + 300,
            "cd": {"t": [BAR - 300, BAR], "c": [1.0, entry], "last": entry}, "ind": {},
            "ev": {"score": score if d != "SELL" else -score, "atr": 0.001}, "edge": edge or {}}


def candles(symbol, exit_close, tf="5", exp=3):
    t = [BAR + i * int(tf) * 60 for i in range(exp + 2)]
    c = [1.1] * len(t)
    c[exp] = exit_close
    CANDLES[(symbol, tf)] = {"t": t, "c": c}


OWNER, STRANGER = 111, 222
m.OWNER_ID = OWNER
a = new_paper()

# ───────────────────────── меню, справка, команды ─────────────────────────
check("в главном меню есть «Демо-счёт Pocket Option»", ("🎮 Демо-счёт Pocket Option", "paper") in btns(m.main_menu()))
check("справка упоминает /demo", "/demo" in m.help_text())
src = open(REPO + "/main.py", encoding="utf-8").read()
check("команда demo добавлена в меню Telegram", '"command": "demo"' in src)
check("/link рассказывает про демо-счёт и по-прежнему честно про Pocket Option", "/demo" in m.link_text(OWNER) and "сделок не открывает" in m.link_text(OWNER))

# ───────────────────────── панель ─────────────────────────
out = say(OWNER, "/demo")
txt, kb = out[-1][1], out[-1][2]
check("панель: выключен, баланс 1 000.00, ставка 10, выплата 85%, безубыток 54.1%",
      all(x in txt for x in ("Демо-счёт Pocket Option", "выключен", "1,000.00 $", "10 $", "85%", "54.1%", "не приходят")), txt)
check("панель: честная оговорка про идеальные условия", "не настоящие деньги" in txt and "результат будет хуже" in txt)
check("панель: кнопки включить, ставка, сброс, итоги, обновить",
      all(x in dict(btns(kb)).values() for x in ("paper:on", "paper:set:stake", "paper:reset", "paper:notify", "paper", "menu:main")), str(btns(kb)))
check("/paper — то же самое", "Демо-счёт Pocket Option" in say(OWNER, "/paper")[-1][1])
check("кнопка paper открывает панель", "Демо-счёт Pocket Option" in press(OWNER, "paper")[-1][1])

# ───────────────────────── включение и права ─────────────────────────
out = press(OWNER, "paper:on")
check("включение: счёт включён, чат добавлен в итоги, рынок разбужен", a.enabled and a.settings["chats"] == [OWNER] and m._wake.n == 1
      and "ВКЛЮЧЁН" in out[-1][1] and "приходят" in out[-1][1] and ("⏹ Выключить", "paper:off") in btns(out[-1][2]), out[-1][1][:200])
n = len(SENT)
out = say(STRANGER, "/demo")
check("чужой может смотреть, но без кнопок управления", "Демо-счёт" in out[-1][1] and not any(d in ("paper:on", "paper:off", "paper:reset", "paper:set:stake") for _, d in btns(out[-1][2]))
      and ("🔔 Итоги сюда: включить", "paper:notify") in btns(out[-1][2]), str(btns(out[-1][2])))
for label, fn in (("кнопка off", lambda: press(STRANGER, "paper:off")), ("кнопка on", lambda: press(STRANGER, "paper:on")),
                  ("кнопка ставки", lambda: press(STRANGER, "paper:set:stake:100")), ("экран сброса", lambda: press(STRANGER, "paper:reset")),
                  ("сброс", lambda: press(STRANGER, "paper:reset_to:5000")), ("/demo off", lambda: say(STRANGER, "/demo off")),
                  ("/demo stake 99", lambda: say(STRANGER, "/demo stake 99")), ("/demo reset 99999", lambda: say(STRANGER, "/demo reset 99999"))):
    out = fn()
    check(f"чужой: {label} → отказ", len(out) == 1 and "только владелец" in out[0][1], out[0][1][:70])
check("чужой ничего не изменил", a.enabled and a.settings["stake"] == 10.0 and a.settings["start"] == 1000.0)
out = press(STRANGER, "paper:notify")
check("чужой может включить итоги для себя", a.settings["chats"] == [OWNER, STRANGER] and "приходить" in out[-1][1])
press(STRANGER, "paper:notify")
check("и выключить", a.settings["chats"] == [OWNER])
press(OWNER, "paper:off")
check("владелец выключает", a.enabled is False)
m.OWNER_ID = 0
check("пока владелец не задан, менять может любой (счёт виртуальный)", "ВКЛЮЧЁН" in press(STRANGER, "paper:on")[-1][1] and a.enabled)
press(STRANGER, "paper:off")
m.OWNER_ID = OWNER
m.PAPER = None
check("нет paper.py: понятный ответ, не падает", "paper.py" in say(OWNER, "/demo")[-1][1] and "paper.py" in press(OWNER, "paper:on")[-1][1])
m.PAPER = a

# ───────────────────────── ставка и сброс ─────────────────────────
out = say(OWNER, "/demo stake 25")
check("/demo stake 25 → ставка 25, панель", a.settings["stake"] == 25.0 and "25 $" in out[-1][1])
check("запятая в числе", say(OWNER, "/demo stake 12,5") and a.settings["stake"] == 12.5)
for bad in ("abc", "0", "-5", "nan", "999999999"):
    out = say(OWNER, f"/demo stake {bad}")
    check(f"/demo stake {bad} → «Не подходит»", "Не подходит" in out[-1][1] and a.settings["stake"] == 12.5)
out = press(OWNER, "paper:set:stake")
check("экран ставки: пресеты", [d for _, d in btns(out[-1][2])][:6] == [f"paper:set:stake:{v}" for v in (1, 5, 10, 25, 50, 100)], str(btns(out[-1][2])))
a.set("stake", 25)
check("текущая ставка отмечена ✅", ("✅ 25 $", "paper:set:stake:25") in btns(press(OWNER, "paper:set:stake")[-1][2]))
press(OWNER, "paper:set:stake:50")
check("кнопка ставки 50", a.settings["stake"] == 50.0)
check("/demo stake без числа → экран ставки", "Ставка демо-счёта" in say(OWNER, "/demo stake")[-1][1])
a.set("stake", 10)
out = press(OWNER, "paper:reset")
check("экран сброса: пресеты баланса и «Отмена»", [d for _, d in btns(out[-1][2])] == [f"paper:reset_to:{v}" for v in (100, 500, 1000, 5000, 10000)] + ["paper"], str(btns(out[-1][2])))
out = press(OWNER, "paper:reset_to:500")
check("сброс на 500", a.settings["start"] == 500.0 and "500 $" in out[-1][1] and "500.00 $" in out[-1][1])
out = say(OWNER, "/demo reset 750")
check("/demo reset 750", a.settings["start"] == 750.0)
check("/demo reset 5 отклонён", "Не подходит" in say(OWNER, "/demo reset 5")[-1][1] and a.settings["start"] == 750.0)
check("/demo reset без числа → экран сброса", "Сбросить демо-счёт" in say(OWNER, "/demo reset")[-1][1])
a.reset(1000)

# ───────────────────────── отбор сигналов ─────────────────────────
orig_ev, orig_cf = m.evaluate, m.check_filters
m.evaluate = lambda ind, i: None
rs = [mk(), mk("BTCUSDT", "SELL", "bybit"), mk("X1", "WAIT"), mk("X2", stale=True), mk("X3", edge={"skip": True}), mk("X4", edge={"skip": False})]
check("кандидаты: форекс и крипто, без «ждать», закрытого рынка и пар с историей в минусе",
      [r["symbol"] for r in m.paper_candidates(rs)] == ["EURUSD", "BTCUSDT", "X4"], str([r["symbol"] for r in m.paper_candidates(rs)]))
rr = mk()
rr["cd"]["c"] = [1.0, 1.0, 1.1]
rr["cd"]["t"] = [BAR - 600, BAR - 300, BAR]
m.evaluate = lambda ind, i: {"score": 5}
m.check_filters = lambda ind, i, d, tf: (True, "")
check("сигнал тянется с прошлой свечи → не свежий, ставка не открывается", m.paper_candidates([rr]) == [])
m.check_filters = lambda ind, i, d, tf: (False, "боковик")
check("на прошлой свече фильтр не пускал → свежий", len(m.paper_candidates([rr])) == 1)
m.evaluate, m.check_filters = orig_ev, orig_cf
m.evaluate = lambda ind, i: None

# ───────────────────────── run_paper ─────────────────────────
a = new_paper()
check("выключен: run_paper ничего не делает", m.run_paper([mk()]) == 0 and a.stats()["pending"] == 0)
a.set("enabled", True)
a.toggle_chat(7)
check("включён: ставка открыта", m.run_paper([mk(), mk("GBPUSD", "SELL")]) == 2 and a.stats()["pending"] == 2)
check("тот же сигнал повторно не дублируется", m.run_paper([mk(), mk("GBPUSD", "SELL")]) == 0 and a.stats()["pending"] == 2)
a_small = new_paper(defaults={"start": 100, "stake": 60})
a_small.set("enabled", True)
m.run_paper([mk("S1"), mk("S2")])
check("денег хватает на одну ставку из двух, причина видна в панели", a_small.stats()["pending"] == 1 and "не хватает" not in a_small.note and "свободно 40.00" in a_small.note
      and "свободно 40.00" in say(OWNER, "/demo")[-1][1])
m.PAPER = None
check("без демо-счёта run_paper не падает", m.run_paper([mk()]) == 0)

# ───────────────────────── итоги ставок ─────────────────────────
a = new_paper()
a.set("enabled", True)
a.toggle_chat(7)
a.toggle_chat(8)
for sym, d, ex in (("W1", "BUY", 1.2), ("L1", "BUY", 1.0), ("T1", "BUY", 1.1)):
    m.run_paper([mk(sym, d)])
    candles(sym, ex)
a.toggle_chat(8)      # чат 8 итоги выключил после открытия ставок
check("3 ставки закрыты проверкой", a.settle() == 3)
n = len(SENT)
sent = m.notify_paper()
msgs = [(c, t) for c, t, _ in SENT[n:]]
check("итоги ушли одним сообщением в чат 7, чату 8 (выключил итоги) ничего", sent == 1 and len(msgs) == 1 and msgs[0][0] == 7)
t = msgs[0][1]
check("в итогах: выигрыш +8.50, проигрыш, ничья, баланс 998.50", all(x in t for x in ("Итоги демо-ставок", "выигрыш +8.50 $", "проигрыш -10.00 $", "ничья", "998.50 $", "−1.50 $".replace("−", "-"))), t)
check("повторно ничего не шлёт", m.notify_paper() == 0 and len(SENT) == n + 1)

# сбой отправки → повтор; 403 → не повторяем
a = new_paper()
a.set("enabled", True)
a.toggle_chat(7)
m.run_paper([mk("F1")])
candles("F1", 1.2)
a.settle()
SEND_RESULT[0] = {"ok": False, "error_code": 500, "description": "сбой"}
n = len(SENT)
check("Telegram не ответил: итог не потерян, считается неотправленным", m.notify_paper() == 0 and len(a.pending_notifications()) == 1)
SEND_RESULT[0] = {"ok": True}
check("в следующую минуту итог уходит", m.notify_paper() == 1 and a.pending_notifications() == [])
a = new_paper()
a.set("enabled", True)
a.toggle_chat(7)
m.run_paper([mk("F2")])
candles("F2", 1.2)
a.settle()
SEND_RESULT[0] = {"ok": False, "error_code": 403, "description": "blocked"}
m.notify_paper()
SEND_RESULT[0] = {"ok": True}
check("чат заблокировал бота (403): повторять не будем", a.pending_notifications() == [] and m.notify_paper() == 0)

# много итогов — по 15 строк
a = new_paper(defaults={"start": 100000, "stake": 1})
a.set("enabled", True)
a.toggle_chat(7)
for i in range(20):
    m.run_paper([mk(f"M{i}")])
    candles(f"M{i}", 1.2)
a.settle()
n = len(SENT)
check("20 итогов → 2 сообщения (15 + 5)", m.notify_paper() == 2 and len(SENT) == n + 2 and SENT[n][1].count("выигрыш") == 15)

# ───────────────────────── цикл авто-сигналов ─────────────────────────
a = new_paper()
a.set("enabled", True)
m.scan = lambda tf: [mk("AUTO1")]
st = m.auto_cycle({}, [])
check("auto_cycle: демо-счёт включён, подписчиков нет → ставка открыта", a.stats()["pending"] == 1 and st["live"] == 1)
a = new_paper()
m.auto_cycle({}, [])
check("auto_cycle: демо-счёт выключен → ставок нет", a.stats()["pending"] == 0)
a.set("enabled", True)
orig_run = m.run_paper
m.run_paper = lambda results: (_ for _ in ()).throw(RuntimeError("сбой"))
st = m.auto_cycle({}, [])
check("auto_cycle: сбой демо-счёта не ломает цикл", st["live"] == 1)
m.run_paper = orig_run


def loop_scans():
    scans = []
    m.scan = lambda tf, pairs=None: (scans.append(tf), [])[1]
    m._wake = Wake()
    with m._subs_lock:
        m.SUBS.clear()
    try:
        m.auto_loop()
    except SystemExit:
        pass
    return len(scans)


a = new_paper()
a.set("enabled", True)
check("auto_loop: подписчиков нет, демо-счёт включён → рынок проверяется", loop_scans() >= 1)
a.set("enabled", False)
check("auto_loop: никто ничего не просит → рынок не трогаем", loop_scans() == 0)
m.PAPER = None
check("auto_loop без демо-счёта работает как раньше", loop_scans() == 0)

# ───────────────────────── journal_loop ─────────────────────────
class TimeProxy:
    def __getattr__(self, name):
        return getattr(real_time, name)

    def sleep(self, s):
        raise SystemExit


a = new_paper()
a.set("enabled", True)
a.toggle_chat(7)
m.run_paper([mk("J1")])
candles("J1", 1.2)
m.time = TimeProxy()
n = len(SENT)
try:
    m.journal_loop()
except SystemExit:
    pass
m.time = real_time
check("journal_loop: ставка проверена и итог в чат ушёл", a.stats()["wins"] == 1 and any("Итоги демо-ставок" in t and c == 7 for c, t, _ in SENT[n:]))

# ───────────────────────── панель с ходом игры ─────────────────────────
a = new_paper()
a.set("enabled", True)
a.toggle_chat(OWNER)
for i in range(31):
    m.run_paper([mk(f"P{i}")])
    candles(f"P{i}", 1.2 if i % 3 else 1.0)
m.run_paper([mk("PENDING")])
a.settle()
txt = say(OWNER, "/demo")[-1][1]
check("панель: статистика, интервал, вывод про выборку ≥ 30", "Закрыто ставок: 31" in txt and "интервал" in txt and "мало для выводов" not in txt, txt)
check("панель: идущая ставка и свободные деньги", "Сейчас идёт ставок: 1" in txt and "свободно" in txt)
check("панель: последние ставки с результатом и временем", "<b>Последние ставки</b>" in txt and "итог около" in txt)
txt1 = say(OWNER, "/demo")[-1][1]
a2 = new_paper()
a2.set("enabled", True)
m.run_paper([mk("Q1")])
candles("Q1", 1.2)
a2.settle()
check("панель: мало ставок → предупреждение", "мало для выводов" in say(OWNER, "/demo")[-1][1])

# ───────────────────────── все сообщения ─────────────────────────
bad_html, too_long, long_cb = [], [], []
for chat, text, kb in SENT:
    stripped = re.sub(r"</?(b|i|code)>", "", text)
    if "<" in stripped.replace("&lt;", "") or text.count("<b>") != text.count("</b>") or text.count("<code>") != text.count("</code>"):
        bad_html.append(text[:80])
    if len(text) > 4000:
        too_long.append(len(text))
    for _, data in btns(kb):
        if len(data.encode()) > 64:
            long_cb.append(data)
check(f"во всех {len(SENT)} сообщениях разметка HTML цела", not bad_html, str(bad_html[:3]))
check("ни одно сообщение не длиннее лимита Telegram", not too_long)
check("callback_data не длиннее 64 байт", not long_cb)
check("тесты не создали файлы демо-счёта в папке бота", not any(os.path.exists(os.path.join(REPO, f)) for f in ("paper.json", "paper_trades.json")))

print("\nИТОГО:", "ALL OK" if ok else "ЕСТЬ ОШИБКИ")
sys.exit(0 if ok else 1)
