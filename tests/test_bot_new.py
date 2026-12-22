import os
import importlib.util
import random
import sys
import time

BOT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "main.py")
spec = importlib.util.spec_from_file_location("botmain", BOT)
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)
m.set_mode("normal", persist=False)   # старые тесты написаны под порог 4/6 и ADX 20


def synth(n=1000, tf_min=5, seed=1, end_age_sec=600):
    """Синтетические свечи: чередуются трендовые и боковые участки."""
    rnd = random.Random(seed)
    step = tf_min * 60
    now = int(time.time())
    last_open = (now - end_age_sec) // step * step - step
    t0 = last_open - (n - 1) * step
    price, rows = 100.0, []
    regime, left = "trend", 0
    drift = 0.0
    for i in range(n):
        if left <= 0:
            regime = rnd.choice(["up", "down", "range"])
            left = rnd.randint(40, 150)
            drift = {"up": 0.04, "down": -0.04, "range": 0.0}[regime]
        left -= 1
        o = price
        if regime == "range":
            c = o + (100.0 - o) * 0.08 + rnd.gauss(0, 0.12)
        else:
            c = o + drift + rnd.gauss(0, 0.12)
        hi = max(o, c) + abs(rnd.gauss(0, 0.05))
        lo = min(o, c) - abs(rnd.gauss(0, 0.05))
        rows.append((t0 + i * step, o, hi, lo, c))
        price = c
    return {
        "t": [r[0] for r in rows], "o": [r[1] for r in rows], "h": [r[2] for r in rows],
        "l": [r[3] for r in rows], "c": [r[4] for r in rows], "last": rows[-1][4],
    }


def trunc(cd, k):
    return {key: (v[:k] if isinstance(v, list) else v) for key, v in cd.items()}


ok = True


def check(name, cond, extra=""):
    global ok
    print(("PASS" if cond else "FAIL"), name, extra)
    ok &= bool(cond)


# 1. Вильсон: известные значения (55/100 -> 45.2–64.4)
lo, hi = m.wilson(55, 100)
check("wilson 55/100", abs(lo - 45.2) < 0.3 and abs(hi - 64.4) < 0.3, f"{lo:.1f}-{hi:.1f}")
check("wilson 0 trades", m.wilson(0, 0) == (0.0, 100.0))

# 2. ADX: сильный тренд высокий, шум низкий, диапазон 0..100
n = 200
h = [100 + i * 1.0 + 0.5 for i in range(n)]
l = [100 + i * 1.0 - 0.5 for i in range(n)]
c = [100 + i * 1.0 for i in range(n)]
a = m.adx(h, l, c)
check("adx trend high", a[-1] is not None and a[-1] > 80, f"{a[-1]:.1f}")
rnd = random.Random(3)
cc = [100 + rnd.gauss(0, 1) for _ in range(n)]
hh = [x + abs(rnd.gauss(0, 0.5)) for x in cc]
ll = [x - abs(rnd.gauss(0, 0.5)) for x in cc]
a2 = m.adx(hh, ll, cc)
vals = [v for v in a2 if v is not None]
check("adx noise low & in range", all(0 <= v <= 100 for v in vals) and sum(vals) / len(vals) < 30,
      f"mean={sum(vals)/len(vals):.1f}")
check("adx first index 2n-1", a2[26] is None and a2[27] is not None)

# 3. resample: корректная склейка, первая корзина отброшена
step = 300
base = 3600 * 1000 + 600  # смещение: данные начинаются посреди часа
cd = {"t": [base + i * step for i in range(36)],
      "o": list(range(36)), "h": [i + 10 for i in range(36)], "l": [i - 10 for i in range(36)],
      "c": [i + 0.5 for i in range(36)]}
keys, rows = m.resample(cd, 60)
first_full = [i for i in range(36) if (cd["t"][i]) % 3600 == 0][0]
check("resample drops partial first bucket", len(rows) >= 1 and rows[0][0] == first_full,
      f"open={rows[0][0]} expected={first_full}")
check("resample high/low/close", rows[0][1] == first_full + 11 + 10 and rows[0][3] == first_full + 11 + 0.5,
      f"{rows[0]}")

# 4. НЕТ заглядывания в будущее: значения в точке i одинаковы на полных данных и на данных, обрезанных до i
for tf in ("1", "5", "15", "60"):
    cd = synth(1000, int(tf), seed=7)
    full = m.compute(cd)
    full["htf"] = m.htf_trend(cd, tf)
    bad = 0
    tested = 0
    for i in random.Random(5).sample(range(300, 999), 40):
        part_cd = trunc(cd, i + 1)
        part = m.compute(part_cd)
        part["htf"] = m.htf_trend(part_cd, tf)
        tested += 1
        for key in ("adx", "rsi", "hist", "htf"):
            if full[key][i] != part[key][i] and not (
                    isinstance(full[key][i], float) and abs(full[key][i] - part[key][i]) < 1e-9):
                bad += 1
                print("  mismatch", tf, key, i, full[key][i], part[key][i])
        e1, e2 = m.evaluate(full, i), m.evaluate(part, i)
        if (e1 or {}).get("score") != (e2 or {}).get("score"):
            bad += 1
    check(f"no look-ahead tf={tf}", bad == 0, f"({tested} точек)")

# 5. analyze → форматирование → бэктест на разных рынках
orig = m.get_candles
results = []
for seed in range(1, 9):
    cd = synth(1000, 5, seed=seed)
    m.get_candles = lambda s, src, tf, _cd=cd: _cd
    r = m.analyze("EURUSD", "yahoo", "5")
    txt = m.format_signal(r)
    bt = m.format_backtest(r)
    raw, flt = m.backtest(r, filtered=False), m.backtest(r, filtered=True)
    results.append((seed, r["dir"], r["blocked"], raw, flt))
    check(f"seed {seed}: format ok, filtered trades <= raw", len(txt) > 50 and len(bt) > 50
          and sum(flt[:2]) <= sum(raw[:2]), f"raw={raw} flt={flt} dir={r['dir']}")
m.get_candles = orig

# 6. Находим моменты, где на последней свече есть живой сигнал / отфильтрованный сигнал
live = blocked = None
full = synth(1000, 5, seed=3)
for k in range(300, 1000, 3):
    part = trunc(full, k)
    m.get_candles = lambda s, src, tf, _cd=part: _cd
    r = m.analyze("BTCUSDT", "bybit", "5")
    if r["dir"] != "WAIT" and live is None:
        live = r
    if r["blocked"] and blocked is None:
        blocked = r
    if live and blocked:
        break
check("found live signal case", live is not None)
check("found blocked case", blocked is not None)
if live:
    txt = m.format_signal(live)
    check("live signal has edge line", "История этой пары" in txt or "по этой паре сделок" in txt)
    print("\n--- ПРИМЕР ЖИВОГО СИГНАЛА (Bybit) ---\n", txt)
    print("\n--- ПРИМЕР БЭКТЕСТА ---\n", m.format_backtest(live))
if blocked:
    txt = m.format_signal(blocked)
    check("blocked signal explains reason", "сработал фильтр" in txt and "🚫" in txt)
    print("\n--- ПРИМЕР ОТФИЛЬТРОВАННОГО ---\n", txt)
    sc, strong = m.format_scan([blocked, live or blocked], "5")
    print("\n--- ПРИМЕР СКАНА ---\n", sc)
    check("scan lists blocked reason", "отфильтрован" in sc)

# auto-режим: пара с историей ниже безубытка пропускается (проверяем флаг)
if live:
    e = live["edge"]
    check("edge.skip consistent", e["skip"] == (e["n"] >= 10 and e["rate"] < e["be"]))

# 7. Все фильтры выключены → поведение старого бота (кроме непересекающихся сделок)
m.ADX_MIN, m.MTF_FILTER = 0, 0
r0 = m.analyze("BTCUSDT", "bybit", "5")
check("filters off == raw direction", r0["dir"] == r0["raw_dir"] and not r0["blocked"])
check("filters off backtest == unfiltered", m.backtest(r0, filtered=True) == m.backtest(r0, filtered=False))

print("\nALL OK" if ok else "\nSOME FAILED")
sys.exit(0 if ok else 1)
