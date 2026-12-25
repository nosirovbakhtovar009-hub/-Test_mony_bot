"""Длинный бэктест: симуляция сделок и отчёт (без сети)."""
import os, sys, random
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import backtest_long as b

bad = 0
def check(name, ok, info=""):
    global bad
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else f"  {info}"))
    bad += not ok

def cd(rows):
    return {k: [r[i] for r in rows] for i, k in enumerate("ohlc")}

flat = (100, 100.5, 99.5, 100)
r = b.simulate(cd([flat, (100, 104, 99.5, 103), flat]), [(0, "BUY", 1.0)], 3, 3.0)
check("тейк", r == [(1, 3.0)], r)
r = b.simulate(cd([flat, (100, 104, 98, 103), flat]), [(0, "BUY", 1.0)], 3, 3.0)
check("стоп и тейк в одной свече — стоп", r == [(1, -1.5)], r)
r = b.simulate(cd([flat, (100, 102, 99.5, 101), flat]), [(0, "SELL", 1.0)], 3, 3.0)
check("стоп для продажи", r == [(1, -1.5)], r)
r = b.simulate(cd([flat, flat, flat, (100, 101, 99.5, 101), flat]), [(0, "BUY", 1.0), (1, "BUY", 1.0)], 3, 3.0)
check("по времени, без наложения", r == [(1, 1.0)], r)
check("не хватило данных", b.simulate(cd([flat, flat]), [(0, "BUY", 1.0)], 3, 3.0) == [])
n, win, gross, net = b.summary([0.05, 1.0])
check("комиссии", n == 2 and win == 50 and abs(gross - net - 0.11) < 1e-9, (n, win, gross, net))

rnd, p, data = random.Random(2), 100.0, {k: [] for k in "tohlc"}
for i in range(6000):
    o, p = p, p * (1 + rnd.gauss(0, .002))
    for k, v in zip("tohlc", (1_700_000_100 + i * 300, o, max(o, p) * 1.001, min(o, p) * .999, p)):
        data[k].append(v)
before = b.m.MODE
out = b.run({"BTCUSDT": data}, "5")
check("режим бота не изменился", b.m.MODE == before)
check("сделки есть в обоих периодах", all(out[("normal", "time")]), [len(x) for x in out[("normal", "time")]])
text = b.report(out, 1, "5", 1)
check("отчёт строится", "БЭКТЕСТ" in text and "новые" in text, text)
print("ALL OK" if not bad else "ЕСТЬ ОШИБКИ")
sys.exit(bool(bad))
