"""Проверка других правил: симуляция и отбор вариантов (без сети)."""
import os, sys, random
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import backtest_rules as r

bad = 0
def check(name, ok, info=""):
    global bad
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else f"  {info}"))
    bad += not ok

def cd(rows):
    return {k: [x[i] for x in rows] for i, k in enumerate("ohlc")}
flat = (100, 100.5, 99.5, 100)
up = (100, 104, 99.6, 103)
t = r.simulate(cd([flat, up, flat]), [(0, "BUY", 1.0)], 1.5, 3.0, "market", "60")
check("тейк по рынку с расходами", len(t) == 1 and abs(t[0][1] - (3 - .11 - .01 / 8)) < 1e-9, t)
check("лимит не исполнен без прохода цены",
      r.simulate(cd([flat, (101, 104, 100.2, 103), flat]), [(0, "BUY", 1.0)], 1.5, 3.0, "limit", "60") == [])
t = r.simulate(cd([flat, up, up, flat]), [(0, "BUY", 1.0)], 1.5, 3.0, "limit", "60")
check("лимит: тейк не в свече входа, комиссия мейкера", len(t) == 1 and abs(t[0][1] - (3 - .04 - .02 / 8)) < 1e-9, t)
check("отбор: стабильный плюс проходит", r.verdict([[1.0, 0.5] * 20] * 3)[3])
check("отбор: минус в одной части — нет", not r.verdict([[1.0, 0.5] * 20] * 2 + [[-0.1] * 40])[3])
check("отбор: мало сделок — нет", not r.verdict([[1.0, 0.5] * 5] * 3)[3])
rnd, p, data = random.Random(3), 100.0, {k: [] for k in "tohlc"}
for i in range(8000):
    o, p = p, p * (1 + rnd.gauss(0, .006))
    for k, v in zip("tohlc", (1_700_000_000 + i * 3600, o, max(o, p) * 1.002, min(o, p) * .998, p)):
        data[k].append(v)
out = r.run({"BTCUSDT": data}, "60")
check("16 вариантов, у каждого правила есть сделки", len(out) == 16 and all(sum(map(len, v)) for v in out.values()),
      {k: sum(map(len, v)) for k, v in out.items()})
text = r.report(out, 12, "60", 1)
check("на случайных данных ничего не проходит", "ни один не прошёл" in text, text)
print("ALL OK" if not bad else "ЕСТЬ ОШИБКИ")
sys.exit(bool(bad))
