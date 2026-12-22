import json
import os
import sys
import tempfile
import time

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)
import paper as P

ok = True


def check(name, cond, extra=""):
    global ok
    print(("PASS" if cond else "FAIL"), name, extra)
    ok &= bool(cond)


tmp = tempfile.mkdtemp(prefix="papertest_")
BAR = (int(time.time()) // 300) * 300 - 3600       # свеча час назад: экспирация уже прошла
CLK = [BAR + 330]
clock = lambda: CLK[0]
CANDLES = {}


def fetch(symbol, source, tf):
    if (symbol, tf) not in CANDLES:
        raise RuntimeError("нет свечей")
    return CANDLES[(symbol, tf)]


cnt = [0]


def new(**kw):
    cnt[0] += 1
    a = P.PaperAccount(os.path.join(tmp, f"p{cnt[0]}.json"), os.path.join(tmp, f"t{cnt[0]}.json"), fetch, 3,
                       payout=kw.pop("payout", 85.0), clock=clock, **kw)
    return a


def res(symbol="EURUSD", d="BUY", bar=BAR, entry=1.1000, score=5, tf="5", source="yahoo", closed=None):
    return {"symbol": symbol, "source": source, "tf": tf, "dir": d, "cd": {"t": [bar - 300, bar], "c": [1.0, entry]},
            "ev": {"score": score if d == "BUY" else -score}, "closed_at": closed if closed is not None else bar + 300}


def candles(symbol, exit_close, bar=BAR, tf="5", exp=3):
    step = int(tf) * 60
    t = [bar + i * step for i in range(exp + 2)]
    c = [1.1] * len(t)
    c[exp] = exit_close
    CANDLES[(symbol, tf)] = {"t": t, "c": c}


# ───────────────────────── настройки ─────────────────────────
a = new()
check("по умолчанию: выключен, ставка 10, старт 1000", a.settings["enabled"] is False and a.settings["stake"] == 10.0 and a.settings["start"] == 1000.0 and a.settings["chats"] == [])
b = new(defaults={"stake": 25, "start": "500", "enabled": True, "since": 5, "bogus": 1})
check("значения из env подхватываются, enabled из env не берётся", b.settings["stake"] == 25.0 and b.settings["start"] == 500.0 and b.settings["enabled"] is False and b.settings["since"] == 5)
for name, bad in (("stake", "abc"), ("stake", "0"), ("stake", "nan"), ("stake", "inf"), ("stake", None), ("start", "5"), ("start", "-1"), ("since", "-3"), ("chats", "x"), ("chats", [1.5]), ("chats", [True])):
    try:
        a.set(name, bad)
        check(f"{name}={bad!r} отклоняется", False)
    except ValueError as e:
        check(f"{name}={bad!r} отклоняется", "нужно" in str(e) or "от" in str(e) or "список" in str(e) or "время" in str(e), str(e))
check("настройки не испортились", a.settings["stake"] == 10.0 and a.settings["start"] == 1000.0)
check("set: 12.5 принимается", a.set("stake", "12.5") == 12.5)
a.set("enabled", True)
a.toggle_chat(7)
c = P.PaperAccount(a.path, os.path.join(tmp, "other_trades.json"), fetch, 3, defaults={"stake": 99})
check("настройки пережили перезапуск (env их не перебивает)", c.settings["stake"] == 12.5 and c.settings["enabled"] is True and c.settings["chats"] == [7])
check("файл настроек .tmp не остаётся", not os.path.exists(a.path + ".tmp"))
open(a.path, "w").write("{не json")
check("испорченный файл настроек → значения по умолчанию", P.PaperAccount(a.path, os.path.join(tmp, "x.json"), fetch, 3).settings["stake"] == 10.0)
open(a.path, "w").write(json.dumps({"settings": {"stake": "-4", "start": 2000, "chats": [1, "a"], "zzz": 1}}))
d = P.PaperAccount(a.path, os.path.join(tmp, "y.json"), fetch, 3)
check("недопустимые сохранённые значения отбрасываются", d.settings["stake"] == 10.0 and d.settings["start"] == 2000.0 and d.settings["chats"] == [] and "zzz" not in d.settings)

a = new()
check("toggle_chat: включил → True, выключил → False", a.toggle_chat(5) is True and a.settings["chats"] == [5] and a.toggle_chat(5) is False and a.settings["chats"] == [])

# ───────────────────────── открытие ставок ─────────────────────────
a = new()
st, info = a.open_bet(res())
check("выключен → ставка не открыта", st == "skipped" and "выключен" in info and a.stats()["pending"] == 0)
a.set("enabled", True)
a.toggle_chat(7)
st, e = a.open_bet(res())
check("ставка открыта: ставка 10, выплата 85, чаты", st == "opened" and e["stake"] == 10.0 and e["payout"] == 85.0 and e["chats"] == [7] and e["kind"] == "paper", str(e))
s = a.stats()
check("деньги зарезервированы: в ставке 10, свободно 990, капитал 1000", s["pending"] == 1 and s["reserved"] == 10.0 and s["free"] == 990.0 and s["equity"] == 1000.0)
check("повтор того же сигнала → duplicate, ставка одна", a.open_bet(res())[0] == "duplicate" and a.stats()["pending"] == 1)
st, info = a.open_bet(res("GBPUSD", bar=BAR, closed=BAR - 1200))
check("устаревший сигнал → отказ", st == "skipped" and "устарел" in info)
a2 = new(defaults={"start": 100, "stake": 40})
a2.set("enabled", True)
r1, r2, r3 = a2.open_bet(res("A1")), a2.open_bet(res("A2")), a2.open_bet(res("A3"))
check("денег хватает на две ставки по 40 из 100, третья отклонена", (r1[0], r2[0], r3[0]) == ("opened", "opened", "skipped"), str((r1[0], r2[0], r3[0])))
check("причина показана в a.note", "свободно 20.00" in a2.note and "ставка 40" in a2.note, a2.note)
check("свободно 20", a2.stats()["free"] == 20.0)

# ───────────────────────── результаты ─────────────────────────
a = new()
a.set("enabled", True)
a.toggle_chat(7)
for sym, d, ex in (("W1", "BUY", 1.2), ("L1", "BUY", 1.0), ("T1", "BUY", 1.1), ("W2", "SELL", 1.0), ("L2", "SELL", 1.2)):
    a.open_bet(res(sym, d))
    candles(sym, ex)
check("5 ставок открыто, всё в резерве", a.stats()["pending"] == 5 and a.stats()["free"] == 950.0)
n = a.settle()
s = a.stats()
check("закрыто 5 ставок", n == 5 and s["pending"] == 0)
check("2 выигрыша, 2 проигрыша, 1 ничья", (s["wins"], s["losses"], s["ties"], s["void"]) == (2, 2, 1, 0), str(s))
check("прибыль: 2×8.50 − 2×10 = −3.00, баланс 997.00", abs(s["pnl"] - (-3.0)) < 1e-9 and abs(s["equity"] - 997.0) < 1e-9 and abs(s["free"] - 997.0) < 1e-9, str((s["pnl"], s["equity"])))
check("доля побед 50%, безубыток при выплате 85% = 54.05%", s["rate"] == 50.0 and abs(s["be"] - 54.054) < 0.01)
check("доверительный интервал разумный", 0 <= s["lo"] < 50 < s["hi"] <= 100, f"{s['lo']:.1f}–{s['hi']:.1f}")
check("повторная проверка ничего не меняет", a.settle() == 0 and a.stats()["equity"] == 997.0)
pn = a.pending_notifications()
check("итоги ждут отправки в чат 7: 5 штук", len(pn) == 5 and all(c == 7 for c, _ in pn))
a.mark_notified([(c, e["id"]) for c, e in pn])
check("после mark_notified итогов нет", a.pending_notifications() == [])
check("recent: новые первыми, не больше n", len(a.recent(3)) == 3)

a = new(payout=70.0)
a.set("enabled", True)
a.open_bet(res("W1"))
candles("W1", 1.2)
a.settle()
check("выплата 70%: выигрыш +7.00, безубыток 58.8%", abs(a.stats()["pnl"] - 7.0) < 1e-9 and abs(a.stats()["be"] - 58.82) < 0.01)

a = new()
a.set("enabled", True)
a.open_bet(res("V1"))
check("нет свечей выхода: ставка остаётся в ожидании", a.settle() == 0 and a.stats()["pending"] == 1)
CANDLES[("V1", "5")] = {"t": [BAR + 300 * 5], "c": [1.1]}       # свеча есть, но позже нужной: выхода нет
a.settle()
s = a.stats()
check("свеча выхода отсутствует → «не проверена», ставка возвращена", s["void"] == 1 and s["pending"] == 0 and s["equity"] == 1000.0 and s["n"] == 0)
check("при нуле сделок доля побед не считается", s["rate"] is None)

# ───────────────────────── сброс ─────────────────────────
a = new()
a.set("enabled", True)
a.open_bet(res("R1"))
a.open_bet(res("R2"))
candles("R1", 1.2)
a.settle()
check("до сброса: 1 выигрыш и 1 ставка идёт", a.stats()["wins"] == 1 and a.stats()["pending"] == 1)
CLK[0] += 10
a.reset(500)
s = a.stats()
check("после сброса: старт 500, всё по нулям, старая ставка не учитывается", s["start"] == 500.0 and s["equity"] == 500.0 and s["wins"] == 0 and s["pending"] == 0 and s["free"] == 500.0)
check("сброс не стирает записи из файла", len(a.journal.entries) == 2)
st, e = a.open_bet(res("R3", bar=BAR))
check("после сброса новые ставки работают", st == "opened" and a.stats()["pending"] == 1 and a.stats()["free"] == 490.0)
for bad in ("5", "abc", "-1"):
    try:
        a.reset(bad)
        check(f"сброс на {bad!r} отклоняется", False)
    except ValueError:
        check(f"сброс на {bad!r} отклоняется", True)
check("после неудачного сброса всё цело", a.settings["start"] == 500.0 and a.stats()["pending"] == 1)
CLK[0] = BAR + 330

# обычный журнал сигналов не пострадал от extra
import journal as J
j = J.Journal(os.path.join(tmp, "plain.json"), fetch)
j.add(res("PLAIN"), "auto", 3, chat=9)
check("Journal.add без extra работает как раньше", j.entries[0]["kind"] == "auto" and "stake" not in j.entries[0] and j.entries[0]["chats"] == [9])

print("\nИТОГО:", "ALL OK" if ok else "ЕСТЬ ОШИБКИ")
sys.exit(0 if ok else 1)
