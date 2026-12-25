#!/usr/bin/env python3
"""Длинный бэктест крипты: правила бота на месяцах истории Bybit, с комиссиями.

    python backtest_long.py          3 месяца, свечи 5м
    python backtest_long.py 6 15     6 месяцев, свечи 15м

Бот и настройки не меняются. Первые 70% периода — «старые данные», последние 30% — «новые» (проверка):
режим стоит внимания, только если он в плюсе на обоих.
"""
import sys
import time

import requests

import main as m
import trader as T

FEE = 0.055          # комиссия тейкера Bybit за одну сторону, % (вход и выход — два раза)
SPLIT = 0.7
MAX_HOLD = 288       # «только стоп/тейк»: дольше стольких свечей не держим
EXITS = (("time", "стоп/тейк + по времени"), ("levels", "только стоп/тейк"))


def download(symbol, tf, months):
    """Закрытые свечи за `months` месяцев, страницами по 1000 (от новых к старым)."""
    size = int(tf) * 60
    start = int(time.time()) - months * 30 * 86400
    end, rows = None, {}
    while True:
        params = {"category": "linear", "symbol": symbol, "interval": tf, "limit": 1000}
        if end:
            params["end"] = end * 1000
        for attempt in range(4):
            try:
                data = requests.get("https://api.bybit.com/v5/market/kline", params=params, headers=m.UA,
                                    timeout=20).json()
                if data.get("retCode") != 0:
                    raise ValueError(data.get("retMsg"))
                break
            except (requests.RequestException, ValueError):
                if attempt == 3:
                    raise
                time.sleep(3)
        page = data["result"]["list"]
        for x in page:
            rows[int(x[0]) // 1000] = [float(v) for v in x[1:5]]
        oldest = min((int(x[0]) // 1000 for x in page), default=None)
        if oldest is None or oldest <= start or len(page) < 1000:
            break
        end = oldest - 1
        time.sleep(0.1)
    ts = sorted(t for t in rows if t >= start and t + size <= time.time())
    return {"t": ts, "o": [rows[t][0] for t in ts], "h": [rows[t][1] for t in ts],
            "l": [rows[t][2] for t in ts], "c": [rows[t][3] for t in ts]}


def prepare(cd, tf):
    ind = m.compute(cd)
    ind["htf"] = m.htf_trend(cd, tf)
    ind["htf2"] = m.htf_trend(cd, tf, m.HTF2_MAP[tf])
    return ind


def signals(ind, n, tf):
    """Свежие сигналы текущего режима: [(номер свечи, 'BUY'/'SELL', ATR)]."""
    out, prev = [], "WAIT"
    for i in range(1, n):
        ev = m.evaluate(ind, i)
        d = m.direction(ev["score"]) if ev else "WAIT"
        if d != "WAIT" and not m.check_filters(ind, i, d, tf)[0]:
            d = "WAIT"
        if d != "WAIT" and d != prev:
            out.append((i, d, ev["atr"]))
        prev = d
    return out


def simulate(cd, sigs, hold, tp_atr):
    """Вход по открытию следующей свечи. Если стоп и тейк в одной свече — считаем стоп.
    Возвращает [(номер свечи входа, результат в % цены без комиссий)]."""
    trades, busy, n = [], -1, len(cd["c"])
    for i, d, atr in sigs:
        if i <= busy or i + 1 >= n:
            continue
        side = 1 if d == "BUY" else -1
        entry = cd["o"][i + 1]
        sl, tp = entry - side * T.SL_ATR * atr, entry + side * tp_atr * atr
        price = None
        for j in range(i + 1, min(i + 1 + hold, n)):
            o, h, l = cd["o"][j], cd["h"][j], cd["l"][j]
            if (l <= sl) if side > 0 else (h >= sl):
                price = min(o, sl) if side > 0 else max(o, sl)   # разрыв цены: выход хуже стопа
            elif (h >= tp) if side > 0 else (l <= tp):
                price = tp
            if price is not None:
                break
        if price is None:
            if i + hold >= n:
                continue                                          # данных не хватило — сделку не считаем
            j = i + hold
            price = cd["c"][j]
        busy = j
        trades.append((i + 1, side * (price - entry) / entry * 100))
    return trades


def summary(results):
    """(сделок, % прибыльных после комиссий, средний % за сделку до комиссий, после комиссий)."""
    n = len(results)
    if not n:
        return 0, 0.0, 0.0, 0.0
    net = [r - 2 * FEE for r in results]
    return n, sum(x > 0 for x in net) / n * 100, sum(results) / n, sum(net) / n


def run(data, tf):
    """data — {пара: свечи}. Возвращает {(режим, выход): (старые результаты, новые)}."""
    out = {(mode, ex): ([], []) for mode in m.MODES for ex, _ in EXITS}
    saved = m.MODE
    try:
        for symbol, cd in data.items():
            print(f"Считаю {symbol}...", flush=True)
            ind, n = prepare(cd, tf), len(cd["c"])
            cut = int(n * SPLIT)
            for mode in m.MODES:
                m.set_mode(mode, persist=False)
                sigs = signals(ind, n, tf)
                for ex, _ in EXITS:
                    hold = m.EXPIRY_CANDLES if ex == "time" else MAX_HOLD
                    for k, r in simulate(cd, sigs, hold, T.TP_ATR[2]):
                        out[(mode, ex)][k >= cut].append(r)
    finally:
        m.set_mode(saved, persist=False)
    return out


def report(out, months, tf, pairs):
    lines = [f"БЭКТЕСТ: {months} мес, свечи {m.TF_LABEL[tf]}, пар {pairs}",
             f"Комиссия {FEE}% за вход и столько же за выход.", ""]
    good = []
    for ex, title in EXITS:
        lines.append(f"=== Выход: {title} ===")
        for mode in m.MODES:
            lines.append(m.MODES[mode]["short"] if "short" in m.MODES[mode] else mode)
            old, new = (summary(x) for x in out[(mode, ex)])
            for name, (n, win, gross, net) in (("старые", old), ("новые ", new)):
                lines.append(f"  {name}: сделок {n}, плюсовых {win:.0f}%")
                lines.append(f"    за сделку: {gross:+.3f}% -> {net:+.3f}%")
            if old[0] >= 30 and new[0] >= 30 and old[3] > 0 and new[3] > 0:
                good.append(f"{m.MODES[mode]['title']}, {title}")
        lines.append("")
    lines.append("«->» показывает результат после комиссий, в % от суммы позиции.")
    if good:
        lines += ["В плюсе на обоих периодах:"] + ["  " + g for g in good]
        lines.append("Это ещё не гарантия: проверьте на демо-счёте.")
    else:
        lines.append("ИТОГ: ни один вариант не в плюсе на обоих периодах. Реальными деньгами не торговать.")
    lines.append("Не учтены: проскальзывание и финансирование (с ними хуже).")
    return "\n".join(lines)


def main(argv):
    months = int(argv[0]) if argv else 3
    tf = argv[1] if len(argv) > 1 else "5"
    if not 1 <= months <= 12 or tf not in ("5", "15", "30", "60"):
        sys.exit("Пример: python backtest_long.py 3 5   (месяцев 1-12, свечи 5, 15, 30 или 60)")
    data = {}
    for symbol in m.CRYPTO_PAIRS:
        print(f"Загружаю {symbol}...", flush=True)
        try:
            data[symbol] = download(symbol, tf, months)
        except Exception as e:
            print(f"  пропущено: {e.__class__.__name__}: {e}")
    data = {s: cd for s, cd in data.items() if len(cd["c"]) > 500}
    if not data:
        sys.exit("Данные не загрузились. Проверьте интернет и повторите.")
    text = report(run(data, tf), months, tf, len(data))
    with open("backtest_result.txt", "w", encoding="utf-8") as f:
        f.write(text + "\n")
    print("\n" + text)


if __name__ == "__main__":
    main(sys.argv[1:])
