#!/usr/bin/env python3
"""Проверка ДРУГИХ правил входа на истории Bybit. Бота и его настройки не меняет.

    python backtest_rules.py         12 месяцев, свечи 1ч
    python backtest_rules.py 12 240  12 месяцев, свечи 4ч

Вариантов много, поэтому часть может оказаться в плюсе случайно. Вариант засчитывается, только если он в плюсе
во ВСЕХ трёх частях периода (в каждой 30+ сделок) и результат заметно отличается от случайного (t >= 2.5).
"""
import math
import sys

import backtest_long as b
import main as m

TAKER, MAKER = 0.055, 0.02      # комиссия Bybit за сторону, %
FUNDING_8H = 0.01               # плата за удержание позиции, % за 8 часов (считаем всегда как расход)
MAX_HOLD = 200                  # дольше стольких свечей позицию не держим
EXITS = ((1.5, 3.0), (2.0, 6.0))   # стоп и тейк в ATR
ENTRIES = (("market", "по рынку"), ("limit", "лимитный"))
MIN_PART, MIN_T = 30, 2.5


def ema(xs, n):
    out, k = [xs[0]], 2 / (n + 1)
    for x in xs[1:]:
        out.append(out[-1] + (x - out[-1]) * k)
    return out


def rule_breakout(cd, ind, x, i):
    """Пробой максимума/минимума 20 свечей по направлению EMA200."""
    c = cd["c"][i]
    if c > max(cd["h"][i - 20:i]) and c > x["e200"][i]:
        return "BUY"
    if c < min(cd["l"][i - 20:i]) and c < x["e200"][i]:
        return "SELL"


def rule_pullback(cd, ind, x, i):
    """Откат по тренду: EMA50 выше EMA200 и RSI вернулся выше 40 (вниз — зеркально)."""
    r, p = ind["rsi"][i], ind["rsi"][i - 1]
    if r is None or p is None:
        return None
    if x["e50"][i] > x["e200"][i] and p <= 40 < r:
        return "BUY"
    if x["e50"][i] < x["e200"][i] and p >= 60 > r:
        return "SELL"


def rule_range(cd, ind, x, i):
    """Отскок в боковике: цена вернулась внутрь канала Боллинджера при ADX ниже 20."""
    lo, up, adx = ind["bb_lo"], ind["bb_up"], ind["adx"][i]
    if adx is None or adx >= 20 or lo[i - 1] is None:
        return None
    c, p = cd["c"][i], cd["c"][i - 1]
    if p < lo[i - 1] and c > lo[i]:
        return "BUY"
    if p > up[i - 1] and c < up[i]:
        return "SELL"


def rule_cross(cd, ind, x, i):
    """Смена тренда: EMA20 пересекла EMA50."""
    a, s = x["e20"], x["e50"]
    if a[i - 1] <= s[i - 1] and a[i] > s[i]:
        return "BUY"
    if a[i - 1] >= s[i - 1] and a[i] < s[i]:
        return "SELL"


RULES = (("Пробой по тренду", rule_breakout), ("Откат по тренду", rule_pullback),
         ("Отскок в боковике", rule_range), ("Пересечение EMA20/50", rule_cross))


def simulate(cd, sigs, sl_atr, tp_atr, entry, tf):
    """[(номер свечи входа, результат в % после комиссий и финансирования)]. Стоп и тейк в одной свече — стоп.
    Лимитный вход: заявка по цене закрытия сигнальной свечи, живёт одну свечу и исполняется, только если цена
    прошла дальше неё."""
    out, busy, n = [], -1, len(cd["c"])
    for i, d, atr in sigs:
        if i <= busy or i + 1 >= n:
            continue
        side, k = (1 if d == "BUY" else -1), i + 1
        if entry == "limit":
            price_in = cd["c"][i]
            if not ((cd["l"][k] < price_in) if side > 0 else (cd["h"][k] > price_in)):
                continue
        else:
            price_in = cd["o"][k]
        sl, tp = price_in - side * sl_atr * atr, price_in + side * tp_atr * atr
        price, fee_out = None, TAKER
        for j in range(k, min(k + MAX_HOLD, n)):
            o, h, l = cd["o"][j], cd["h"][j], cd["l"][j]
            if (l <= sl) if side > 0 else (h >= sl):
                price = min(o, sl) if side > 0 else max(o, sl)
            elif ((h > tp) if side > 0 else (l < tp)) and not (entry == "limit" and j == k):
                price, fee_out = tp, MAKER if entry == "limit" else TAKER   # в свече лимитного входа тейк не считаем
            if price is not None:
                break
        if price is None:
            if k + MAX_HOLD > n:
                continue
            j = k + MAX_HOLD - 1
            price = cd["c"][j]
        busy = j
        cost = (MAKER if entry == "limit" else TAKER) + fee_out + FUNDING_8H * (j - k + 1) * int(tf) / 480
        out.append((k, side * (price - price_in) / price_in * 100 - cost))
    return out


def run(data, tf):
    """{(правило, стоп, тейк, вход): [результаты части 1, части 2, части 3]}."""
    out = {(name, sl, tp, e): [[], [], []] for name, _ in RULES for sl, tp in EXITS for e, _ in ENTRIES}
    for symbol, cd in data.items():
        print(f"Считаю {symbol}...", flush=True)
        ind, n = m.compute(cd), len(cd["c"])
        x = {f"e{p}": ema(cd["c"], p) for p in (20, 50, 200)}
        start = 200                                    # пока EMA200 не устоялась, сигналы не берём
        for name, rule in RULES:
            sigs = [(i, d, ind["atr"][i]) for i in range(start, n)
                    if ind["atr"][i] and (d := rule(cd, ind, x, i))]
            for sl, tp in EXITS:
                for e, _ in ENTRIES:
                    for k, r in simulate(cd, sigs, sl, tp, e, tf):
                        part = min(2, (k - start) * 3 // (n - start))
                        out[(name, sl, tp, e)][part].append(r)
    return out


def verdict(parts):
    """(сделок, средний % за сделку, t, прошёл ли проверку)."""
    all_ = [r for p in parts for r in p]
    n = len(all_)
    if n < 2:
        return n, 0.0, 0.0, False
    mean = sum(all_) / n
    sd = math.sqrt(sum((r - mean) ** 2 for r in all_) / (n - 1))
    t = mean / sd * math.sqrt(n) if sd else 0.0
    ok = all(len(p) >= MIN_PART and sum(p) > 0 for p in parts) and t >= MIN_T
    return n, mean, t, ok


def report(out, months, tf, pairs):
    lines = [f"ДРУГИЕ ПРАВИЛА: {months} мес, свечи {m.TF_LABEL[tf]}, пар {pairs}",
             "Средний % за сделку после комиссий; три части периода по порядку.", ""]
    good = []
    for (name, sl, tp, e), parts in out.items():
        n, mean, t, ok = verdict(parts)
        title = f"{name}, стоп {sl} тейк {tp}, вход {dict(ENTRIES)[e]}"
        thirds = " | ".join(f"{sum(p) / len(p):+.2f}" if p else "—" for p in parts)
        lines += [title, f"  {thirds}  всего {mean:+.3f}% ({n} сд.)" + (" <- ПРОШЁЛ" if ok else "")]
        if ok:
            good.append(title)
    lines.append("")
    if good:
        lines += ["ИТОГ: прошли проверку (только кандидаты для демо, не гарантия):"] + ["  " + g for g in good]
    else:
        lines.append(f"ИТОГ: из {len(out)} вариантов ни один не прошёл проверку. Реальными деньгами не торговать.")
    lines.append("Не учтено проскальзывание.")
    return "\n".join(lines)


def main(argv):
    months = int(argv[0]) if argv else 12
    tf = argv[1] if len(argv) > 1 else "60"
    if not 3 <= months <= 24 or tf not in ("15", "30", "60", "240"):
        sys.exit("Пример: python backtest_rules.py 12 60   (месяцев 3-24, свечи 15, 30, 60 или 240)")
    data = {}
    for symbol in m.CRYPTO_PAIRS:
        print(f"Загружаю {symbol}...", flush=True)
        try:
            data[symbol] = b.download(symbol, tf, months)
        except Exception as e:
            print(f"  пропущено: {e.__class__.__name__}: {e}")
    data = {s: cd for s, cd in data.items() if len(cd["c"]) > 500}
    if not data:
        sys.exit("Данные не загрузились. Проверьте интернет и повторите.")
    text = report(run(data, tf), months, tf, len(data))
    with open("rules_result.txt", "w", encoding="utf-8") as f:
        f.write(text + "\n")
    print("\n" + text)


if __name__ == "__main__":
    main(sys.argv[1:])
