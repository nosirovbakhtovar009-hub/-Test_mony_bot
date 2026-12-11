#!/usr/bin/env python3
"""
Signal Bot — Telegram-бот технического анализа для Bybit, Pocket Option и FxPro.

Откуда берутся цены (ключи не нужны):
  • Крипто (BTCUSDT, ETHUSDT ...) — публичный API Bybit.
  • Форекс (EURUSD, GBPUSD ...)   — котировки Yahoo Finance.
  • FxPro / MetaTrader 5 (золото, серебро, нефть, индексы США + форекс) — котировки Yahoo Finance: золото и серебро
    спот, нефть и индексы фьючерсы. У FxPro открытого API цен нет, а библиотека MetaTrader5 работает только на Windows.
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
from bisect import bisect_right
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from html import escape, unescape
from urllib.parse import quote

import requests

BASE_DIR = os.path.dirname(os.path.abspath(__file__))

try:
    import chart          # рисует график сигнала (файл chart.py рядом с main.py)
except ImportError:
    chart = None          # без chart.py бот работает как раньше — только текстом

try:
    import journal        # журнал сигналов и проверка их результатов (файл journal.py рядом с main.py)
except ImportError:
    journal = None        # без journal.py бот работает как раньше, просто без журнала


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
ADX_MIN = env_num("ADX_MIN", 20, float)                 # ниже этого ADX рынок «боковик», сигналов нет (0 — фильтр выключен)
MTF_FILTER = env_num("MTF_FILTER", 1)                   # 1 — сигнал должен совпадать с трендом старшего таймфрейма
CHART = env_num("CHART", 1)                             # 1 — присылать к сигналу картинку-график, 0 — только текст
AUTO_REQUIRE_EDGE = env_num("AUTO_REQUIRE_EDGE", 1)     # 1 — не присылать авто-сигналы по парам, где история в минусе
FXPRO_AUTO = env_num("FXPRO_AUTO", 1)                   # 1 — в авто-сигналы и скан входят инструменты FxPro (золото, нефть, индексы)
MIN_TRADES = 30                                         # меньше сделок на истории — вывод о точности не делаем

CRYPTO_PAIRS = ["BTCUSDT", "ETHUSDT", "SOLUSDT", "XRPUSDT", "BNBUSDT", "DOGEUSDT", "TONUSDT", "LTCUSDT"]
FOREX_PAIRS = ["EURUSD", "GBPUSD", "USDJPY", "AUDUSD", "USDCAD", "USDCHF", "EURJPY", "GBPJPY", "EURGBP", "NZDUSD"]

# CFD FxPro / MetaTrader 5, которых нет среди форекс-пар: имя в боте → тикеры Yahoo (первый основной, второй запасной,
# если по основному нет данных). Форекс-пары FxPro — те же, что в FOREX_PAIRS.
# Котировки Yahoo ≠ котировки FxPro: у золота и серебра — спот (запас — фьючерс), у нефти и индексов — фьючерсы.
# Поэтому в сигнале по этим инструментам рядом с ценой стоят расстояния до стопа и тейков: их можно отложить от
# своей цены входа в MT5.
FXPRO_ASSETS = {
    "XAUUSD": {"tickers": ["XAUUSD=X", "GC=F"], "name": "Золото"},
    "XAGUSD": {"tickers": ["XAGUSD=X", "SI=F"], "name": "Серебро"},
    "WTI":    {"tickers": ["CL=F"], "name": "Нефть WTI"},
    "BRENT":  {"tickers": ["BZ=F"], "name": "Нефть Brent"},
    "US500":  {"tickers": ["ES=F"], "name": "S&P 500"},
    "US100":  {"tickers": ["NQ=F"], "name": "Nasdaq 100"},
    "US30":   {"tickers": ["YM=F"], "name": "Dow Jones"},
}
FXPRO_ALIASES = {
    "GOLD": "XAUUSD", "XAU": "XAUUSD", "SILVER": "XAGUSD", "XAG": "XAGUSD",
    "OIL": "WTI", "USOIL": "WTI", "CRUDE": "WTI", "WTIUSD": "WTI", "UKOIL": "BRENT", "BRENTUSD": "BRENT",
    "SPX": "US500", "SP500": "US500", "SPX500": "US500", "SPX500USD": "US500",
    "NAS100": "US100", "NASDAQ": "US100", "USTEC": "US100", "NDX": "US100", "NAS": "US100",
    "DOW": "US30", "DJI": "US30", "DOW30": "US30", "DJ30": "US30",
    "ЗОЛОТО": "XAUUSD", "СЕРЕБРО": "XAGUSD", "НЕФТЬ": "WTI", "БРЕНТ": "BRENT",
}
FXPRO_ALIASES.update({name: name for name in FXPRO_ASSETS})
FXPRO_MENU = list(FXPRO_ASSETS) + FOREX_PAIRS    # кнопки в меню «FxPro · MT5»: сначала золото/нефть/индексы, потом форекс

SL_ATR, TP1_ATR, TP2_ATR = 1.5, 1.5, 3.0         # стоп и тейки в ATR (для Bybit, FxPro и форекса)
LEVELS_HOLD = 24                                  # в истории по стопу/тейку сделка живёт не дольше стольких свечей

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
HTF_MAP = {"1": 15, "5": 60, "15": 60, "30": 120, "60": 240}   # таймфрейм → старший таймфрейм для подтверждения, минут
YAHOO_TF = {"1": ("1m", "5d"), "5": ("5m", "1mo"), "15": ("15m", "1mo"), "30": ("30m", "1mo"), "60": ("60m", "3mo")}
MAX_CANDLES = 1000
CACHE_SEC = 20

SUBSCRIBERS_FILE = os.path.join(BASE_DIR, "subscribers.json")
JOURNAL_FILE = os.path.join(BASE_DIR, "journal.json")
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


def get_candles(symbol, source, tf):
    """Свечи с кэшем на 20 секунд, чтобы не дёргать биржу при каждом нажатии."""
    key = (symbol, tf)
    with _cache_lock:
        hit = _cache.get(key)
        if hit and time.time() - hit[0] < CACHE_SEC:
            return hit[1]
    data = fetch_bybit(symbol, tf) if source == "bybit" else fetch_yahoo(symbol, tf)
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


class NoData(DataError):
    """Источник не знает такого тикера или вернул слишком мало свечей: можно попробовать запасной тикер."""


def yahoo_tickers(symbol):
    """Тикеры Yahoo по порядку: форекс-пара EURUSD → [EURUSD=X], инструмент FxPro (XAUUSD, US500 ...) → из FXPRO_ASSETS."""
    asset = FXPRO_ASSETS.get(symbol)
    return list(asset["tickers"]) if asset else [f"{symbol}=X"]


def fetch_yahoo(symbol, tf):
    err = None
    for ticker in yahoo_tickers(symbol):
        try:
            return fetch_yahoo_ticker(symbol, ticker, tf)
        except NoData as e:    # нет данных по этому тикеру — пробуем запасной; сетевые ошибки сразу наружу
            err = e
    raise err


def fetch_yahoo_ticker(symbol, ticker, tf):
    interval, rng = YAHOO_TF[tf]
    try:
        r = requests.get(
            f"https://query1.finance.yahoo.com/v8/finance/chart/{quote(ticker, safe='=')}",
            params={"interval": interval, "range": rng}, headers=UA, timeout=15,
        )
    except requests.RequestException as e:
        raise DataError(f"Нет связи с источником котировок форекс и FxPro ({e.__class__.__name__}).")
    if r.status_code == 429:
        raise DataError("Источник котировок форекс и FxPro временно ограничил запросы. Попробуйте через минуту.")
    try:
        data = r.json()
    except ValueError:
        raise DataError(f"Источник котировок форекс и FxPro ответил кодом {r.status_code}. Попробуйте позже.")
    chart = data.get("chart") or {}
    if chart.get("error") or not chart.get("result"):
        raise NoData(f"Нет данных по паре {symbol}.")
    res = chart["result"][0]
    q = ((res.get("indicators") or {}).get("quote") or [{}])[0]
    rows = [
        row for row in zip(res.get("timestamp") or [], q.get("open") or [], q.get("high") or [],
                           q.get("low") or [], q.get("close") or [])
        if None not in row
    ]
    if len(rows) < 80:
        raise NoData(f"Слишком мало данных по {symbol} для анализа.")
    last_price = (res.get("meta") or {}).get("regularMarketPrice") or rows[-1][4]
    # Берём только ЗАКРЫТЫЕ свечи: время открытия + длина свечи уже в прошлом. Yahoo иногда добавляет в конец
    # лишнюю строку с текущей ценой, поэтому «отбросить одну последнюю» недостаточно.
    size, now = int(tf) * 60, time.time()
    rows = [row for row in rows if row[0] + size <= now][-MAX_CANDLES:]
    if len(rows) < 80:
        raise NoData(f"Слишком мало закрытых свечей по {symbol} для анализа.")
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
    """ADX по Уайлдеру: сила тренда от 0 до 100 (ниже ~20 — боковик, выше ~25 — есть тренд)."""
    m = len(c)
    out = [None] * m
    if m < 2 * n + 1:
        return out
    tr, pdm, mdm = [0.0] * m, [0.0] * m, [0.0] * m
    for i in range(1, m):
        up, dn = h[i] - h[i - 1], l[i - 1] - l[i]
        pdm[i] = up if up > dn and up > 0 else 0.0
        mdm[i] = dn if dn > up and dn > 0 else 0.0
        tr[i] = max(h[i] - l[i], abs(h[i] - c[i - 1]), abs(l[i] - c[i - 1]))

    def dx(s_tr, s_p, s_m):
        if s_tr == 0:
            return 0.0
        pdi, mdi = 100 * s_p / s_tr, 100 * s_m / s_tr
        total = pdi + mdi
        return 0.0 if total == 0 else 100 * abs(pdi - mdi) / total

    s_tr, s_p, s_m = sum(tr[1:n + 1]), sum(pdm[1:n + 1]), sum(mdm[1:n + 1])
    dxs = [None] * m
    dxs[n] = dx(s_tr, s_p, s_m)
    for i in range(n + 1, m):
        s_tr += tr[i] - s_tr / n
        s_p += pdm[i] - s_p / n
        s_m += mdm[i] - s_m / n
        dxs[i] = dx(s_tr, s_p, s_m)
    prev = sum(dxs[n:2 * n]) / n
    out[2 * n - 1] = prev
    for i in range(2 * n, m):
        prev = (prev * (n - 1) + dxs[i]) / n
        out[i] = prev
    return out


def resample(cd, htf_min):
    """Склеивает свечи в более крупные. Возвращает номера корзин и свечи [open, high, low, close].
    Первая корзина отбрасывается: данные начинаются где-то посередине, и она неполная."""
    size = htf_min * 60
    buckets, order = {}, []
    for t, o, hi, lo, cl in zip(cd["t"], cd["o"], cd["h"], cd["l"], cd["c"]):
        b = t // size
        if b not in buckets:
            buckets[b] = [o, hi, lo, cl]
            order.append(b)
        else:
            x = buckets[b]
            x[1], x[2], x[3] = max(x[1], hi), min(x[2], lo), cl
    order = order[1:]
    return order, [buckets[b] for b in order]


def htf_trend(cd, tf):
    """Для каждой свечи — тренд старшего таймфрейма: +1 вверх, −1 вниз, 0 нет тренда, None мало данных.
    Берутся только уже ЗАКРЫТЫЕ старшие свечи, поэтому «заглядывания в будущее» нет."""
    htf = HTF_MAP[tf]
    keys, rows = resample(cd, htf)
    out = [None] * len(cd["t"])
    if not rows:
        return out
    c = [r[3] for r in rows]
    e9, e21 = ema(c, 9), ema(c, 21)
    trend = []
    for j in range(len(rows)):
        if e21[j] is None:
            trend.append(None)
        elif e9[j] > e21[j] and c[j] > e21[j]:
            trend.append(1)
        elif e9[j] < e21[j] and c[j] < e21[j]:
            trend.append(-1)
        else:
            trend.append(0)
    size, tf_sec = htf * 60, int(tf) * 60
    for i, t in enumerate(cd["t"]):
        j = bisect_right(keys, (t + tf_sec) // size - 1) - 1   # последняя закрытая к моменту закрытия свечи i
        out[i] = trend[j] if j >= 0 else None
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

    return {"score": sum(x[1] for x in votes), "votes": votes, "atr": ind["atr"][i]}


def direction(score):
    if score >= MIN_SCORE:
        return "BUY"
    if score <= -MIN_SCORE:
        return "SELL"
    return "WAIT"


def check_filters(ind, i, d, tf):
    """Фильтры точности. Возвращает (пропустить?, причина отказа).
    1) ADX: в боковике индикаторы тренда дают много ложных сигналов.
    2) Старший таймфрейм: не торгуем против его тренда."""
    if d == "WAIT":
        return True, ""
    if ADX_MIN > 0:
        a = ind["adx"][i]
        if a is None:
            return False, "мало данных для ADX"
        if a < ADX_MIN:
            return False, f"боковик (ADX {a:.0f} < {ADX_MIN:.0f})"
    if MTF_FILTER:
        t = ind["htf"][i]
        name = TF_LABEL.get(str(HTF_MAP[tf]), f"{HTF_MAP[tf] // 60}ч")
        if t is None:
            return False, "мало данных старшего таймфрейма"
        if t != (1 if d == "BUY" else -1):
            if t == 0:
                return False, f"старший таймфрейм ({name}) без чёткого тренда"
            return False, f"старший таймфрейм ({name}) идёт {'вверх' if t > 0 else 'вниз'} — против сигнала"
    return True, ""


def analyze(symbol, source, tf):
    cd = get_candles(symbol, source, tf)
    ind = compute(cd)
    ind["htf"] = htf_trend(cd, tf)
    last = len(cd["c"]) - 1
    ev = evaluate(ind, last)
    if ev is None:
        raise DataError("Недостаточно данных для расчёта индикаторов.")
    raw = direction(ev["score"])
    ok, why = check_filters(ind, last, raw, tf)
    closed_at = cd["t"][-1] + int(tf) * 60
    # Закрытый рынок: последняя свеча давно в прошлом. У фьючерсов Yahoo бывает запаздывание, поэтому порог у FxPro шире.
    stale = source != "bybit" and time.time() - closed_at > max(3 * int(tf) * 60, (30 if source == "fxpro" else 15) * 60)
    res = {"symbol": symbol, "source": source, "tf": tf, "cd": cd, "ind": ind, "ev": ev,
           "raw_dir": raw, "dir": raw if ok else "WAIT", "blocked": "" if ok else why,
           "closed_at": closed_at, "stale": stale}
    if res["dir"] != "WAIT":
        if source == "fxpro":   # торговля по стопу и тейку, а не по экспирации — историю считаем так же
            res["edge"] = edge(backtest_levels(res), be=100 / (1 + TP1_ATR / SL_ATR), kind="levels")
        else:
            res["edge"] = edge(backtest(res))
    return res


def backtest(res, expiry=EXPIRY_CANDLES, filtered=True):
    """Прогоняет те же правила по истории: куда ушла цена через `expiry` свечей после сигнала.
    Сделки не накладываются друг на друга: пока идёт сделка, новые сигналы не берутся.
    Иначе одна и та же ситуация считалась бы несколько раз подряд и точность выглядела бы выше, чем есть."""
    ind, c, tf = res["ind"], res["cd"]["c"], res["tf"]
    wins = losses = ties = 0
    i, end = 1, len(c) - expiry
    while i < end:
        ev = evaluate(ind, i)
        d = direction(ev["score"]) if ev else "WAIT"
        if d != "WAIT" and filtered and not check_filters(ind, i, d, tf)[0]:
            d = "WAIT"
        if d == "WAIT":
            i += 1
            continue
        diff = c[i + expiry] - c[i]
        if diff == 0:
            ties += 1
        elif (diff > 0) == (d == "BUY"):
            wins += 1
        else:
            losses += 1
        i += expiry
    return wins, losses, ties


def backtest_levels(res, filtered=True, hold=LEVELS_HOLD):
    """История для торговли по стопу и тейку (FxPro / MT5): вход по закрытию сигнальной свечи, стоп SL_ATR·ATR,
    тейк 1 TP1_ATR·ATR. Что сработало первым — то и итог. Если в одной свече задеты и стоп, и тейк, считаем
    убыток (худший случай). Не дошла ни до стопа, ни до тейка за `hold` свечей — «ничья». Сделки не накладываются;
    сделку, которая ещё не закончилась к концу данных, не считаем. Спред и комиссия не учтены."""
    ind, cd, tf = res["ind"], res["cd"], res["tf"]
    c, hi, lo = cd["c"], cd["h"], cd["l"]
    wins = losses = ties = 0
    n, i = len(c), 1
    while i < n - 1:
        ev = evaluate(ind, i)
        d = direction(ev["score"]) if ev else "WAIT"
        if d != "WAIT" and filtered and not check_filters(ind, i, d, tf)[0]:
            d = "WAIT"
        if d == "WAIT":
            i += 1
            continue
        sgn, a = (1 if d == "BUY" else -1), ev["atr"]
        stop, take = c[i] - sgn * SL_ATR * a, c[i] + sgn * TP1_ATR * a
        last = min(n - 1, i + hold)
        outcome, j = None, i + 1
        while j <= last:
            if (lo[j] <= stop) if sgn > 0 else (hi[j] >= stop):    # стоп (в спорной свече он важнее)
                outcome = "loss"
                break
            if (hi[j] >= take) if sgn > 0 else (lo[j] <= take):
                outcome = "win"
                break
            j += 1
        if outcome is None:
            if last < i + hold:    # данные кончились раньше, чем сделка закрылась — не считаем
                break
            outcome = "tie"
        wins += outcome == "win"
        losses += outcome == "loss"
        ties += outcome == "tie"
        i = min(j, last) + 1
    return wins, losses, ties


def wilson(wins, n, z=1.96):
    """95%-й доверительный интервал для доли побед (нижняя и верхняя граница, в %)."""
    if n == 0:
        return 0.0, 100.0
    p, k = wins / n, 1 + z * z / n
    centre = (p + z * z / (2 * n)) / k
    half = z * ((p * (1 - p) / n + z * z / (4 * n * n)) ** 0.5) / k
    return max(0.0, centre - half) * 100, min(1.0, centre + half) * 100


def edge(bt, be=None, kind="expiry"):
    """Оценка истории: хватает ли побед, чтобы быть выше безубытка, и можно ли в этом быть уверенным.
    be — безубыток в %, по умолчанию из выплаты Pocket Option; для стопа и тейка передаётся свой."""
    wins, losses, _ = bt
    n = wins + losses
    if be is None:
        be = 100 / (1 + PAYOUT / 100)
    rate = wins / n * 100 if n else 0.0
    lo, hi = wilson(wins, n)
    if n < MIN_TRADES:
        verdict = "few"        # мало сделок — вывод был бы случайным
    elif lo > be:
        verdict = "good"       # даже в худшем случае выше безубытка
    elif hi < be:
        verdict = "bad"        # даже в лучшем случае ниже безубытка
    else:
        verdict = "unclear"    # в пределах случайности
    # skip — только при доказанном минусе (≥30 сделок и даже верхняя граница интервала ниже безубытка).
    # Просто «процент ниже безубытка» на малой выборке — это шум, по нему сигналы не отсекаем.
    return {"n": n, "wins": wins, "rate": rate, "lo": lo, "hi": hi, "be": be, "verdict": verdict,
            "skip": verdict == "bad", "kind": kind}


# ═════════════════════════ ТЕКСТЫ ═════════════════════════

def resolve_symbol(raw):
    """'btc', 'BTC/USD', 'eur/usd', 'EURUSD' → (символ, источник). OTC → ('OTC', None)."""
    s = raw.upper().replace("/", "").replace("-", "").replace("_", "").strip()
    if "OTC" in s:
        return "OTC", None
    if s in FXPRO_ALIASES:
        return FXPRO_ALIASES[s], "fxpro"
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


EDGE_TEXT = {
    "good": "✅ статистически выше безубытка",
    "unclear": "➖ выше/ниже безубытка не доказано — в пределах случайности",
    "bad": "❌ статистически ниже безубытка",
    "few": "⚠️ мало сделок, вывод о точности делать рано",
}


def edge_line(e):
    """Одна строка про то, как эти же правила сработали на истории именно этой пары."""
    if e["n"] == 0:
        return "📊 История: по этой паре сделок по правилам не было — проверить точность нельзя."
    if e["n"] < 10:
        return f"📊 История этой пары: сделок по правилам всего {e['n']} — для оценки точности это слишком мало."
    if e.get("kind") == "levels":
        return (f"📊 История: {e['rate']:.0f}% сделок дошли до тейка 1 раньше стопа, всего {e['n']} "
                f"(доверит. интервал {e['lo']:.0f}–{e['hi']:.0f}%, безубыток {e['be']:.0f}% без учёта спреда) — "
                f"{EDGE_TEXT[e['verdict']]}")
    return (f"📊 История этой пары: {e['rate']:.0f}% побед на {e['n']} сделках "
            f"(доверит. интервал {e['lo']:.0f}–{e['hi']:.0f}%, безубыток {e['be']:.0f}%) — {EDGE_TEXT[e['verdict']]}")


def trade_levels(res):
    """Стоп-лосс и тейки по ATR для сигнала: Bybit, форекс-пары (для MT5) и инструменты FxPro. «Ждать» и закрытый рынок — None."""
    if res["dir"] == "WAIT" or res.get("stale"):
        return None
    price, a = res["cd"]["last"], res["ev"]["atr"]
    sgn = 1 if res["dir"] == "BUY" else -1
    return {"sl": price - sgn * SL_ATR * a, "tp1": price + sgn * TP1_ATR * a, "tp2": price + sgn * TP2_ATR * a}


def fmt_dist(x):
    """Расстояние до уровня со знаком: +3.20, −0.0015."""
    a = abs(x)
    s = f"{a:,.1f}".replace(",", " ") if a >= 100 else (f"{a:.2f}" if a >= 1 else f"{a:.4f}")
    return ("+" if x >= 0 else "−") + s


def format_signal(res):
    sym, tf, ev, d = res["symbol"], res["tf"], res["ev"], res["dir"]
    fxpro = res["source"] == "fxpro"
    src = {"bybit": "Bybit", "fxpro": "FxPro · MT5"}.get(res["source"], "Форекс")
    asset = FXPRO_ASSETS.get(sym, {}).get("name")
    lines = [f"{DIR_ICON[d]} <b>{sym}</b>" + (f" ({asset})" if asset else "") + f" · {TF_LABEL[tf]} · {src}"]

    if res["stale"] and fxpro:
        lines += [
            "", "⏸ <b>Рынок сейчас закрыт</b> (выходные или перерыв в торгах).",
            f"Последняя свеча: {fmt_time(res['closed_at'])}",
            "", "Пока рынок закрыт, можно проверить стратегию на истории — кнопка ниже.",
        ]
        return "\n".join(lines)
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
    if d == "WAIT" and res.get("blocked"):
        side = "покупку" if res["raw_dir"] == "BUY" else "продажу"
        lines += [f"Сигнал: <b>ждать</b> — индикаторы дают {side} ({ev['score']:+d} из 6), но сработал фильтр",
                  f"🚫 {escape(res['blocked'])}",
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
        lv = trade_levels(res)
        if lv and res["source"] != "yahoo":      # у форекс-пар уровни идут одной строкой в блоке MT5 ниже
            dist = (lambda k: f"  ({fmt_dist(lv[k] - price)})") if fxpro else (lambda k: "")
            lines += [
                f"🛑 Стоп-лосс: {fmt_price(lv['sl'])}{dist('sl')}",
                f"🎯 Тейк 1: {fmt_price(lv['tp1'])}{dist('tp1')}",
                f"🎯 Тейк 2: {fmt_price(lv['tp2'])}{dist('tp2')}",
            ]
        if fxpro:
            lines += ["", f"📱 FxPro · MetaTrader 5 ({sym}): <b>{'BUY' if buy else 'SELL'}</b> по рынку",
                      "<i>Цена здесь с Yahoo и может отличаться от вашей в MT5: отложите стоп и тейки "
                      "на тех же расстояниях (в скобках) от своей цены входа.</i>"]
        else:
            po_name = f"{sym[:-4]}/USD" if res["source"] == "bybit" else f"{sym[:3]}/{sym[3:]}"
            lines += ["", f"📱 Pocket Option ({po_name}): <b>{'ВВЕРХ ⬆️' if buy else 'ВНИЗ ⬇️'}</b>, "
                          f"экспирация {int(tf) * EXPIRY_CANDLES} мин"]
        if lv and res["source"] == "yahoo":
            lines += [f"📈 FxPro · MT5 ({sym}): <b>{'BUY' if buy else 'SELL'}</b> · SL {fmt_price(lv['sl'])} · "
                      f"TP1 {fmt_price(lv['tp1'])} · TP2 {fmt_price(lv['tp2'])}"]
        if res.get("edge"):
            lines += ["", edge_line(res["edge"])]

    lines += ["", "<b>Индикаторы</b>"]
    lines += [f"{VOTE_ICON[v]} {name}: {text}" for name, v, text in ev["votes"]]
    lines += ["", f"🕒 Свеча закрыта: {fmt_time(res['closed_at'])}",
              "<i>Это не финансовый совет. Сначала проверяйте на демо-счёте.</i>"]
    return "\n".join(lines)


def backtest_block(title, bt):
    wins, losses, ties = bt
    if wins + losses == 0:
        return [f"<b>{title}</b>", "Сделок не было."]
    rate = wins / (wins + losses) * 100
    profit = wins * PAYOUT / 100 - losses
    return [f"<b>{title}</b>",
            f"Сделок: {wins + losses + ties} (✅ {wins} · ❌ {losses} · ➖ {ties})",
            f"Побед: <b>{rate:.1f}%</b> · итог при ставке 1$: <b>{profit:+.2f}$</b>"]


def backtest_block_levels(title, bt):
    wins, losses, ties = bt
    if wins + losses + ties == 0:
        return [f"<b>{title}</b>", "Сделок не было."]
    rate = f"{wins / (wins + losses) * 100:.1f}%" if wins + losses else "—"
    return [f"<b>{title}</b>",
            f"Сделок: {wins + losses + ties} (✅ тейк {wins} · ❌ стоп {losses} · ➖ ни то ни другое {ties})",
            f"Дошли до тейка раньше стопа: <b>{rate}</b> · итог: <b>{wins - losses:+d} R</b> "
            f"(1 R = размер стопа)"]


def format_backtest_levels(res):
    """Проверка на истории для FxPro / MT5: торговля по стопу и тейку 1, а не по экспирации."""
    sym, tf, c = res["symbol"], res["tf"], res["cd"]["c"]
    raw, flt = backtest_levels(res, filtered=False), backtest_levels(res, filtered=True)
    e = edge(flt, be=100 / (1 + TP1_ATR / SL_ATR), kind="levels")
    hours = len(c) * int(tf) / 60
    period = f"{hours:.0f} ч" if hours < 48 else f"{hours / 24:.0f} дн"
    on = [name for name, active in (("ADX", ADX_MIN > 0), ("старший ТФ", MTF_FILTER)) if active]
    lines = [
        f"📈 <b>Проверка на истории · {sym} · {TF_LABEL[tf]} · FxPro / MT5</b>",
        f"Период: последние {period} ({len(c)} свечей)",
        f"Правило: сигнал при силе ≥ {MIN_SCORE}/6, вход по закрытию свечи, стоп и тейк 1 — по {SL_ATR:g} ATR. "
        f"Что сработало первым, то и итог (если в одной свече оба — считаем стоп). "
        f"Сделка живёт до {LEVELS_HOLD} свечей. Сделки не накладываются друг на друга.", "",
        *backtest_block_levels("Без фильтров", raw), "",
        *backtest_block_levels("С фильтрами (" + ", ".join(on) + ")" if on else "С фильтрами (выключены)", flt), "",
        f"Для безубытка при стопе = тейку нужно {e['be']:.0f}% побед; спред и комиссию FxPro это не учитывает, "
        f"так что нужно чуть больше.",
    ]
    if e["n"]:
        lines.append(f"С учётом малого числа сделок реальная точность лежит где-то между {e['lo']:.0f}% и {e['hi']:.0f}%.")
    lines += ["", f"Вывод: {EDGE_TEXT[e['verdict']]}."]
    if e["verdict"] == "bad":
        lines.append("👎 На этом инструменте и таймфрейме правила не оправдываются — лучше не торговать."
                     + (" Авто-сигналы по нему бот не присылает." if AUTO_REQUIRE_EDGE else ""))
    elif e["n"] >= 10 and e["rate"] < e["be"]:
        lines.append("⚠️ На этом отрезке результат ниже безубытка, но сделок мало — это ещё не окончательный вывод.")
    lines += ["", "<i>Прошлые результаты не гарантируют будущих. Бот видит около 1000 последних свечей, "
                  "поэтому сделок часто мало: чем их меньше, тем сильнее разброс.</i>"]
    return "\n".join(lines)


def format_backtest(res):
    if res["source"] == "fxpro":
        return format_backtest_levels(res)
    sym, tf, c = res["symbol"], res["tf"], res["cd"]["c"]
    raw, flt = backtest(res, filtered=False), backtest(res, filtered=True)
    e = edge(flt)
    hours = len(c) * int(tf) / 60
    period = f"{hours:.0f} ч" if hours < 48 else f"{hours / 24:.0f} дн"
    on = [name for name, active in (("ADX", ADX_MIN > 0), ("старший ТФ", MTF_FILTER)) if active]
    lines = [
        f"📈 <b>Проверка на истории · {sym} · {TF_LABEL[tf]}</b>",
        f"Период: последние {period} ({len(c)} свечей)",
        f"Правило: сигнал при силе ≥ {MIN_SCORE}/6, итог через {EXPIRY_CANDLES} свечи "
        f"({int(tf) * EXPIRY_CANDLES} мин). Сделки не накладываются друг на друга.", "",
        *backtest_block("Без фильтров", raw), "",
        *backtest_block("С фильтрами (" + ", ".join(on) + ")" if on else "С фильтрами (выключены)", flt), "",
        f"Для безубытка при выплате {PAYOUT:.0f}% нужно {e['be']:.1f}% побед.",
    ]
    if e["n"]:
        lines.append(f"С учётом малого числа сделок реальная точность лежит где-то между {e['lo']:.0f}% и {e['hi']:.0f}%.")
    lines += ["", f"Вывод: {EDGE_TEXT[e['verdict']]}."]
    if e["verdict"] == "bad":
        lines.append("👎 На этой паре и таймфрейме правила не оправдываются — лучше не торговать."
                     + (" Авто-сигналы по этой паре бот не присылает." if AUTO_REQUIRE_EDGE else ""))
    elif e["n"] >= 10 and e["rate"] < e["be"]:
        lines.append("⚠️ На этом отрезке результат ниже безубытка, но сделок мало — это ещё не окончательный вывод.")
    lines += ["", "<i>Прошлые результаты не гарантируют будущих. Бот видит около 1000 последних свечей, "
                  "поэтому сделок часто мало: чем их меньше, тем сильнее разброс.</i>"]
    return "\n".join(lines)


def format_scan(results, tf):
    ok = sorted((r for r in results if "error" not in r and not r["stale"]),
                key=lambda r: (r["dir"] == "WAIT", -abs(r["ev"]["score"])))   # сначала реальные сигналы
    closed = [r for r in results if "error" not in r and r["stale"]]
    errors = [r for r in results if "error" in r]
    lines = [f"🔍 <b>Скан рынка · {TF_LABEL[tf]}</b>", ""]
    for r in ok:
        s, d = r["ev"]["score"], r["dir"]
        if d == "BUY":
            lines.append(f"🟢 <b>{r['symbol']}</b> — покупка / вверх, сила {abs(s)}/6")
        elif d == "SELL":
            lines.append(f"🔴 <b>{r['symbol']}</b> — продажа / вниз, сила {abs(s)}/6")
        elif r["blocked"]:
            lines.append(f"🚫 {r['symbol']} — отфильтрован ({s:+d}): {escape(r['blocked'])}")
        else:
            lines.append(f"⚪ {r['symbol']} — ждать ({s:+d})")
    if not ok:
        lines.append("Нет данных для анализа.")
    closed_fx = [r for r in closed if r["source"] != "fxpro"]
    closed_fp = [r for r in closed if r["source"] == "fxpro"]
    if closed_fx:
        lines += ["", f"⏸ Форекс закрыт — {len(closed_fx)} пар пропущено (на Pocket Option сейчас только OTC)."]
    if closed_fp:
        lines += ["", "⏸ FxPro · MT5: рынок закрыт — " + ", ".join(r["symbol"] for r in closed_fp) + "."]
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
    f"Сигнал даётся, когда сила ≥ {MIN_SCORE} из 6.\n\n"
    "<b>Фильтры точности.</b> Сигнал не выдаётся, если рынок в боковике (низкий ADX) или идёт против "
    "тренда старшего таймфрейма. В каждом сигнале есть строка «История этой пары» — как те же правила "
    "сработали на последних свечах.\n\n"
    "<b>Как пользоваться</b>\n"
    "• Кнопки ниже или просто напишите пару: <code>BTCUSDT</code>, <code>EURUSD 1</code>, <code>eth 15</code>\n"
    "• /scan — найти самые сильные сигналы сейчас\n"
    "• /backtest EURUSD 1 — как эти правила сработали бы на истории\n"
    "• /auto — присылать сильные сигналы автоматически\n"
    "• /journal — реальные результаты присланных сигналов\n"
    "• Таймфреймы: 1, 5, 15, 30, 60 минут\n\n"
    "<b>Bybit</b> — вход, стоп-лосс и тейк-профиты (по ATR).\n"
    f"<b>Pocket Option</b> — направление ВВЕРХ/ВНИЗ и экспирация ({EXPIRY_CANDLES} свечи). "
    "Крипто-сигналы подходят и для пар BTC/USD, ETH/USD на Pocket Option.\n"
    "<b>FxPro · MetaTrader 5</b> — золото, серебро, нефть, индексы США и форекс: BUY/SELL, стоп-лосс и тейки "
    "(по ATR). Напишите <code>XAUUSD</code>, <code>золото</code>, <code>US500 15</code> или нажмите кнопку «FxPro». "
    "Цены берутся с Yahoo, в вашем MT5 они чуть другие — смотрите на расстояния до стопа и тейков.\n\n"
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
        [btn("🏦 FxPro · MetaTrader 5", "menu:fxpro")],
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


CAPTION_LIMIT = 1024   # столько символов Telegram разрешает в подписи к фото


def tg_photo(chat_id, png, caption, keyboard=None):
    data = {"chat_id": chat_id, "caption": caption, "parse_mode": "HTML"}
    if keyboard:
        data["reply_markup"] = json.dumps(keyboard)
    try:
        r = requests.post(API + "sendPhoto", data=data, files={"photo": ("signal.png", png, "image/png")}, timeout=45)
        return r.json()
    except (requests.RequestException, ValueError) as e:
        return {"ok": False, "description": f"нет связи с Telegram ({e.__class__.__name__})"}


def make_chart(res):
    """PNG-график к сигналу или None (картинки выключены, форекс закрыт, не получилось нарисовать)."""
    if not CHART or chart is None or res.get("stale"):
        return None
    try:
        expiry = None if res["source"] == "fxpro" else EXPIRY_CANDLES   # у FxPro экспирации нет
        return chart.render(res, fmt_price, TZ_OFFSET, expiry, trade_levels(res))
    except Exception:
        log.exception("Не удалось нарисовать график %s", res.get("symbol"))
        return None


def send_signal(chat_id, res, keyboard, prefix=""):
    """Отправляет сигнал: график с подписью и кнопками. Если картинки нет или не ушла — обычным текстом,
    так что сигнал не теряется. Возвращает ответ Telegram на последнюю отправку."""
    text = prefix + format_signal(res)
    png = make_chart(res)
    if png is None:
        return send(chat_id, text, keyboard)
    plain = unescape(re.sub(r"<[^>]*>", "", text))
    if len(plain) <= CAPTION_LIMIT:
        out = tg_photo(chat_id, png, text, keyboard)
    else:  # подпись не влезает: на картинке заголовок, подробности — следующим сообщением с кнопками
        head, _, rest = text.partition("\n\n")
        out = tg_photo(chat_id, png, head)
        if out.get("ok"):
            return send(chat_id, rest, keyboard)
    if out.get("ok") or out.get("error_code") == 403:
        return out
    log.warning("Картинку отправить не удалось (%s), шлю текстом", out.get("description"))
    return send(chat_id, text, keyboard)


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


JOURNAL = journal.Journal(JOURNAL_FILE, get_candles) if journal else None


def journal_add(res, kind):
    """Записывает присланный сигнал в журнал (только настоящие сигналы, не «ждать» и не закрытый рынок)."""
    # FxPro торгуется по стопу и тейку, а журнал проверяет итог через экспирацию — для них он дал бы чужие цифры
    if JOURNAL is None or res.get("stale") or res["dir"] == "WAIT" or res["source"] == "fxpro":
        return
    try:
        JOURNAL.add(res, kind, EXPIRY_CANDLES)
    except Exception:
        log.exception("Не удалось записать сигнал в журнал")


def journal_loop():
    """Раз в минуту проверяет сигналы, у которых прошла экспирация, и записывает результат."""
    while True:
        try:
            n = JOURNAL.settle()
            if n:
                log.info("Журнал: проверено результатов: %d", n)
        except Exception:
            log.exception("Ошибка проверки журнала")
        time.sleep(60)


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
    if FXPRO_AUTO:
        pairs += [(s, "fxpro") for s in FXPRO_ASSETS]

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


LAST_CYCLE = {}   # итоги последней проверки рынка для авто-сигналов — показывает команда /status


def auto_cycle(sent_state, subs):
    """Одна проверка рынка для авто-сигналов. Возвращает статистику: почему сигналов нет или сколько отправлено."""
    allres = scan(AUTO_TF)
    errors = [r for r in allres if "error" in r]
    good = [r for r in allres if "error" not in r]
    closed = [r for r in good if r["stale"]]
    results = [r for r in good if not r["stale"]]
    st = {"time": time.time(), "pairs": len(allres), "errors": len(errors), "closed": len(closed),
          "raw": sum(1 for r in results if r["raw_dir"] != "WAIT"),     # сигналы до фильтров
          "live": sum(1 for r in results if r["dir"] != "WAIT"),        # после фильтров
          "sent": 0, "repeat": 0, "skipped_edge": 0,
          "error_text": "; ".join(sorted({r["error"] for r in errors}))[:300]}
    for chat in subs:
        state = sent_state.setdefault(chat, {})
        for r in results:
            d, was = r["dir"], state.get(r["symbol"])
            if d == "WAIT":
                state[r["symbol"]] = d
                continue
            if d == was:
                st["repeat"] += 1   # этот же сигнал уже отправляли, пока он не пропадёт
                continue
            if AUTO_REQUIRE_EDGE and r.get("edge", {}).get("skip"):
                st["skipped_edge"] += 1   # история пары статистически в минусе; пользователю не отправляли
                state[r["symbol"]] = "WAIT"
                continue
            res = send_signal(chat, r, signal_keyboard(r["symbol"], AUTO_TF), prefix="🔔 <b>Авто-сигнал</b>\n")
            if res.get("error_code") == 403:  # пользователь заблокировал бота
                with _subs_lock:
                    SUBS.discard(chat)
                    save_subs()
                sent_state.pop(chat, None)
                break
            if res.get("ok"):
                state[r["symbol"]] = d   # запоминаем только доставленный сигнал: при сбое сети повторим в след. цикле
                st["sent"] += 1
                journal_add(r, "auto")
    return st


def auto_loop():
    sent_state = {}  # chat_id -> {symbol: последнее направление}, чтобы не повторять один и тот же сигнал
    while True:
        try:
            with _subs_lock:
                subs = list(SUBS)
            if subs:
                st = auto_cycle(sent_state, subs)
                LAST_CYCLE.clear()
                LAST_CYCLE.update(st)
                log.info("Авто: пар %d (ошибок %d, рынок закрыт %d) · сигналов до фильтров %d, после %d · "
                         "отправлено %d, уже были %d, отсеяно по истории %d",
                         st["pairs"], st["errors"], st["closed"], st["raw"], st["live"],
                         st["sent"], st["repeat"], st["skipped_edge"])
                if st["errors"]:
                    log.warning("Авто: не удалось получить данные: %s", st["error_text"])
            for chat in list(sent_state):
                if chat not in SUBS:
                    sent_state.pop(chat, None)
        except Exception:
            log.exception("Ошибка в авто-сигналах")
        _wake.wait(AUTO_INTERVAL_MIN * 60)
        _wake.clear()


def format_status(chat_id):
    on = chat_id in SUBS
    lines = [f"ℹ️ <b>Состояние бота</b>",
             f"Авто-сигналы: {'🔔 включены' if on else '🔕 выключены — включить: /auto'}",
             f"Фильтры: ADX ≥ {ADX_MIN:.0f}" + (" · старший таймфрейм" if MTF_FILTER else "")
             + f" · сила ≥ {MIN_SCORE}/6 · таймфрейм {TF_LABEL[AUTO_TF]}"]
    st = LAST_CYCLE
    if not st:
        lines.append("Проверок рынка ещё не было" + ("." if on else " (авто выключено)."))
        return "\n".join(lines)
    ago = int(time.time() - st["time"])
    lines += [
        "", f"<b>Последняя проверка</b> {ago // 60} мин {ago % 60} с назад:",
        f"• пар проверено: {st['pairs'] - st['errors']} из {st['pairs']}"
        + (f" (рынок закрыт: {st['closed']})" if st["closed"] else ""),
        f"• сигналов по индикаторам: {st['raw']}, после фильтров: {st['live']}",
        f"• отправлено: {st['sent']}, уже отправляли ранее: {st['repeat']}, отсеяно по истории: {st['skipped_edge']}",
    ]
    if st["errors"]:
        lines.append(f"⚠️ Нет данных по {st['errors']} парам: {escape(st['error_text'])}")
    if st["raw"] and not st["live"]:
        lines.append("Индикаторы дают сигналы, но фильтры (боковик / старший таймфрейм) их отсекают.")
    elif not st["raw"]:
        lines.append("Сильных сигналов по индикаторам сейчас нет — рынок без чёткого направления.")
    return "\n".join(lines)


def _tally(items):
    return tuple(sum(1 for e in items if e["result"] == r) for r in ("win", "loss", "tie"))


def _tally_line(title, items):
    w, l, t = _tally(items)
    if w + l + t == 0:
        return None
    pct = f"{w / (w + l) * 100:.0f}%" if w + l else "—"
    return f"• {title}: {pct} ({w}✅ {l}❌" + (f" {t}➖" if t else "") + ")"


def _mmss(sec):
    sec = int(sec)
    return f"{sec // 60} мин {sec % 60} с"


def format_journal():
    """Реальные результаты сигналов, которые бот присылал: общий итог, по рынкам, по силе, опоздание сигнала."""
    if JOURNAL is None:
        return "📒 Журнал недоступен: рядом с main.py нет файла journal.py."
    items = JOURNAL.snapshot()
    if not items:
        return ("📒 <b>Журнал сигналов</b>\nПока пуст. Бот записывает каждый присланный сигнал (авто и по запросу, "
                "кроме «ждать») и после экспирации сам проверяет, куда пошла цена. Загляните сюда через несколько часов.")
    done = [e for e in items if e["result"] in ("win", "loss", "tie")]
    pending = sum(1 for e in items if e["result"] is None)
    void = sum(1 for e in items if e["result"] == "void")
    head = f"Записано: {len(items)} · проверено: {len(done)} · ждут экспирации: {pending}"
    if void:
        head += f" · не удалось проверить: {void}"
    lines = ["📒 <b>Журнал сигналов</b>", head]

    w, l, t = _tally(done)
    if w + l:
        e = edge((w, l, t))
        profit = w * PAYOUT / 100 - l
        lines += ["",
                  f"<b>Итог:</b> {e['rate']:.1f}% побед из {w + l} сделок (ничьих: {t}); "
                  f"при ставке 1$ на каждый сигнал: <b>{profit:+.2f}$</b>",
                  f"С учётом числа сделок реальная точность лежит между {e['lo']:.0f}% и {e['hi']:.0f}%; "
                  f"для безубытка при выплате {PAYOUT:.0f}% нужно {e['be']:.1f}%.",
                  f"Вывод: {EDGE_TEXT[e['verdict']]}."]
    elif done:
        lines += ["", "Пока были только ничьи."]
    else:
        lines += ["", "Результатов пока нет: сигнал проверяется после экспирации."]

    markets = [x for x in (_tally_line("Крипто (Bybit)", [e for e in done if e["source"] == "bybit"]),
                           _tally_line("Форекс (Pocket Option)", [e for e in done if e["source"] != "bybit"])) if x]
    strengths = [x for x in (_tally_line(f"сила {s}/6", [e for e in done if e["score"] == s])
                             for s in sorted({e["score"] for e in done})) if x]
    if markets:
        lines += ["", "<b>По рынкам</b>"] + markets
    if strengths:
        lines += ["", "<b>По силе сигнала</b> (сильнее — точнее?)"] + strengths

    delays = [e["delay"] for e in items if e.get("delay") is not None]
    if delays:
        lines += ["", f"⏱ Сигнал приходит в среднем через {_mmss(sum(delays) / len(delays))} после закрытия свечи "
                      f"(максимум {_mmss(max(delays))}). Результат в журнале считается от закрытия свечи: "
                      "если вы входили позже, у вас он мог быть другим."]

    icon = {"win": "✅", "loss": "❌", "tie": "➖", "void": "⚪", None: "⏳"}
    lines += ["", "<b>Последние сигналы</b>"]
    for e in items[-5:][::-1]:
        when = datetime.fromtimestamp(e["sent_at"], TZ).strftime("%d.%m %H:%M")
        lines.append(f"{icon[e['result']]} {when} · {e['symbol']} {TF_LABEL.get(e['tf'], e['tf'])} · "
                     f"{'вверх' if e['dir'] == 'BUY' else 'вниз'} {e['score']}/6")
    lines += ["", "<i>Прошлые результаты не гарантируют будущих. Выводы можно делать от ~30 проверенных сделок.</i>"]
    return "\n".join(lines)


# ═════════════════════════ ОБРАБОТКА КОМАНД ═════════════════════════

def do_signal(chat_id, symbol, source, tf):
    typing(chat_id)
    try:
        res = analyze(symbol, source, tf)
    except DataError as e:
        send(chat_id, f"⚠️ {escape(str(e))}")
        return
    out = send_signal(chat_id, res, signal_keyboard(symbol, tf))
    if out.get("ok"):
        journal_add(res, "manual")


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
                      f"{len(CRYPTO_PAIRS) + len(FOREX_PAIRS) + (len(FXPRO_ASSETS) if FXPRO_AUTO else 0)} "
                      f"инструментов на таймфрейме {TF_LABEL[AUTO_TF]} "
                      f"и пишу, когда появляется сигнал силой ≥ {MIN_SCORE}/6, прошедший фильтры."
                      + (" Пары, где история статистически в минусе, пропускаю." if AUTO_REQUIRE_EDGE else "")
                      + "\nПочему нет сигналов: /status. Выключить: /auto")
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
        send(chat_id, f"Не знаю пару «{escape(args[0])}». Примеры: <code>BTCUSDT</code>, <code>EURUSD</code>, "
                      "<code>XAUUSD</code>. Список: /pairs")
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
             + "\n\n<b>Форекс (Pocket Option, FxPro · MT5, по будням):</b>\n" + ", ".join(FOREX_PAIRS)
             + "\n\n<b>FxPro · MT5 (по будням):</b>\n"
             + ", ".join(f"{s} ({a['name']})" for s, a in FXPRO_ASSETS.items())
             + "\n\nМожно написать и другую пару Bybit, например <code>AVAXUSDT</code>.", main_menu())
    elif cmd == "/scan":
        tf = TF_ALIASES.get(args[0].lower()) if args else DEFAULT_TF
        do_scan(chat_id, tf or DEFAULT_TF)
    elif cmd == "/auto":
        do_auto(chat_id)
    elif cmd == "/status":
        send(chat_id, format_status(chat_id), main_menu())
    elif cmd == "/journal":
        send(chat_id, format_journal(), main_menu())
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
    elif kind == "menu" and rest == "fxpro":
        note = ("\n\n⏸ Сейчас выходные: рынки закрыты. Сигналов не будет, но работает проверка на истории."
                if forex_weekend() else "")
        send(chat_id, "🏦 <b>FxPro · MetaTrader 5</b>\nВыберите инструмент. По золоту, серебру, нефти и индексам "
                      "бот даёт BUY/SELL, стоп-лосс и тейки; форекс-пары — то же плюс Pocket Option."
                      f"\n<i>Цены с Yahoo, у FxPro чуть другие.</i>{note}", pairs_keyboard(FXPRO_MENU))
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
        {"command": "status", "description": "Почему нет авто-сигналов: итоги проверки"},
        {"command": "journal", "description": "Журнал: реальные результаты сигналов"},
        {"command": "pairs", "description": "Список пар"},
    ])
    threading.Thread(target=auto_loop, daemon=True).start()
    if JOURNAL is not None:
        threading.Thread(target=journal_loop, daemon=True).start()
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
