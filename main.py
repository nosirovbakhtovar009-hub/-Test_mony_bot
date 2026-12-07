#!/usr/bin/env python3
"""
Signal Bot — Telegram-бот технического анализа для Bybit и Pocket Option.

Откуда берутся цены (ключи не нужны):
  • Крипто (BTCUSDT, ETHUSDT ...) — публичный API Bybit.
  • Форекс (EURUSD, GBPUSD ...)   — котировки Yahoo Finance.
  • OTC-пары Pocket Option не анализируются: у них нет публичного источника цен.

Запуск:  python main.py
Токен бота берётся из файла .env (строка BOT_TOKEN=...) или из переменной окружения BOT_TOKEN.
"""

import json
import logging
import os
import re
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from html import escape

import requests

BASE_DIR = os.path.dirname(os.path.abspath(__file__))


# ═════════════════════════ НАСТРОЙКИ ═════════════════════════

def load_env():
    """Читает настройки из .env (или env.txt) рядом со скриптом — без лишних библиотек."""
    for name in (".env", ".env.txt", "env.txt"):
        path = os.path.join(BASE_DIR, name)
        if not os.path.exists(path):
            continue
        with open(path, encoding="utf-8-sig") as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, value = line.split("=", 1)
                value = value.split(" #", 1)[0].split("\t#", 1)[0]  # убрать комментарий в конце строки
                os.environ.setdefault(key.strip(), value.strip().strip("\"'"))
        break


def env_num(name, default, cast=int):
    try:
        return cast(os.getenv(name, default))
    except ValueError:
        return cast(default)


load_env()

BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
DEFAULT_TF = os.getenv("DEFAULT_TIMEFRAME", "5")        # таймфрейм по умолчанию, минут
AUTO_TF = os.getenv("AUTO_TIMEFRAME", "5")              # таймфрейм для авто-сигналов
AUTO_INTERVAL_MIN = env_num("AUTO_INTERVAL_MIN", 5)     # как часто проверять рынок для авто-сигналов
MIN_SCORE = env_num("MIN_SCORE", 4)                     # минимальная сила сигнала (из 6)
EXPIRY_CANDLES = env_num("EXPIRY_CANDLES", 3)           # экспирация Pocket Option, в свечах
PAYOUT = env_num("PAYOUT", 85, float)                   # выплата Pocket Option, % (для расчёта безубытка)
TZ_OFFSET = env_num("TZ_OFFSET", 5)                     # ваш часовой пояс (UTC+5 — Душанбе)
ADX_MIN = env_num("ADX_MIN", 18, float)                 # фильтр флэта: при ADX ниже этого значения сигнал отменяется (0 — выключить)
HTF_FILTER = env_num("HTF_FILTER", 1)                   # 1 — не торговать против тренда старшего таймфрейма, 0 — выключить
TRADE_HORIZON = env_num("TRADE_HORIZON", 24)            # сколько свечей ждать тейк или стоп в проверке на истории (Bybit)

CRYPTO_PAIRS = ["BTCUSDT", "ETHUSDT", "SOLUSDT", "XRPUSDT", "BNBUSDT", "DOGEUSDT", "TONUSDT", "LTCUSDT"]
FOREX_PAIRS = ["EURUSD", "GBPUSD", "USDJPY", "AUDUSD", "USDCAD", "USDCHF", "EURJPY", "GBPJPY", "EURGBP", "NZDUSD"]

CRYPTO_BASES = {p[:-4] for p in CRYPTO_PAIRS} | {"ADA", "AVAX", "LINK", "DOT", "TRX", "BCH", "MATIC", "SHIB"}
FX_CODES = {"EUR", "USD", "GBP", "JPY", "AUD", "CAD", "CHF", "NZD"}

TF_LABEL = {"1": "1м", "5": "5м", "15": "15м", "30": "30м", "60": "1ч"}
DEFAULT_TF = DEFAULT_TF if DEFAULT_TF in TF_LABEL else "5"
AUTO_TF = AUTO_TF if AUTO_TF in TF_LABEL else "5"
TF_ALIASES = {
    "1": "1", "1m": "1", "1м": "1", "5": "5", "5m": "5", "5м": "5",
    "15": "15", "15m": "15", "15м": "15", "30": "30", "30m": "30", "30м": "30",
    "60": "60", "60m": "60", "60м": "60", "1h": "60", "1ч": "60", "h": "60", "ч": "60",
}
HTF_MAP = {"1": "15", "5": "60", "15": "60", "30": "60"}  # старший таймфрейм для подтверждения тренда (у 1ч его нет)
YAHOO_TF = {"1": ("1m", "5d"), "5": ("5m", "1mo"), "15": ("15m", "1mo"), "30": ("30m", "1mo"), "60": ("60m", "3mo")}
MAX_CANDLES = 1000
CACHE_SEC = 20

SUBSCRIBERS_FILE = os.path.join(BASE_DIR, "subscribers.json")
API = f"https://api.telegram.org/bot{BOT_TOKEN}/"
UA = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) SignalBot/1.0"}
TZ = timezone(timedelta(hours=TZ_OFFSET))

logging.basicConfig(level=logging.INFO, format="%(asctime)s  %(levelname)s  %(message)s", datefmt="%H:%M:%S")
log = logging.getLogger("signal_bot")


# ═════════════════════════ ДАННЫЕ ═════════════════════════

class DataError(Exception):
    """Понятная пользователю ошибка получения данных."""


_cache = {}
_cache_lock = threading.Lock()


def drop_unclosed(cd, tf, now=None):
    """Убирает свечи, которые ещё не закрылись (время закрытия в будущем).
    Страховка от источников, которые отдают «рисующуюся» свечу: по ней сигнал может поменяться."""
    now = time.time() if now is None else now
    step = int(tf) * 60
    n = len(cd["t"])
    while n > 0 and cd["t"][n - 1] + step > now:
        n -= 1
    if n == len(cd["t"]):
        return cd
    out = {k: cd[k][:n] for k in ("t", "o", "h", "l", "c")}
    out["last"] = cd["last"]
    return out


def get_candles(symbol, source, tf):
    """Свечи с кэшем на 20 секунд, чтобы не дёргать биржу при каждом нажатии."""
    key = (symbol, tf)
    with _cache_lock:
        hit = _cache.get(key)
        if hit and time.time() - hit[0] < CACHE_SEC:
            return hit[1]
    data = fetch_bybit(symbol, tf) if source == "bybit" else fetch_yahoo(symbol, tf)
    data = drop_unclosed(data, tf)
    if len(data["c"]) < 80:
        raise DataError("Слишком мало закрытых свечей для анализа.")
    with _cache_lock:
        _cache[key] = (time.time(), data)
    return data


def fetch_bybit(symbol, tf):
    try:
        r = requests.get(
            "https://api.bybit.com/v5/market/kline",
            params={"category": "linear", "symbol": symbol, "interval": tf, "limit": MAX_CANDLES},
            headers=UA, timeout=15,
        )
    except requests.RequestException as e:
        raise DataError(f"Нет связи с Bybit ({e.__class__.__name__}). Проверьте интернет.")
    if r.status_code == 403:
        raise DataError("Bybit отклонил запрос (403): API Bybit недоступен из этой страны или с этого сервера.")
    if r.status_code != 200:
        raise DataError(f"Bybit ответил кодом {r.status_code}. Попробуйте позже.")
    data = r.json()
    if data.get("retCode") != 0:
        msg = str(data.get("retMsg", ""))
        if "symbol" in msg.lower():
            raise DataError(f"Пара {symbol} не найдена на Bybit.")
        raise DataError(f"Bybit: {msg}")
    rows = (data.get("result") or {}).get("list") or []
    rows = rows[::-1]  # Bybit отдаёт от новых к старым
    if len(rows) < 80:
        raise DataError("Bybit вернул слишком мало свечей для анализа.")
    last_price = float(rows[-1][4])
    rows = rows[:-1]  # последняя свеча ещё не закрыта — в анализ не берём
    return {
        "t": [int(x[0]) // 1000 for x in rows],
        "o": [float(x[1]) for x in rows],
        "h": [float(x[2]) for x in rows],
        "l": [float(x[3]) for x in rows],
        "c": [float(x[4]) for x in rows],
        "last": last_price,
    }


def fetch_yahoo(symbol, tf):
    interval, rng = YAHOO_TF[tf]
    try:
        r = requests.get(
            f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}=X",
            params={"interval": interval, "range": rng}, headers=UA, timeout=15,
        )
    except requests.RequestException as e:
        raise DataError(f"Нет связи с источником котировок форекс ({e.__class__.__name__}).")
    if r.status_code == 429:
        raise DataError("Источник котировок форекс временно ограничил запросы. Попробуйте через минуту.")
    try:
        data = r.json()
    except ValueError:
        raise DataError(f"Источник котировок форекс ответил кодом {r.status_code}. Попробуйте позже.")
    chart = data.get("chart") or {}
    if chart.get("error") or not chart.get("result"):
        raise DataError(f"Нет данных по паре {symbol}.")
    res = chart["result"][0]
    q = ((res.get("indicators") or {}).get("quote") or [{}])[0]
    rows = [
        row for row in zip(res.get("timestamp") or [], q.get("open") or [], q.get("high") or [],
                           q.get("low") or [], q.get("close") or [])
        if None not in row
    ]
    if len(rows) < 80:
        raise DataError(f"Слишком мало данных по {symbol} для анализа.")
    last_price = (res.get("meta") or {}).get("regularMarketPrice") or rows[-1][4]
    rows = rows[:-1][-MAX_CANDLES:]  # последняя свеча ещё не закрыта
    return {
        "t": [int(x[0]) for x in rows],
        "o": [float(x[1]) for x in rows],
        "h": [float(x[2]) for x in rows],
        "l": [float(x[3]) for x in rows],
        "c": [float(x[4]) for x in rows],
        "last": float(last_price),
    }


# ═════════════════════════ ИНДИКАТОРЫ ═════════════════════════
# Все функции возвращают ряд той же длины, что и вход; None — пока данных мало.
# Значение в точке i зависит только от свечей до i включительно (нет «заглядывания в будущее»).

def ema(values, n):
    out, k, prev, acc, count = [None] * len(values), 2 / (n + 1), None, 0.0, 0
    for i, v in enumerate(values):
        if v is None:
            continue
        if prev is None:
            acc += v
            count += 1
            if count == n:
                prev = acc / n
                out[i] = prev
        else:
            prev = v * k + prev * (1 - k)
            out[i] = prev
    return out


def sma(values, n):
    out = [None] * len(values)
    for i in range(n - 1, len(values)):
        window = values[i - n + 1:i + 1]
        if None not in window:
            out[i] = sum(window) / n
    return out


def rsi(closes, n=14):
    out = [None] * len(closes)
    if len(closes) <= n:
        return out

    def value(g, l):
        if l == 0:
            return 100.0 if g > 0 else 50.0
        return 100 - 100 / (1 + g / l)

    deltas = [closes[i] - closes[i - 1] for i in range(1, len(closes))]
    avg_g = sum(max(d, 0) for d in deltas[:n]) / n
    avg_l = sum(max(-d, 0) for d in deltas[:n]) / n
    out[n] = value(avg_g, avg_l)
    for i in range(n + 1, len(closes)):
        d = deltas[i - 1]
        avg_g = (avg_g * (n - 1) + max(d, 0)) / n
        avg_l = (avg_l * (n - 1) + max(-d, 0)) / n
        out[i] = value(avg_g, avg_l)
    return out


def atr(h, l, c, n=14):
    out = [None] * len(c)
    if len(c) <= n:
        return out
    tr = [None] + [max(h[i] - l[i], abs(h[i] - c[i - 1]), abs(l[i] - c[i - 1])) for i in range(1, len(c))]
    prev = sum(tr[1:n + 1]) / n
    out[n] = prev
    for i in range(n + 1, len(c)):
        prev = (prev * (n - 1) + tr[i]) / n
        out[i] = prev
    return out


def bollinger(c, n=20, k=2.0):
    mid, up, lo = sma(c, n), [None] * len(c), [None] * len(c)
    for i in range(n - 1, len(c)):
        m = mid[i]
        sd = (sum((x - m) ** 2 for x in c[i - n + 1:i + 1]) / n) ** 0.5
        up[i], lo[i] = m + k * sd, m - k * sd
    return up, lo


def stochastic(h, l, c, n=14, d=3):
    k = [None] * len(c)
    for i in range(n - 1, len(c)):
        hh, ll = max(h[i - n + 1:i + 1]), min(l[i - n + 1:i + 1])
        k[i] = 50.0 if hh == ll else (c[i] - ll) / (hh - ll) * 100
    return k, sma(k, d)


def adx(h, l, c, n=14):
    """ADX по Уайлдеру: сила тренда от 0 до 100 (ниже ~20 — рынок во флэте, выше ~25 — тренд)."""
    size = len(c)
    out = [None] * size
    if size < 2 * n + 1:
        return out
    tr, pdm, mdm = [0.0] * size, [0.0] * size, [0.0] * size
    for i in range(1, size):
        up, down = h[i] - h[i - 1], l[i - 1] - l[i]
        pdm[i] = up if up > down and up > 0 else 0.0
        mdm[i] = down if down > up and down > 0 else 0.0
        tr[i] = max(h[i] - l[i], abs(h[i] - c[i - 1]), abs(l[i] - c[i - 1]))
    s_tr, s_p, s_m = sum(tr[1:n + 1]), sum(pdm[1:n + 1]), sum(mdm[1:n + 1])
    dx = [None] * size

    def dx_value():
        if s_tr == 0:
            return 0.0
        pdi, mdi = 100 * s_p / s_tr, 100 * s_m / s_tr
        return 0.0 if pdi + mdi == 0 else 100 * abs(pdi - mdi) / (pdi + mdi)

    dx[n] = dx_value()
    for i in range(n + 1, size):
        s_tr = s_tr - s_tr / n + tr[i]
        s_p = s_p - s_p / n + pdm[i]
        s_m = s_m - s_m / n + mdm[i]
        dx[i] = dx_value()
    prev = sum(dx[n:2 * n]) / n
    out[2 * n - 1] = prev
    for i in range(2 * n, size):
        prev = (prev * (n - 1) + dx[i]) / n
        out[i] = prev
    return out


def compute(cd):
    c, h, l = cd["c"], cd["h"], cd["l"]
    e12, e26 = ema(c, 12), ema(c, 26)
    macd = [a - b if a is not None and b is not None else None for a, b in zip(e12, e26)]
    signal = ema(macd, 9)
    hist = [m - s if m is not None and s is not None else None for m, s in zip(macd, signal)]
    k, d = stochastic(h, l, c)
    bb_up, bb_lo = bollinger(c)
    return {
        "c": c, "ema9": ema(c, 9), "ema21": ema(c, 21), "ema50": ema(c, 50),
        "hist": hist, "rsi": rsi(c), "k": k, "d": d, "bb_up": bb_up, "bb_lo": bb_lo, "atr": atr(h, l, c),
        "adx": adx(h, l, c),
    }


NEED_NOW = ("ema9", "ema21", "ema50", "hist", "rsi", "k", "d", "bb_up", "bb_lo", "atr")
NEED_PREV = ("ema9", "ema21", "hist")


def evaluate(ind, i):
    """Каждый из 6 индикаторов голосует: +1 (вверх), −1 (вниз) или 0. Сумма — сила сигнала."""
    if i < 1 or any(ind[key][i] is None for key in NEED_NOW) or any(ind[key][i - 1] is None for key in NEED_PREV):
        return None
    c = ind["c"][i]
    e9, e21, e50 = ind["ema9"][i], ind["ema21"][i], ind["ema50"][i]
    h, hp = ind["hist"][i], ind["hist"][i - 1]
    r, k, d = ind["rsi"][i], ind["k"][i], ind["d"][i]
    up, lo = ind["bb_up"][i], ind["bb_lo"][i]
    votes = []

    # 1. Общий тренд
    v = 1 if c > e50 else -1
    votes.append(("Тренд", v, "цена выше EMA50" if v > 0 else "цена ниже EMA50"))

    # 2. Быстрые скользящие
    v = 1 if e9 > e21 else -1
    fresh = (ind["ema9"][i - 1] - ind["ema21"][i - 1]) * (e9 - e21) < 0
    text = ("EMA9 выше EMA21" if v > 0 else "EMA9 ниже EMA21") + (" (свежее пересечение)" if fresh else "")
    votes.append(("EMA 9/21", v, text))

    # 3. MACD
    if h > 0 and h >= hp:
        v, text = 1, "растёт выше нуля"
    elif h < 0 and h <= hp:
        v, text = -1, "падает ниже нуля"
    else:
        v, text = 0, "импульс слабеет"
    votes.append(("MACD", v, text))

    # 4. RSI
    if r >= 75:
        v, text = -1, "перекупленность, возможен откат"
    elif r <= 25:
        v, text = 1, "перепроданность, возможен отскок"
    elif r > 55:
        v, text = 1, "импульс вверх"
    elif r < 45:
        v, text = -1, "импульс вниз"
    else:
        v, text = 0, "нейтрально"
    votes.append(("RSI", v, f"{r:.0f} — {text}"))

    # 5. Стохастик
    if k > d and k < 80:
        v, text = 1, "%K выше %D"
    elif k < d and k > 20:
        v, text = -1, "%K ниже %D"
    else:
        v, text = 0, "в зоне перекупленности" if k >= 80 else "в зоне перепроданности"
    votes.append(("Стохастик", v, f"{k:.0f} — {text}"))

    # 6. Полосы Боллинджера
    if c < lo:
        v, text = 1, "цена ниже нижней полосы — возможен отскок"
    elif c > up:
        v, text = -1, "цена выше верхней полосы — возможен откат"
    else:
        v, text = 0, "цена внутри канала"
    votes.append(("Боллинджер", v, text))

    return {"score": sum(x[1] for x in votes), "votes": votes, "atr": ind["atr"][i], "adx": ind["adx"][i]}


def direction(score):
    if score >= MIN_SCORE:
        return "BUY"
    if score <= -MIN_SCORE:
        return "SELL"
    return "WAIT"


def trend_dir(ind, i):
    """Тренд на графике: +1 вверх, −1 вниз, 0 — явного тренда нет. None — данных ещё мало."""
    if i is None or i < 0:
        return None
    e9, e21, e50 = ind["ema9"][i], ind["ema21"][i], ind["ema50"][i]
    if e9 is None or e21 is None or e50 is None:
        return None
    c = ind["c"][i]
    if c > e50 and e9 > e21:
        return 1
    if c < e50 and e9 < e21:
        return -1
    return 0


def filter_signal(raw, adx_value, htf_dir, htf_tf):
    """Отменяет сомнительные сигналы: во флэте и против тренда старшего таймфрейма.
    Возвращает (направление, список причин отмены)."""
    if raw == "WAIT":
        return raw, []
    reasons = []
    if ADX_MIN > 0 and adx_value is not None and adx_value < ADX_MIN:
        reasons.append(f"рынок во флэте (ADX {adx_value:.0f}, нужно от {ADX_MIN:g})")
    if htf_dir is not None and ((raw == "BUY" and htf_dir < 0) or (raw == "SELL" and htf_dir > 0)):
        reasons.append(f"это против тренда на {TF_LABEL[htf_tf]} ({'вниз' if htf_dir < 0 else 'вверх'})")
    return ("WAIT" if reasons else raw), reasons


def load_htf(symbol, source, tf):
    """Свечи и индикаторы старшего таймфрейма. None — фильтр выключен или данных нет (тогда он пропускается)."""
    htf_tf = HTF_MAP.get(tf)
    if not HTF_FILTER or not htf_tf:
        return None
    try:
        cd = get_candles(symbol, source, htf_tf)
    except DataError:
        return None
    return {"tf": htf_tf, "cd": cd, "ind": compute(cd)}


def htf_index(cd, tf, htf):
    """Для каждой свечи — индекс последней ЗАКРЫТОЙ свечи старшего таймфрейма на момент её закрытия.
    Так в проверке на истории нет «заглядывания в будущее»."""
    ht, step_h, step = htf["cd"]["t"], int(htf["tf"]) * 60, int(tf) * 60
    out, j = [], -1
    for t in cd["t"]:
        while j + 1 < len(ht) and ht[j + 1] + step_h <= t + step:
            j += 1
        out.append(j if j >= 0 else None)
    return out


def analyze(symbol, source, tf):
    cd = get_candles(symbol, source, tf)
    ind = compute(cd)
    ev = evaluate(ind, len(cd["c"]) - 1)
    if ev is None:
        raise DataError("Недостаточно данных для расчёта индикаторов.")
    closed_at = cd["t"][-1] + int(tf) * 60
    stale = source == "yahoo" and time.time() - closed_at > max(3 * int(tf) * 60, 15 * 60)
    htf = load_htf(symbol, source, tf)
    htf_dir = htf_tf = None
    if htf:
        htf_dir = trend_dir(htf["ind"], htf_index(cd, tf, htf)[-1])
        htf_tf = htf["tf"] if htf_dir is not None else None
    raw = direction(ev["score"])
    final, reasons = filter_signal(raw, ev["adx"], htf_dir, htf_tf)
    return {"symbol": symbol, "source": source, "tf": tf, "cd": cd, "ind": ind, "ev": ev,
            "dir": final, "raw_dir": raw, "filters": reasons, "htf": htf, "htf_dir": htf_dir, "htf_tf": htf_tf,
            "closed_at": closed_at, "stale": stale}


def signals_on_history(res, filtered, step):
    """Идёт по истории и отдаёт (индекс свечи, направление, оценка) для каждого сигнала.
    После сигнала `step` свечей новых сделок нет: сделки не пересекаются и не завышают выборку."""
    ind = res["ind"]
    size = len(res["cd"]["c"])
    htf = res["htf"] if filtered else None
    hmap = htf_index(res["cd"], res["tf"], htf) if htf else None
    i = 1
    while i < size - 1:
        ev = evaluate(ind, i)
        d = direction(ev["score"]) if ev else "WAIT"
        if d != "WAIT" and filtered:
            hd = trend_dir(htf["ind"], hmap[i]) if htf else None
            d, _ = filter_signal(d, ev["adx"], hd, htf["tf"] if htf else None)
        if d == "WAIT":
            i += 1
            continue
        yield i, d, ev
        i += step


def wilson(wins, n, z=1.96):
    """95%-интервал для доли побед: показывает, насколько результат может быть случайным."""
    if n == 0:
        return 0.0, 1.0
    p = wins / n
    d = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / d
    half = z * ((p * (1 - p) / n + z * z / (4 * n * n)) ** 0.5) / d
    return max(0.0, centre - half), min(1.0, centre + half)


def backtest(res, filtered=True, expiry=EXPIRY_CANDLES):
    """Те же правила на истории: куда ушла цена через `expiry` свечей после сигнала. → (плюс, минус, ничья)"""
    c = res["cd"]["c"]
    wins = losses = ties = 0
    for i, d, _ in signals_on_history(res, filtered, expiry):
        if i + expiry >= len(c):
            break
        diff = c[i + expiry] - c[i]
        if diff == 0:
            ties += 1
        elif (diff > 0) == (d == "BUY"):
            wins += 1
        else:
            losses += 1
    return wins, losses, ties


def sltp_backtest(res, filtered=True, horizon=TRADE_HORIZON):
    """Только Bybit: чем кончались сделки со стопом 1.5 ATR и тейками 1.5 и 3 ATR за `horizon` свечей.
    Если стоп и тейк задеты в одной свече, считаем худшее — стоп. Комиссии и проскальзывание не учтены.
    → (сделок, тейк 1 раньше стопа, тейк 2 раньше стопа, стоп раньше тейка 1, ни то ни другое)"""
    cd = res["cd"]
    h, l, c = cd["h"], cd["l"], cd["c"]
    n = tp1 = tp2 = stops = none = 0
    for i, d, ev in signals_on_history(res, filtered, horizon):
        if i + horizon > len(c) - 1:  # у свежих сигналов окно ожидания ещё не закончилось — не считаем
            break
        a, sgn = ev["atr"], 1 if d == "BUY" else -1
        entry = c[i]
        stop, t1, t2 = entry - sgn * 1.5 * a, entry + sgn * 1.5 * a, entry + sgn * 3 * a
        reached1 = reached2 = stopped = False
        for j in range(i + 1, min(len(c) - 1, i + horizon) + 1):
            hit_stop = l[j] <= stop if sgn > 0 else h[j] >= stop
            hit1 = h[j] >= t1 if sgn > 0 else l[j] <= t1
            hit2 = h[j] >= t2 if sgn > 0 else l[j] <= t2
            if hit_stop:
                stopped = not reached1
                break
            reached1 = reached1 or hit1
            if hit2:
                reached2 = True
                break
        n += 1
        if stopped:
            stops += 1
        elif reached1:
            tp1 += 1
            tp2 += reached2
        else:
            none += 1
    return n, tp1, tp2, stops, none


# ═════════════════════════ ТЕКСТЫ ═════════════════════════

def resolve_symbol(raw):
    """'btc', 'BTC/USD', 'eur/usd', 'EURUSD' → (символ, источник). OTC → ('OTC', None)."""
    s = raw.upper().replace("/", "").replace("-", "").replace("_", "").strip()
    if "OTC" in s:
        return "OTC", None
    if s.endswith("USDT") and len(s) > 4:
        return s, "bybit"
    if s in CRYPTO_BASES:
        return s + "USDT", "bybit"
    if s.endswith("USD") and s[:-3] in CRYPTO_BASES:
        return s[:-3] + "USDT", "bybit"
    if len(s) == 6 and s[:3] in FX_CODES and s[3:] in FX_CODES and s[:3] != s[3:]:
        return s, "yahoo"
    return None, None


def fmt_price(p):
    if p >= 1000:
        return f"{p:,.2f}".replace(",", " ")
    if p >= 10:
        return f"{p:.3f}"
    if p >= 1:
        return f"{p:.5f}"
    return f"{p:.6f}"


def fmt_time(ts):
    return datetime.fromtimestamp(ts, TZ).strftime("%d.%m %H:%M") + f" (UTC{TZ_OFFSET:+d})"


def forex_weekend():
    now = datetime.now(timezone.utc)
    wd = now.weekday()
    return wd == 5 or (wd == 4 and now.hour >= 21) or (wd == 6 and now.hour < 21)


VOTE_ICON = {1: "🟢", -1: "🔴", 0: "⚪"}
DIR_ICON = {"BUY": "🟢", "SELL": "🔴", "WAIT": "⚪"}
OTC_TEXT = ("OTC-пары Pocket Option бот не анализирует: их котировки создаёт сам брокер, "
            "публичного источника цен для них нет. Форекс-пары работают по будням, крипто — всегда.")


def format_signal(res):
    sym, tf, ev, d = res["symbol"], res["tf"], res["ev"], res["dir"]
    src = "Bybit" if res["source"] == "bybit" else "Форекс"
    lines = [f"{DIR_ICON[d]} <b>{sym}</b> · {TF_LABEL[tf]} · {src}"]

    if res["stale"]:
        lines += [
            "", "⏸ <b>Рынок форекс сейчас закрыт</b> (выходные или пауза в торгах).",
            "На Pocket Option в это время открыты только OTC-пары, а их котировки создаёт сам брокер — "
            "публичных данных для анализа нет.",
            f"Последняя свеча: {fmt_time(res['closed_at'])}",
            "", "Пока рынок закрыт, можно проверить стратегию на истории — кнопка ниже.",
        ]
        return "\n".join(lines)

    price = res["cd"]["last"]
    if d == "WAIT" and res["filters"]:
        side = "покупку" if res["raw_dir"] == "BUY" else "продажу"
        lines += [f"Сигнал: <b>ждать</b> — индикаторы за {side} (счёт {ev['score']:+d} из 6), "
                  f"но {'; '.join(res['filters'])}",
                  f"💰 Цена: {fmt_price(price)}"]
    elif d == "WAIT":
        lines += [f"Сигнал: <b>ждать</b> — индикаторы расходятся (счёт {ev['score']:+d} из 6)",
                  f"💰 Цена: {fmt_price(price)}"]
    else:
        buy = d == "BUY"
        n = abs(ev["score"])
        lines += [
            f"Сигнал: <b>{'ПОКУПКА · LONG' if buy else 'ПРОДАЖА · SHORT'}</b>",
            f"Сила: {'▰' * n}{'▱' * (6 - n)} {n}/6", "",
            f"💰 Цена: {fmt_price(price)}",
        ]
        if res["source"] == "bybit":
            a, sgn = ev["atr"], 1 if buy else -1
            lines += [
                f"🛑 Стоп-лосс: {fmt_price(price - sgn * 1.5 * a)}",
                f"🎯 Тейк 1: {fmt_price(price + sgn * 1.5 * a)}",
                f"🎯 Тейк 2: {fmt_price(price + sgn * 3 * a)}",
            ]
        po_name = f"{sym[:-4]}/USD" if res["source"] == "bybit" else f"{sym[:3]}/{sym[3:]}"
        lines += ["", f"📱 Pocket Option ({po_name}): <b>{'ВВЕРХ ⬆️' if buy else 'ВНИЗ ⬇️'}</b>, "
                      f"экспирация {int(tf) * EXPIRY_CANDLES} мин"]

    lines += ["", "<b>Индикаторы</b>"]
    lines += [f"{VOTE_ICON[v]} {name}: {text}" for name, v, text in ev["votes"]]

    ctx = []
    if ev["adx"] is not None:
        ctx.append(f"ADX {ev['adx']:.0f} — " + ("тренд есть" if ev["adx"] >= (ADX_MIN or 20) else "флэт"))
    if res["htf_dir"] is not None:
        ctx.append(f"{TF_LABEL[res['htf_tf']]}: " + {1: "тренд вверх", -1: "тренд вниз", 0: "явного тренда нет"}[res["htf_dir"]])
    if ctx:
        lines += ["", "📊 " + " · ".join(ctx)]
    if d != "WAIT":
        w, lo_, _ = backtest(res)
        if w + lo_ >= 5:
            lo, hi = wilson(w, w + lo_)
            lines.append(f"🧪 На истории по тем же правилам: {w / (w + lo_) * 100:.0f}% побед "
                         f"({w + lo_} сделок, 95%-интервал {lo * 100:.0f}–{hi * 100:.0f}%)")
    lines += ["", f"🕒 Свеча закрыта: {fmt_time(res['closed_at'])}",
              "<i>Это не финансовый совет. Сначала проверяйте на демо-счёте.</i>"]
    return "\n".join(lines)


def backtest_block(title, wins, losses, ties):
    n = wins + losses
    if n == 0:
        return [f"<b>{title}</b>", "Сигналов не было."]
    lo, hi = wilson(wins, n)
    profit = wins * PAYOUT / 100 - losses
    return [
        f"<b>{title}</b>",
        f"Сделок: {n + ties}   ✅ {wins}   ❌ {losses}   ➖ {ties}",
        f"Процент побед: <b>{wins / n * 100:.1f}%</b> (95%-интервал {lo * 100:.0f}–{hi * 100:.0f}%)",
        f"Итог при ставке 1$ на каждый сигнал: <b>{profit:+.2f}$</b>",
    ]


def format_backtest(res):
    sym, tf, c = res["symbol"], res["tf"], res["cd"]["c"]
    hours = len(c) * int(tf) / 60
    period = f"{hours:.0f} ч" if hours < 48 else f"{hours / 24:.0f} дн"
    base = backtest(res, filtered=False)
    use_filters = ADX_MIN > 0 or res["htf"] is not None
    lines = [
        f"📈 <b>Проверка на истории · {sym} · {TF_LABEL[tf]}</b>",
        f"Период: последние {period} ({len(c)} свечей)",
        f"Правило: сигнал при силе ≥ {MIN_SCORE}/6, итог через {EXPIRY_CANDLES} свечи "
        f"({int(tf) * EXPIRY_CANDLES} мин). Сделки не пересекаются.", "",
    ]
    lines += backtest_block("Базовые правила", *base)
    final = base
    if use_filters:
        final = backtest(res, filtered=True)
        names = (["не во флэте"] if ADX_MIN > 0 else []) + ([f"по тренду {TF_LABEL[res['htf']['tf']]}"] if res["htf"] else [])
        lines += [""] + backtest_block("С фильтрами (" + ", ".join(names) + ")", *final)
    if HTF_FILTER and tf in HTF_MAP and res["htf"] is None:
        lines += ["", f"ℹ️ Данные старшего таймфрейма ({TF_LABEL[HTF_MAP[tf]]}) получить не удалось — этот фильтр пропущен."]

    wins, losses, _ = final
    n = wins + losses
    breakeven = 1 / (1 + PAYOUT / 100)
    lines.append("")
    if n < 20:
        lines.append(f"⚖️ Сделок слишком мало ({n}) — вывод делать рано. Попробуйте другой таймфрейм.")
    else:
        lo, hi = wilson(wins, n)
        if lo > breakeven:
            lines.append(f"✅ Результат выше безубытка ({breakeven * 100:.1f}%) и это вряд ли случайность — но только на истории.")
        elif hi < breakeven:
            lines.append(f"👎 Результат ниже безубытка ({breakeven * 100:.1f}%): на этой паре и таймфрейме лучше не торговать.")
        else:
            lines.append(f"⚖️ Интервал включает безубыток ({breakeven * 100:.1f}%): неотличимо от случайности. "
                         "Нужно больше данных.")

    if res["source"] == "bybit":
        cnt, tp1, tp2, stops, none = sltp_backtest(res, use_filters)
        if cnt:
            lines += ["", f"<b>Стоп и тейки по сигналам ({cnt} сделок, ждём до {TRADE_HORIZON} свечей)</b>",
                      f"🎯 Тейк 1 раньше стопа: {tp1 / cnt * 100:.0f}%   🎯 Тейк 2: {tp2 / cnt * 100:.0f}%",
                      f"🛑 Стоп раньше тейка 1: {stops / cnt * 100:.0f}%   ⏳ Ни то ни другое: {none / cnt * 100:.0f}%",
                      "Тейк 1 равен стопу по размеру, значит безубыток около 50% (без комиссий)."]
    lines += ["", "<i>Прошлые результаты не гарантируют будущих.</i>"]
    return "\n".join(lines)


def format_scan(results, tf):
    ok = sorted((r for r in results if "error" not in r and not r["stale"]), key=lambda r: -abs(r["ev"]["score"]))
    closed = [r for r in results if "error" not in r and r["stale"]]
    errors = [r for r in results if "error" in r]
    lines = [f"🔍 <b>Скан рынка · {TF_LABEL[tf]}</b>", ""]
    for r in ok:
        s, d = r["ev"]["score"], r["dir"]
        if d == "BUY":
            lines.append(f"🟢 <b>{r['symbol']}</b> — покупка / вверх, сила {abs(s)}/6")
        elif d == "SELL":
            lines.append(f"🔴 <b>{r['symbol']}</b> — продажа / вниз, сила {abs(s)}/6")
        else:
            lines.append(f"⚪ {r['symbol']} — ждать ({s:+d})" + (" · отфильтровано" if r["filters"] else ""))
    if not ok:
        lines.append("Нет данных для анализа.")
    if closed:
        lines += ["", f"⏸ Форекс закрыт — {len(closed)} пар пропущено (на Pocket Option сейчас только OTC)."]
    if errors:
        lines += ["", "⚠️ Не удалось получить: " + ", ".join(r["symbol"] for r in errors)]
        lines += [escape(m) for m in sorted({r["error"] for r in errors})]
    strong = [r for r in ok if r["dir"] != "WAIT"]
    if strong:
        lines += ["", "Нажмите на пару, чтобы открыть подробный сигнал."]
    else:
        lines += ["", "Сильных сигналов сейчас нет — лучше подождать."]
    return "\n".join(lines), strong


HELP_TEXT = (
    "👋 <b>Сигнальный бот · Bybit + Pocket Option</b>\n\n"
    "Анализирую графики по 6 индикаторам (тренд EMA50, EMA 9/21, MACD, RSI, стохастик, Боллинджер). "
    "Каждый голосует «вверх» или «вниз», сумма голосов — сила сигнала. "
    f"Сигнал даётся, когда сила ≥ {MIN_SCORE} из 6. "
    "Дополнительно бот отменяет сигнал, если рынок во флэте (низкий ADX) или сделка идёт против тренда старшего таймфрейма.\n\n"
    "<b>Как пользоваться</b>\n"
    "• Кнопки ниже или просто напишите пару: <code>BTCUSDT</code>, <code>EURUSD 1</code>, <code>eth 15</code>\n"
    "• /scan — найти самые сильные сигналы сейчас\n"
    "• /backtest EURUSD 1 — как эти правила сработали бы на истории\n"
    "• /auto — присылать сильные сигналы автоматически\n"
    "• Таймфреймы: 1, 5, 15, 30, 60 минут\n\n"
    "<b>Bybit</b> — вход, стоп-лосс и тейк-профиты (по ATR).\n"
    f"<b>Pocket Option</b> — направление ВВЕРХ/ВНИЗ и экспирация ({EXPIRY_CANDLES} свечи). "
    "Крипто-сигналы подходят и для пар BTC/USD, ETH/USD на Pocket Option.\n\n"
    f"ℹ️ {OTC_TEXT}\n\n"
    "⚠️ Ни один бот не угадывает рынок всегда. Сигнал — подсказка, а не гарантия. "
    "Перед торговлей проверьте пару через /backtest и потренируйтесь на демо-счёте."
)


# ═════════════════════════ КЛАВИАТУРЫ ═════════════════════════

def btn(text, data):
    return {"text": text, "callback_data": data}


def main_menu():
    return {"inline_keyboard": [
        [btn("₿ Крипто · Bybit", "menu:crypto"), btn("💱 Форекс · Pocket Option", "menu:forex")],
        [btn("🔍 Скан рынка", f"scan:{DEFAULT_TF}"), btn("🔔 Авто-сигналы", "auto")],
        [btn("ℹ️ Помощь", "help")],
    ]}


def pairs_keyboard(pairs):
    rows, row = [], []
    for p in pairs:
        row.append(btn(p, f"sig:{p}:{DEFAULT_TF}"))
        if len(row) == 3:
            rows.append(row)
            row = []
    if row:
        rows.append(row)
    rows.append([btn("🏠 Меню", "menu:main")])
    return {"inline_keyboard": rows}


def signal_keyboard(symbol, tf):
    tfs = [btn(("• " if t == tf else "") + TF_LABEL[t], f"sig:{symbol}:{t}") for t in ("1", "5", "15", "60")]
    return {"inline_keyboard": [
        tfs,
        [btn("🔄 Обновить", f"sig:{symbol}:{tf}"), btn("📈 Проверка на истории", f"bt:{symbol}:{tf}")],
        [btn("🏠 Меню", "menu:main")],
    ]}


def scan_keyboard(strong, tf):
    rows, row = [], []
    for r in strong[:8]:
        row.append(btn(f"{DIR_ICON[r['dir']]} {r['symbol']}", f"sig:{r['symbol']}:{tf}"))
        if len(row) == 2:
            rows.append(row)
            row = []
    if row:
        rows.append(row)
    rows.append([btn(("• " if t == tf else "") + TF_LABEL[t], f"scan:{t}") for t in ("1", "5", "15", "60")])
    rows.append([btn("🏠 Меню", "menu:main")])
    return {"inline_keyboard": rows}


# ═════════════════════════ TELEGRAM ═════════════════════════

def tg(method, **params):
    try:
        r = requests.post(API + method, json=params, timeout=params.get("timeout", 0) + 15)
        return r.json()
    except (requests.RequestException, ValueError) as e:
        return {"ok": False, "description": f"нет связи с Telegram ({e.__class__.__name__})"}


def send(chat_id, text, keyboard=None):
    params = {"chat_id": chat_id, "text": text, "parse_mode": "HTML"}
    if keyboard:
        params["reply_markup"] = keyboard
    res = tg("sendMessage", **params)
    if not res.get("ok"):
        log.warning("Не удалось отправить сообщение в %s: %s", chat_id, res.get("description"))
    return res


def typing(chat_id):
    tg("sendChatAction", chat_id=chat_id, action="typing")


# ═════════════════════════ ПОДПИСКИ (авто-сигналы) ═════════════════════════

_subs_lock = threading.Lock()
_wake = threading.Event()


def load_subs():
    try:
        with open(SUBSCRIBERS_FILE, encoding="utf-8") as f:
            return set(json.load(f))
    except (FileNotFoundError, ValueError):
        return set()


SUBS = load_subs()


def save_subs():
    try:
        with open(SUBSCRIBERS_FILE, "w", encoding="utf-8") as f:
            json.dump(sorted(SUBS), f)
    except OSError as e:
        log.warning("Не удалось сохранить подписчиков: %s", e)


def toggle_sub(chat_id):
    with _subs_lock:
        if chat_id in SUBS:
            SUBS.discard(chat_id)
            on = False
        else:
            SUBS.add(chat_id)
            on = True
        save_subs()
    if on:
        _wake.set()  # сразу проверить рынок для нового подписчика
    return on


def scan(tf):
    pairs = [(s, "bybit") for s in CRYPTO_PAIRS] + [(s, "yahoo") for s in FOREX_PAIRS]

    def job(pair):
        try:
            return analyze(pair[0], pair[1], tf)
        except DataError as e:
            return {"symbol": pair[0], "error": str(e)}
        except Exception:
            log.exception("Ошибка анализа %s", pair[0])
            return {"symbol": pair[0], "error": "внутренняя ошибка анализа"}

    with ThreadPoolExecutor(max_workers=6) as ex:
        return list(ex.map(job, pairs))


def auto_loop():
    sent_state = {}  # chat_id -> {symbol: последнее направление}, чтобы не повторять один и тот же сигнал
    while True:
        try:
            with _subs_lock:
                subs = list(SUBS)
            if subs:
                results = [r for r in scan(AUTO_TF) if "error" not in r and not r["stale"]]
                for chat in subs:
                    state = sent_state.setdefault(chat, {})
                    for r in results:
                        d, was = r["dir"], state.get(r["symbol"])
                        state[r["symbol"]] = d
                        if d == "WAIT" or d == was:
                            continue
                        res = send(chat, "🔔 <b>Авто-сигнал</b>\n" + format_signal(r), signal_keyboard(r["symbol"], AUTO_TF))
                        if res.get("error_code") == 403:  # пользователь заблокировал бота
                            with _subs_lock:
                                SUBS.discard(chat)
                                save_subs()
                            sent_state.pop(chat, None)
                            break
            for chat in list(sent_state):
                if chat not in SUBS:
                    sent_state.pop(chat, None)
        except Exception:
            log.exception("Ошибка в авто-сигналах")
        _wake.wait(AUTO_INTERVAL_MIN * 60)
        _wake.clear()


# ═════════════════════════ ОБРАБОТКА КОМАНД ═════════════════════════

def do_signal(chat_id, symbol, source, tf):
    typing(chat_id)
    try:
        res = analyze(symbol, source, tf)
    except DataError as e:
        send(chat_id, f"⚠️ {escape(str(e))}")
        return
    send(chat_id, format_signal(res), signal_keyboard(symbol, tf))


def do_backtest(chat_id, symbol, source, tf):
    typing(chat_id)
    try:
        res = analyze(symbol, source, tf)
    except DataError as e:
        send(chat_id, f"⚠️ {escape(str(e))}")
        return
    send(chat_id, format_backtest(res), signal_keyboard(symbol, tf))


def do_scan(chat_id, tf):
    typing(chat_id)
    text, strong = format_scan(scan(tf), tf)
    send(chat_id, text, scan_keyboard(strong, tf))


def do_auto(chat_id):
    if toggle_sub(chat_id):
        send(chat_id, f"🔔 <b>Авто-сигналы включены.</b>\nКаждые {AUTO_INTERVAL_MIN} мин проверяю "
                      f"{len(CRYPTO_PAIRS) + len(FOREX_PAIRS)} пар на таймфрейме {TF_LABEL[AUTO_TF]} "
                      f"и пишу, когда появляется сигнал силой ≥ {MIN_SCORE}/6.\nВыключить: /auto")
    else:
        send(chat_id, "🔕 Авто-сигналы выключены. Включить снова: /auto")


def symbol_and_tf(chat_id, args, usage):
    """Разбирает аргументы вида ['BTCUSDT', '5'] или ['EUR', 'USD', '1']."""
    if not args:
        send(chat_id, usage)
        return None
    symbol, source = resolve_symbol(args[0])
    rest = args[1:]
    if symbol is None and len(args) >= 2:
        symbol, source = resolve_symbol(args[0] + args[1])
        rest = args[2:]
    if symbol == "OTC":
        send(chat_id, "ℹ️ " + OTC_TEXT)
        return None
    if symbol is None:
        send(chat_id, f"Не знаю пару «{escape(args[0])}». Примеры: <code>BTCUSDT</code>, <code>EURUSD</code>. "
                      "Список: /pairs")
        return None
    tf = TF_ALIASES.get(rest[0].lower()) if rest else DEFAULT_TF
    if tf is None:
        send(chat_id, "Таймфрейм может быть 1, 5, 15, 30 или 60 (минут). Пример: <code>EURUSD 5</code>")
        return None
    return symbol, source, tf


def handle_text(chat_id, text):
    parts = text.split()
    if not parts:
        return
    cmd, args = parts[0].lower().split("@")[0], parts[1:]

    if cmd in ("/start", "/menu", "/help"):
        send(chat_id, HELP_TEXT, main_menu())
    elif cmd == "/pairs":
        send(chat_id, "<b>Крипто (Bybit, круглосуточно):</b>\n" + ", ".join(CRYPTO_PAIRS)
             + "\n\n<b>Форекс (Pocket Option, по будням):</b>\n" + ", ".join(FOREX_PAIRS)
             + "\n\nМожно написать и другую пару Bybit, например <code>AVAXUSDT</code>.", main_menu())
    elif cmd == "/scan":
        tf = TF_ALIASES.get(args[0].lower()) if args else DEFAULT_TF
        do_scan(chat_id, tf or DEFAULT_TF)
    elif cmd == "/auto":
        do_auto(chat_id)
    elif cmd == "/signal":
        parsed = symbol_and_tf(chat_id, args, "Напишите пару и таймфрейм: <code>/signal BTCUSDT 5</code>")
        if parsed:
            do_signal(chat_id, *parsed)
    elif cmd == "/backtest":
        parsed = symbol_and_tf(chat_id, args, "Напишите пару и таймфрейм: <code>/backtest EURUSD 1</code>")
        if parsed:
            do_backtest(chat_id, *parsed)
    elif cmd.startswith("/"):
        send(chat_id, "Не знаю такую команду. Вот меню:", main_menu())
    else:
        parsed = symbol_and_tf(chat_id, parts, "")
        if parsed:
            do_signal(chat_id, *parsed)


def handle_callback(chat_id, data):
    kind, _, rest = data.partition(":")
    if kind == "menu" and rest == "crypto":
        send(chat_id, f"₿ <b>Крипто · Bybit</b>\nВыберите пару (таймфрейм {TF_LABEL[DEFAULT_TF]}, потом можно сменить):",
             pairs_keyboard(CRYPTO_PAIRS))
    elif kind == "menu" and rest == "forex":
        note = ("\n\n⏸ Сейчас выходные: форекс закрыт, на Pocket Option только OTC. "
                "Сигналов не будет, но работает проверка на истории.") if forex_weekend() else ""
        send(chat_id, f"💱 <b>Форекс · Pocket Option</b>\nВыберите пару:{note}", pairs_keyboard(FOREX_PAIRS))
    elif kind == "menu":
        send(chat_id, HELP_TEXT, main_menu())
    elif kind in ("sig", "bt"):
        symbol, _, tf = rest.partition(":")
        symbol, source = resolve_symbol(symbol)
        if source and tf in TF_LABEL:
            (do_signal if kind == "sig" else do_backtest)(chat_id, symbol, source, tf)
    elif kind == "scan":
        do_scan(chat_id, rest if rest in TF_LABEL else DEFAULT_TF)
    elif kind == "auto":
        do_auto(chat_id)
    elif kind == "help":
        send(chat_id, HELP_TEXT, main_menu())


def handle_update(upd):
    try:
        if "message" in upd:
            msg = upd["message"]
            if msg.get("text"):
                handle_text(msg["chat"]["id"], msg["text"].strip())
        elif "callback_query" in upd:
            cq = upd["callback_query"]
            tg("answerCallbackQuery", callback_query_id=cq["id"])
            if cq.get("message"):
                handle_callback(cq["message"]["chat"]["id"], cq.get("data", ""))
    except Exception:
        log.exception("Ошибка при обработке сообщения")


# ═════════════════════════ ЗАПУСК ═════════════════════════

def fail(message):
    print("\n" + message + "\n")
    if sys.stdin and sys.stdin.isatty():
        input("Нажмите Enter, чтобы закрыть...")
    sys.exit(1)


def ask_token(reason):
    """Спрашивает токен прямо в окне Termux/консоли и сохраняет его в .env — ничего не нужно набирать вручную."""
    global BOT_TOKEN, API
    print("\n" + reason)
    while True:
        try:
            token = input("\nВставьте токен бота от @BotFather и нажмите Enter:\n> ")
        except EOFError:
            fail("❌ Токен не введён.")
        token = token.strip().strip("\"'")
        if token.upper().startswith("BOT_TOKEN="):
            token = token.split("=", 1)[1].strip().strip("\"'")
        if re.fullmatch(r"\d{5,}:[\w-]{20,}", token):
            break
        print("Это не похоже на токен. Он выглядит так: 123456789:AAH...xyz — скопируйте его целиком.")
    path = os.path.join(BASE_DIR, ".env")
    try:
        with open(path, encoding="utf-8-sig") as f:
            other = [line for line in f if not line.strip().upper().startswith("BOT_TOKEN")]
    except FileNotFoundError:
        other = []
    with open(path, "w", encoding="utf-8") as f:
        f.write(f"BOT_TOKEN={token}\n")
        f.writelines(other)
    print("✅ Токен сохранён. В следующий раз просто запускайте: python main.py")
    BOT_TOKEN, API = token, f"https://api.telegram.org/bot{token}/"


def main():
    interactive = bool(sys.stdin) and sys.stdin.isatty()
    if not BOT_TOKEN or ":" not in BOT_TOKEN:
        if not interactive:
            fail("❌ Не найден токен бота.\n"
                 "Создайте рядом с main.py файл .env с одной строкой:\n"
                 "BOT_TOKEN=123456789:ВАШ_ТОКЕН_ОТ_BOTFATHER\n"
                 "Подробно — в README.md.")
        ask_token("🔑 Токен бота ещё не настроен.")
    while True:
        me = tg("getMe")
        if me.get("ok"):
            break
        if me.get("error_code") == 401:
            if interactive:
                ask_token("❌ Telegram не принял токен: он скопирован не полностью или отозван.")
                continue
            fail("❌ Telegram не принял токен. Скопируйте его заново в @BotFather → /mybots → API Token.")
        fail(f"❌ Не удалось подключиться к Telegram: {me.get('description')}")
    username = me["result"]["username"]

    tg("deleteWebhook")
    tg("setMyCommands", commands=[
        {"command": "start", "description": "Главное меню"},
        {"command": "scan", "description": "Скан рынка — сильные сигналы"},
        {"command": "signal", "description": "Сигнал по паре: /signal BTCUSDT 5"},
        {"command": "backtest", "description": "Проверка на истории: /backtest EURUSD 1"},
        {"command": "auto", "description": "Включить/выключить авто-сигналы"},
        {"command": "pairs", "description": "Список пар"},
    ])
    threading.Thread(target=auto_loop, daemon=True).start()
    log.info("Бот @%s запущен. Откройте его в Telegram и нажмите /start. Остановить: Ctrl+C", username)

    pool = ThreadPoolExecutor(max_workers=8)
    offset = None
    while True:
        params = {"timeout": 30, "allowed_updates": ["message", "callback_query"]}
        if offset:
            params["offset"] = offset
        res = tg("getUpdates", **params)
        if not res.get("ok"):
            if res.get("error_code") == 409:
                log.error("Этот бот уже запущен в другом месте (ещё одно окно, телефон или сервер). "
                          "Остановите другую копию.")
                time.sleep(15)
            else:
                log.warning("Telegram: %s — повтор через 5 с", res.get("description"))
                time.sleep(5)
            continue
        for upd in res["result"]:
            offset = upd["update_id"] + 1
            pool.submit(handle_update, upd)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        log.info("Бот остановлен.")
