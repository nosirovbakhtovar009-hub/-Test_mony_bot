"""Учебный мартингейл: докупки, закрытие в плюс, сгорание счёта, команды (без сети)."""
import os, sys, tempfile
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import main as m
import martin

bad = 0
def check(name, ok, info=""):
    global bad
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else f"  {info}"))
    bad += not ok

s = martin.new_state("BTCUSDT")
ev = martin.step(s, 100, 100.5, 99.9, 100.4)
check("рост — закрытие в плюс", ev and ev[-1][0] == "win" and s["balance"] > 1000, (ev, s["balance"]))
s = martin.new_state("BTCUSDT")
martin.step(s, 100, 100, 98.4, 98.5)
check("падение — докупки растут", s["level"] == 4 and s["size"] > 90, (s["level"], s["size"]))
check("максимум свечи с докупкой не засчитан", s["wins"] == 0)
p = 100.0
for _ in range(40):
    martin.step(s, p, p, p * .99, p * .99)
    p *= .99
check("долгое падение сжигает счёт", s["blown"] and s["balance"] == 0 and s["worst"] < 0, s)

OUT = []
m.send = lambda c, t, k=None: OUT.append((t, k)) or {"ok": True}
m.typing = lambda c: None
m.MARTIN = martin.Sim(os.path.join(tempfile.mkdtemp(), "martin.json"))
DATA = {"t": [1, 2], "o": [100, 100], "h": [100, 100], "l": [100, 100], "c": [100, 100]}
m.get_candles = lambda sym, src, tf: DATA
m.handle_text(1, "/martin start btc")
check("запуск", "Учебный мартингейл: BTCUSDT" in OUT[-1][0] and m.MARTIN.active() == [(1, "BTCUSDT")])
DATA = {"t": [2, 3], "o": [100, 100], "h": [100, 100], "l": [100, 97], "c": [100, 97]}
m.martin_check()
check("предупреждение о 5-й покупке", any("5-я покупка" in t for t, _ in OUT), OUT[-3:])
n = len(OUT)
m.martin_check()
check("старые свечи не повторяются", len(OUT) == n)
m.handle_callback(1, "mg:status")
check("состояние", "Открыто сейчас" in OUT[-1][0], OUT[-1][0])
m.handle_callback(1, "mg:test:ETHUSDT")
check("история", "последних часовых" in OUT[-1][0])
m.handle_callback(1, "mg:stop")
check("стоп", not m.MARTIN.active())
check("кнопка в меню", "mg:" in str(m.main_menu()))
sys.exit(1 if bad else 0)
