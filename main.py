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
from bisect import bisect_right
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from html import escape, unescape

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

try:
    import trader         # автоторговля на Bybit (файл trader.py рядом с main.py)
except ImportError:
    trader = None         # без trader.py бот работает как раньше, просто без автоторговли

try:
    import paper          # виртуальный демо-счёт Pocket Option (файл paper.py рядом с main.py, нужен ещё journal.py)
except ImportError:
    paper = None          # без paper.py бот работает как раньше, просто без демо-счёта

try:
    import ai             # ИИ-разбор через Gemini или OpenAI (файл ai.py рядом с main.py)
except ImportError:
    ai = None             # без ai.py бот работает как раньше, просто без ИИ

try:
    import martin         # учебный мартингейл (только виртуальные деньги)
except ImportError:
    martin = None

try:
    import mtf            # картинка «все таймфреймы сразу»
except ImportError:
    mtf = None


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
MIN_SCORE_NORMAL = env_num("MIN_SCORE", 4)              # режим «Обычный»: минимальная сила сигнала (из 6)
ADX_MIN_NORMAL = env_num("ADX_MIN", 20, float)          # режим «Обычный»: ниже этого ADX сигналов нет (0 — фильтр выключен)
MIN_SCORE_STRONG = max(env_num("STRONG_MIN_SCORE", 5), MIN_SCORE_NORMAL)         # режим «Только сильные» (по умолчанию)
ADX_MIN_STRONG = max(env_num("STRONG_ADX_MIN", 25, float), ADX_MIN_NORMAL)
MIN_SCORE_MAX = 6                                       # режим «Максимум 6/6»: должны согласиться все 6 голосов
ADX_MIN_MAX = max(env_num("MAX_ADX_MIN", 25, float), ADX_MIN_STRONG)
ADX_MIN_CLEAN = max(env_num("CLEAN_ADX_MIN", 30, float), ADX_MIN_MAX)   # режим «Чистый» — «Максимум 6/6» и ещё строже
CLEAN_BODY = 0.5                                        # «Чистый»: тело сигнальной свечи — не меньше этой доли её размаха
CLEAN_STRETCH = 2.5                                     # «Чистый»: цена не дальше стольких ATR от EMA21 (не входить вдогонку)
MIN_SCORE, ADX_MIN = MIN_SCORE_STRONG, ADX_MIN_STRONG   # действующие пороги: их меняет переключатель режима (set_mode)
MODE = "strong"
EXPIRY_CANDLES = env_num("EXPIRY_CANDLES", 3)           # экспирация Pocket Option, в свечах
PAYOUT = env_num("PAYOUT", 85, float)                   # выплата Pocket Option, % (для расчёта безубытка)
TZ_OFFSET = env_num("TZ_OFFSET", 5)                     # ваш часовой пояс (UTC+5 — Душанбе)
AUTO_DELAY_SEC = env_num("AUTO_DELAY_SEC", 3)           # авто-проверка стартует через столько секунд после закрытия свечи
SIGNAL_MAX_DELAY = env_num("SIGNAL_MAX_DELAY", 90)      # авто-сигнал позже этого (сек. после закрытия свечи) не отправляется
RETRY_WAITS = (5, 5, 10, 15, 20)                        # паузы между повторами, если источник ещё не отдал новую свечу
MTF_FILTER = env_num("MTF_FILTER", 1)                   # 1 — сигнал должен совпадать с трендом старшего таймфрейма
RESULT_NOTIFY = env_num("RESULT_NOTIFY", 1)             # 1 — присылать в чат итог каждого сигнала после экспирации
REMIND_SEC = env_num("REMIND_SEC", 60)                  # за сколько секунд до выхода напоминать о нём (0 — не напоминать)
REMIND_TICK = 5                                         # как часто проверять, не пора ли напомнить, секунд
CHART = env_num("CHART", 1)                             # 1 — присылать к сигналу картинку-график, 0 — только текст
AUTO_REQUIRE_EDGE = env_num("AUTO_REQUIRE_EDGE", 1)     # 1 — не присылать авто-сигналы по парам, где история в минусе
MIN_TRADES = 30                                         # меньше сделок на истории — вывод о точности не делаем
OWNER_ID = env_num("OWNER_ID", 0)                       # Telegram ID владельца: только он управляет автоторговлей (узнать: /myid)
BYBIT_API_KEY = os.getenv("BYBIT_API_KEY", "").strip()  # ключ и секрет Bybit для автоторговли — только в .env, не в чат
BYBIT_API_SECRET = os.getenv("BYBIT_API_SECRET", "").strip()
AI = ai.Advisor.from_env() if ai is not None else None  # ИИ-разбор: GEMINI_API_KEY (бесплатно) или OPENAI_API_KEY в .env
AI_AUTO = env_num("AI_AUTO", 0)                         # 1 — ИИ сам комментирует каждый авто-сигнал владельцу
BYBIT_TESTNET = env_num("BYBIT_TESTNET", 0)             # 1 — тестовая сеть Bybit (виртуальные деньги)
BYBIT_DEMO = env_num("BYBIT_DEMO", 0)                   # 1 — «Демо-трейдинг» Bybit (виртуальные деньги, ключи из демо-режима)
PAPER_START = env_num("PAPER_START", 1000, float)       # виртуальный демо-счёт: стартовый баланс, $
PAPER_STAKE = env_num("PAPER_STAKE", 10, float)         # виртуальный демо-счёт: ставка на сигнал, $

# TONUSDT убран: Bybit закрыл контракты TON 15.06.2026 (переход на GRAM), по нему свечей больше нет
CRYPTO_PAIRS = ["BTCUSDT", "ETHUSDT", "SOLUSDT", "XRPUSDT", "BNBUSDT", "DOGEUSDT", "LTCUSDT"]
FOREX_PAIRS = ["EURUSD", "GBPUSD", "USDJPY", "AUDUSD", "USDCAD", "USDCHF", "EURJPY", "GBPJPY", "EURGBP", "NZDUSD"]

CRYPTO_BASES = {p[:-4] for p in CRYPTO_PAIRS} | {"ADA", "AVAX", "LINK", "DOT", "TRX", "BCH", "MATIC", "SHIB"}
FX_CODES = {"EUR", "USD", "GBP", "JPY", "AUD", "CAD", "CHF", "NZD"}

TF_LABEL = {"1": "1м", "5": "5м", "15": "15м", "30": "30м", "60": "1ч",
            "3": "3м", "120": "2ч", "240": "4ч", "360": "6ч", "720": "12ч", "1440": "1д", "10080": "1нед", "43200": "1мес"}
SIGNAL_TFS = ("1", "5", "15", "30", "60")   # на них работают сигналы, скан и авто; остальные — только разбор из меню
ANALYSIS_TFS = ("1", "3", "5", "15", "30", "60", "120", "240", "360", "720", "1440", "10080", "43200")
ANALYSIS = {tf: f"📊 Анализ {TF_LABEL[tf]}" for tf in ANALYSIS_TFS}
ANALYSIS.update({"60": "🕐 Часовой анализ", "1440": "📅 Дневной анализ"})
MONTH = "43200"
DEFAULT_TF = DEFAULT_TF if DEFAULT_TF in SIGNAL_TFS else "5"
AUTO_TF = AUTO_TF if AUTO_TF in SIGNAL_TFS else "5"
AUTO_TFS = (AUTO_TF,)
TF_ALIASES = {
    "1": "1", "1m": "1", "1м": "1", "5": "5", "5m": "5", "5м": "5",
    "15": "15", "15m": "15", "15м": "15", "30": "30", "30m": "30", "30м": "30",
    "60": "60", "60m": "60", "60м": "60", "1h": "60", "1ч": "60", "h": "60", "ч": "60",
}
HTF_MAP = {"1": 15, "5": 60, "15": 60, "30": 120, "60": 240, "3": 15, "120": 480, "240": 1440,
           "360": 1440, "720": 4320, "1440": 10080, "10080": 43200, "43200": None}   # таймфрейм → старший таймфрейм для подтверждения, минут
HTF2_MAP = {"1": 5, "5": 15, "15": 30, "30": 60, "60": 120, "3": 5, "120": 240, "240": 720,
            "360": 720, "720": 1440, "1440": 4320, "10080": 20160, "43200": None}    # второй, ближний старший таймфрейм (режим «Чистый»), минут
YAHOO_TF = {"1": ("1m", "5d"), "5": ("5m", "1mo"), "15": ("15m", "1mo"), "30": ("30m", "1mo"), "60": ("60m", "3mo"), "1440": ("1d", "5y"),
            "3": ("1m", "5d"), "120": ("60m", "1y"), "240": ("60m", "1y"), "360": ("60m", "1y"), "720": ("60m", "1y"),
            "10080": ("1wk", "10y"), "43200": ("1mo", "max")}
# у Yahoo нет таких свечей — склеиваем из более мелких (минут в новой свече)
YAHOO_MERGE = {"3": 3, "120": 120, "240": 240, "360": 360, "720": 720}
WEEK_MIN = 10080
# Неделя начинается в понедельник (эпоха — четверг); 2 часа запаса: дневные свечи форекса Yahoo открываются в 23:00 UTC
WEEK_SHIFT = 4 * 86400 - 2 * 3600
MAX_CANDLES = 1000
CACHE_SEC = 20

SUBSCRIBERS_FILE = os.path.join(BASE_DIR, "subscribers.json")
JOURNAL_FILE = os.path.join(BASE_DIR, "journal.json")
SETTINGS_FILE = os.path.join(BASE_DIR, "settings.json")
TRADER_FILE = os.path.join(BASE_DIR, "trader.json")
PAPER_FILE = os.path.join(BASE_DIR, "paper.json")
MARTIN_FILE = os.path.join(BASE_DIR, "martin.json")
PAPER_TRADES_FILE = os.path.join(BASE_DIR, "paper_trades.json")
API = f"https://api.telegram.org/bot{BOT_TOKEN}/"
UA = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) SignalBot/1.0"}
TZ = timezone(timedelta(hours=TZ_OFFSET))

logging.basicConfig(level=logging.INFO, format="%(asctime)s  %(levelname)s  %(message)s", datefmt="%H:%M:%S")
log = logging.getLogger("signal_bot")

# ═════════════════════════ РЕЖИМ СИГНАЛОВ ═════════════════════════

MODES = {
    "clean": {"title": "💎 Чистый (строже максимума)", "short": "чистый"},
    "max": {"title": "🔒 Максимум 6/6", "short": "максимум 6/6"},
    "strong": {"title": "🎯 Только сильные", "short": "только сильные"},
    "normal": {"title": "📈 Обычный", "short": "обычный"},
}
MODE_ALIASES = {"clean": "clean", "pure": "clean", "чистый": "clean", "чистые": "clean", "макс+": "clean", "max+": "clean",
                "максимум+": "clean",
                "max": "max", "maximum": "max", "максимум": "max", "макс": "max", "6/6": "max",
                "strong": "strong", "strict": "strong", "сильные": "strong", "строгий": "strong",
                "normal": "normal", "usual": "normal", "обычный": "normal", "обычные": "normal"}


def six_vote_mode(mode):
    """Режимы, где шестым голосует ADX/DI, а Боллинджер служит защитным фильтром (см. evaluate и check_filters)."""
    return mode in ("max", "clean")


def mode_limits(name):
    """Пороги режима: (минимальная сила сигнала из 6, минимальный ADX)."""
    if name == "clean":
        return MIN_SCORE_MAX, ADX_MIN_CLEAN
    if name == "max":
        return MIN_SCORE_MAX, ADX_MIN_MAX
    return (MIN_SCORE_STRONG, ADX_MIN_STRONG) if name == "strong" else (MIN_SCORE_NORMAL, ADX_MIN_NORMAL)


def set_mode(name, persist=True):
    """Переключает режим: пороги силы и ADX меняются сразу, без перезапуска; выбор сохраняется в settings.json."""
    global MODE, MIN_SCORE, ADX_MIN
    if name not in MODES:
        return False
    MODE = name
    MIN_SCORE, ADX_MIN = mode_limits(name)
    if persist:
        save_settings()
    return True


def save_settings():
    """Сохраняет режим сигналов и срок экспирации в settings.json (чтобы они пережили перезапуск)."""
    tmp = SETTINGS_FILE + ".tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            data = {"mode": MODE, "expiry": EXPIRY_CANDLES, "tf": AUTO_TF}
            if len(AUTO_TFS) > 1:
                data["tfs"] = list(AUTO_TFS)
            json.dump(data, f)
        os.replace(tmp, SETTINGS_FILE)
    except OSError as e:
        log.warning("Не удалось сохранить настройки: %s", e)


def load_mode():
    """Берёт сохранённый режим; если файла нет или он испорчен — «Только сильные»."""
    try:
        with open(SETTINGS_FILE, encoding="utf-8") as f:
            name = json.load(f).get("mode")
    except (FileNotFoundError, ValueError, OSError, AttributeError):
        name = None
    set_mode(name if name in MODES else "strong", persist=False)


load_mode()


# ═════════════════════════ ЭКСПИРАЦИЯ ═════════════════════════

EXPIRY_CHOICES = (1, 2, 3, 4, 6)   # доступные сроки экспирации в свечах (для них же журнал считает статистику по срокам)


def set_expiry(n, persist=True):
    """Меняет срок экспирации (в свечах) сразу, без перезапуска; для следующих сигналов. Уже записанные в журнал
    сигналы досчитываются по своему сроку. Возвращает False, если такого срока нет в EXPIRY_CHOICES."""
    global EXPIRY_CANDLES
    if n not in EXPIRY_CHOICES:
        return False
    EXPIRY_CANDLES = n
    account = globals().get("PAPER")
    if account is not None:
        account.exp = n
    if persist:
        save_settings()
    return True


def load_expiry():
    """Берёт сохранённый срок экспирации; если его нет или он неверен — остаётся значение EXPIRY_CANDLES из .env."""
    try:
        with open(SETTINGS_FILE, encoding="utf-8") as f:
            n = json.load(f).get("expiry")
    except (FileNotFoundError, ValueError, OSError, AttributeError):
        return
    if isinstance(n, int) and not isinstance(n, bool):
        set_expiry(n, persist=False)


load_expiry()


# ═════════════════════════ ТАЙМФРЕЙМ АВТО-СИГНАЛОВ ═════════════════════════

MAX_AUTO_TFS = 3      # больше — слишком много запросов к источнику форекс и сообщений в чате


def set_auto_tfs(tfs, persist=True):
    """Задаёт таймфреймы авто-сигналов (от 1 до MAX_AUTO_TFS). Возвращает False, если набор не подходит."""
    global AUTO_TF, AUTO_TFS
    chosen = tuple(t for t in SIGNAL_TFS if t in tfs)
    if not chosen or len(chosen) > MAX_AUTO_TFS:
        return False
    AUTO_TFS, AUTO_TF = chosen, chosen[0]
    if persist:
        save_settings()
        _wake.set()   # чтобы новые таймфреймы проверились сразу
    return True


def set_auto_tf(tf, persist=True):
    """Оставляет один таймфрейм."""
    return set_auto_tfs((tf,), persist)


def tfs_label():
    return ", ".join(TF_LABEL[t] for t in AUTO_TFS)


def load_auto_tf():
    """Берёт сохранённые таймфреймы; если их нет — остаётся AUTO_TIMEFRAME из .env."""
    try:
        with open(SETTINGS_FILE, encoding="utf-8") as f:
            data = json.load(f)
        tfs = data.get("tfs") or [data.get("tf")]
    except (FileNotFoundError, ValueError, OSError, AttributeError):
        return
    if isinstance(tfs, list):
        set_auto_tfs(tfs, persist=False)


load_auto_tf()


def candles_text(n):
    """«1 свеча», «3 свечи», «5 свечей»."""
    if n % 10 == 1 and n % 100 != 11:
        word = "свеча"
    elif n % 10 in (2, 3, 4) and n % 100 not in (12, 13, 14):
        word = "свечи"
    else:
        word = "свечей"
    return f"{n} {word}"


def parse_expiry_minutes(text):
    """Из «15», «15м», «15 мин» делает число свечей при таймфрейме авто-сигналов; None, если такого срока нет."""
    m = re.fullmatch(r"(\d{1,3})\s*(?:м|мин|m|min)?", text.strip().lower())
    if not m:
        return None
    minutes, tf = int(m.group(1)), int(AUTO_TF)
    return minutes // tf if minutes % tf == 0 and minutes // tf in EXPIRY_CHOICES else None


# ═════════════════════════ ДАННЫЕ ═════════════════════════

class DataError(Exception):
    """Понятная пользователю ошибка получения данных."""


_cache = {}
_cache_lock = threading.Lock()


def get_candles(symbol, source, tf):
    """Свечи с кэшем на 20 секунд, чтобы не дёргать биржу при каждом нажатии. Кэш не переживает закрытие свечи:
    данные, снятые до границы свечи, после неё уже не отдаются, иначе проверка сразу после закрытия увидела бы
    прошлую свечу и пропустила сигнал."""
    key, size = (symbol, tf), int(tf) * 60
    with _cache_lock:
        hit, now = _cache.get(key), time.time()
        if hit and now - hit[0] < CACHE_SEC and int(hit[0] // size) == int(now // size):
            return hit[1]
    data = fetch_bybit(symbol, tf) if source == "bybit" else fetch_yahoo(symbol, tf)
    with _cache_lock:
        _cache[key] = (time.time(), data)
    return data


def drop_cache(symbol, tf):
    """Забывает кэш пары — для повторного запроса, когда источник ещё не отдал только что закрывшуюся свечу."""
    with _cache_lock:
        _cache.pop((symbol, tf), None)


def candle_end(t, tf):
    """Когда закроется свеча, открывшаяся в t. У месяца длина разная: это начало следующего месяца."""
    if tf != MONTH:
        return t + int(tf) * 60
    d = datetime.fromtimestamp(t + 7200, timezone.utc)   # Yahoo открывает месяц в 23:00 UTC накануне
    return int(datetime(d.year + d.month // 12, d.month % 12 + 1, 1, tzinfo=timezone.utc).timestamp())


def merge_rows(rows, minutes):
    """Склеивает строки (t, o, h, l, c) в свечи по `minutes` минут."""
    size, out = minutes * 60, []
    for t, o, h, l, c in rows:
        start = t // size * size
        if out and out[-1][0] == start:
            x = out[-1]
            out[-1] = (start, x[1], max(x[2], h), min(x[3], l), c)
        else:
            out.append((start, o, h, l, c))
    return out


def fetch_bybit(symbol, tf):
    try:
        r = requests.get(
            "https://api.bybit.com/v5/market/kline",
            params={"category": "linear", "symbol": symbol, "interval": {"1440": "D", "10080": "W", "43200": "M"}.get(tf, tf), "limit": MAX_CANDLES},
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
    need = 55 if tf == MONTH else 80   # месячных свечей у крипты мало; EMA50 хватает и 55
    if len(rows) < need:
        raise DataError("Bybit вернул слишком мало свечей для анализа.")
    last_price = float(rows[-1][4])
    # В анализ идут только ЗАКРЫТЫЕ свечи. Закрытость считаем по времени сервера Bybit (поле time в ответе), а не по
    # часам телефона: так сбой часов на пару секунд не превратит ещё идущую свечу в «закрытую». Если времени в ответе
    # нет, отбрасываем последнюю свечу, как раньше.
    now = (data.get("time") or 0) / 1000
    if abs(now - time.time()) < 3600:
        rows = [x for x in rows if candle_end(int(x[0]) // 1000, tf) <= now]
    else:
        rows = rows[:-1]
    if len(rows) < need:
        raise DataError("Bybit вернул слишком мало закрытых свечей для анализа.")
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
    if tf in YAHOO_MERGE:
        rows = merge_rows(rows, YAHOO_MERGE[tf])
    need = 55 if tf == MONTH else 80
    if len(rows) < need:
        raise DataError(f"Слишком мало данных по {symbol} для анализа.")
    last_price = (res.get("meta") or {}).get("regularMarketPrice") or rows[-1][4]
    # Берём только ЗАКРЫТЫЕ свечи: время открытия + длина свечи уже в прошлом. Yahoo иногда добавляет в конец
    # лишнюю строку с текущей ценой, поэтому «отбросить одну последнюю» недостаточно.
    now = time.time()
    rows = [row for row in rows if candle_end(row[0], tf) <= now][-MAX_CANDLES:]
    if len(rows) < need:
        raise DataError(f"Слишком мало закрытых свечей по {symbol} для анализа.")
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


def dmi(h, l, c, n=14):
    """+DI и −DI по Уайлдеру (0–100): кто сейчас сильнее, покупатели или продавцы. Нужны для шестого голоса
    режима «Максимум 6/6» (сглаживание то же, что в adx)."""
    m = len(c)
    pdi, mdi = [None] * m, [None] * m
    if m < n + 1:
        return pdi, mdi
    tr, pdm, mdm = [0.0] * m, [0.0] * m, [0.0] * m
    for i in range(1, m):
        up, dn = h[i] - h[i - 1], l[i - 1] - l[i]
        pdm[i] = up if up > dn and up > 0 else 0.0
        mdm[i] = dn if dn > up and dn > 0 else 0.0
        tr[i] = max(h[i] - l[i], abs(h[i] - c[i - 1]), abs(l[i] - c[i - 1]))
    s_tr, s_p, s_m = sum(tr[1:n + 1]), sum(pdm[1:n + 1]), sum(mdm[1:n + 1])
    for i in range(n, m):
        if i > n:
            s_tr += tr[i] - s_tr / n
            s_p += pdm[i] - s_p / n
            s_m += mdm[i] - s_m / n
        pdi[i] = 100 * s_p / s_tr if s_tr else 0.0
        mdi[i] = 100 * s_m / s_tr if s_tr else 0.0
    return pdi, mdi


def resample(cd, htf_min):
    """Склеивает свечи в более крупные. Возвращает номера корзин и свечи [open, high, low, close].
    Первая корзина отбрасывается: данные начинаются где-то посередине, и она неполная."""
    size = htf_min * 60
    shift = WEEK_SHIFT if htf_min == WEEK_MIN else 0
    buckets, order = {}, []
    for t, o, hi, lo, cl in zip(cd["t"], cd["o"], cd["h"], cd["l"], cd["c"]):
        b = (t - shift) // size
        if b not in buckets:
            buckets[b] = [o, hi, lo, cl]
            order.append(b)
        else:
            x = buckets[b]
            x[1], x[2], x[3] = max(x[1], hi), min(x[2], lo), cl
    order = order[1:]
    return order, [buckets[b] for b in order]


def htf_trend(cd, tf, htf=None):
    """Для каждой свечи — тренд старшего таймфрейма: +1 вверх, −1 вниз, 0 нет тренда, None мало данных.
    Берутся только уже ЗАКРЫТЫЕ старшие свечи, поэтому «заглядывания в будущее» нет.
    htf — старший таймфрейм в минутах (по умолчанию HTF_MAP)."""
    htf = htf or HTF_MAP[tf]
    out = [None] * len(cd["t"])
    if not htf:   # у месяца старшего таймфрейма нет
        return out
    keys, rows = resample(cd, htf)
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
    shift = WEEK_SHIFT if htf == WEEK_MIN else 0
    for i, t in enumerate(cd["t"]):
        j = bisect_right(keys, (t + tf_sec - shift) // size - 1) - 1   # последняя закрытая к моменту закрытия свечи i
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
    pdi, mdi = dmi(h, l, c)
    return {
        "o": cd["o"], "h": h, "l": l,
        "c": c, "ema9": ema(c, 9), "ema21": ema(c, 21), "ema50": ema(c, 50),
        "hist": hist, "rsi": rsi(c), "k": k, "d": d, "bb_up": bb_up, "bb_lo": bb_lo, "atr": atr(h, l, c),
        "adx": adx(h, l, c), "pdi": pdi, "mdi": mdi,
    }


NEED_NOW = ("ema9", "ema21", "ema50", "hist", "rsi", "k", "d", "bb_up", "bb_lo", "atr")
NEED_PREV = ("ema9", "ema21", "hist")


def evaluate(ind, i, mode=None):
    """Каждый из 6 индикаторов голосует: +1 (вверх), −1 (вниз) или 0. Сумма — сила сигнала.
    Боллинджер — контртрендовый голос («цена у края канала — жди отскок»), и все остальные пять голосов за тренд
    с ним одновременно почти не бывают: на 117 тыс. тестовых свечей 6/6 не было ни разу. Поэтому в режиме
    «Максимум 6/6» шестым голосует ADX/DI (тренд набирает силу и покупатели/продавцы на нашей стороне), а роль
    Боллинджера берёт на себя фильтр «не входить за краем канала» (см. check_filters)."""
    mode = mode or MODE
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

    if six_vote_mode(mode):
        # 6. ADX/DI: направление движения подтверждено и тренд не выдыхается
        a, a_prev = ind["adx"][i], ind["adx"][i - 1]
        p, q = ind["pdi"][i], ind["mdi"][i]
        if a is None or a_prev is None or p is None or q is None:
            v, text = 0, "мало данных"
        elif a < a_prev:
            v, text = 0, f"{a:.0f} — тренд теряет силу"
        elif p > q:
            v, text = 1, f"{a:.0f} и растёт — покупатели сильнее (+DI выше −DI)"
        elif q > p:
            v, text = -1, f"{a:.0f} и растёт — продавцы сильнее (−DI выше +DI)"
        else:
            v, text = 0, f"{a:.0f} — нет перевеса"
        votes.append(("ADX/DI", v, text))
    else:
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


def tf_name(minutes):
    """Название таймфрейма для текстов: 15м, 4ч, 3д, 1нед."""
    if str(minutes) in TF_LABEL:
        return TF_LABEL[str(minutes)]
    if minutes == WEEK_MIN:
        return "1нед"
    return f"{minutes // 1440}д" if minutes >= 1440 else f"{minutes // 60}ч"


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
    if six_vote_mode(MODE):   # Боллинджер в этом режиме не голосует, а защищает от входа «на излёте»
        c, up, lo = ind["c"][i], ind["bb_up"][i], ind["bb_lo"][i]
        if d == "BUY" and up is not None and c > up:
            return False, "цена выше верхней полосы Боллинджера — вход поздний, возможен откат"
        if d == "SELL" and lo is not None and c < lo:
            return False, "цена ниже нижней полосы Боллинджера — вход поздний, возможен отскок"
    if MTF_FILTER and HTF_MAP[tf]:
        t = ind["htf"][i]
        name = tf_name(HTF_MAP[tf])
        if t is None:
            return False, "мало данных старшего таймфрейма"
        if t != (1 if d == "BUY" else -1):
            if t == 0:
                return False, f"старший таймфрейм ({name}) без чёткого тренда"
            return False, f"старший таймфрейм ({name}) идёт {'вверх' if t > 0 else 'вниз'} — против сигнала"
    if MODE == "clean":   # «Чистый»: всё, что в «Максимуме», плюс три дополнительные проверки
        want = 1 if d == "BUY" else -1
        if HTF2_MAP[tf]:
            name2 = tf_name(HTF2_MAP[tf])
            htf2 = ind.get("htf2")
            t2 = htf2[i] if htf2 else None
            if t2 is None:
                return False, f"мало данных второго старшего таймфрейма ({name2})"
            if t2 != want:
                return False, f"второй старший таймфрейм ({name2}) не подтверждает сигнал"
        o, hi, lo, c = ind["o"][i], ind["h"][i], ind["l"][i], ind["c"][i]
        if hi - lo <= 0 or (c - o) * want < CLEAN_BODY * (hi - lo):
            return False, "свеча сигнала слабая: закрылась не в сторону сигнала или тело меньше половины размаха"
        a, e21 = ind["atr"][i], ind["ema21"][i]
        if a and e21 is not None and abs(c - e21) > CLEAN_STRETCH * a:
            return False, f"цена дальше {CLEAN_STRETCH:g} ATR от EMA21: вход вдогонку, возможен откат"
    return True, ""


def analyze(symbol, source, tf):
    cd = get_candles(symbol, source, tf)
    ind = compute(cd)
    ind["htf"] = htf_trend(cd, tf)
    ind["htf2"] = htf_trend(cd, tf, HTF2_MAP[tf]) if HTF2_MAP[tf] else None   # нужен режиму «Чистый»; считаем всегда, чтобы смена режима ничего не ломала
    last = len(cd["c"]) - 1
    ev = evaluate(ind, last)
    if ev is None:
        raise DataError("Недостаточно данных для расчёта индикаторов.")
    raw = direction(ev["score"])
    ok, why = check_filters(ind, last, raw, tf)
    closed_at = candle_end(cd["t"][-1], tf)
    stale = source == "yahoo" and time.time() - closed_at > max(3 * int(tf) * 60, 15 * 60)
    res = {"symbol": symbol, "source": source, "tf": tf, "cd": cd, "ind": ind, "ev": ev,
           "raw_dir": raw, "dir": raw if ok else "WAIT", "blocked": "" if ok else why,
           "closed_at": closed_at, "stale": stale}
    if res["dir"] != "WAIT":
        res["edge"] = edge(backtest(res))
    return res


def backtest(res, expiry=None, filtered=True):
    """Прогоняет те же правила по истории: куда ушла цена через `expiry` свечей после сигнала.
    Сделки не накладываются друг на друга: пока идёт сделка, новые сигналы не берутся.
    Иначе одна и та же ситуация считалась бы несколько раз подряд и точность выглядела бы выше, чем есть."""
    expiry = EXPIRY_CANDLES if expiry is None else expiry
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


def wilson(wins, n, z=1.96):
    """95%-й доверительный интервал для доли побед (нижняя и верхняя граница, в %)."""
    if n == 0:
        return 0.0, 100.0
    p, k = wins / n, 1 + z * z / n
    centre = (p + z * z / (2 * n)) / k
    half = z * ((p * (1 - p) / n + z * z / (4 * n * n)) ** 0.5) / k
    return max(0.0, centre - half) * 100, min(1.0, centre + half) * 100


def edge(bt):
    """Оценка истории: хватает ли побед, чтобы быть выше безубытка, и можно ли в этом быть уверенным."""
    wins, losses, _ = bt
    n = wins + losses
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
            "skip": verdict == "bad"}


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


def fmt_hms(ts):
    """Время с секундами в вашем часовом поясе: 17:05:00."""
    return datetime.fromtimestamp(ts, TZ).strftime("%H:%M:%S")


def fmt_age(sec):
    """«4 с», «2 мин 10 с», «1 ч 5 мин» — сколько прошло."""
    sec = max(0, int(sec))
    if sec < 60:
        return f"{sec} с"
    if sec < 3600:
        return f"{sec // 60} мин" + (f" {sec % 60} с" if sec % 60 else "")
    return f"{sec // 3600} ч" + (f" {sec % 3600 // 60} мин" if sec % 3600 // 60 else "")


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
    return (f"📊 История этой пары: {e['rate']:.0f}% побед на {e['n']} сделках "
            f"(доверит. интервал {e['lo']:.0f}–{e['hi']:.0f}%, безубыток {e['be']:.0f}%) — {EDGE_TEXT[e['verdict']]}")


def trade_levels(res):
    """Стоп-лосс и тейки по ATR. Только для крипты (Bybit) и только когда есть сигнал; для остального None."""
    if res["source"] != "bybit" or res["dir"] == "WAIT":
        return None
    price, a = res["cd"]["last"], res["ev"]["atr"]
    sgn = 1 if res["dir"] == "BUY" else -1
    return {"sl": price - sgn * 1.5 * a, "tp1": price + sgn * 1.5 * a, "tp2": price + sgn * 3 * a}


def timing_lines(res, now):
    """Точное время сигнала: когда закрылась свеча, до какого момента входить и когда экспирация.
    Экспирация считается от закрытия свечи сигнала — так же журнал и демо-счёт проверяют результат."""
    closed = res["closed_at"]
    age = now - closed
    exp_at = closed + int(res["tf"]) * 60 * EXPIRY_CANDLES
    mins = int(res["tf"]) * EXPIRY_CANDLES
    if age <= SIGNAL_MAX_DELAY:
        return [f"⏱ <b>Вход: сразу</b>, не позже {fmt_hms(closed + SIGNAL_MAX_DELAY)} "
                f"(свеча закрылась в {fmt_hms(closed)}, прошло {fmt_age(age)})",
                f"🏁 <b>Экспирация: {fmt_hms(exp_at)}</b> ({mins} мин от закрытия свечи). "
                "Если на Pocket Option есть экспирация по времени — выберите это время."]
    next_close = closed + int(res["tf"]) * 60
    while next_close <= now:
        next_close += int(res["tf"]) * 60
    nxt = f"Следующая свеча закроется в {fmt_hms(next_close)} — авто-сигнал (/auto) придёт сразу после неё."
    if now >= exp_at:
        return [f"⚠️ <b>Сигнал устарел:</b> свеча закрылась в {fmt_hms(closed)} ({fmt_age(age)} назад), "
                f"экспирация {fmt_hms(exp_at)} уже прошла. Входить по нему не нужно.", nxt]
    return [f"⚠️ <b>Сигналу уже {fmt_age(age)}</b> (свеча закрылась в {fmt_hms(closed)}): вход с опозданием, "
            "цена могла уйти от точки сигнала. Надёжнее дождаться следующего.",
            f"🏁 Экспирация по плану: {fmt_hms(exp_at)}", nxt]


def format_signal(res, now=None):
    now = time.time() if now is None else now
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
        if lv:
            lines += [
                f"🛑 Стоп-лосс: {fmt_price(lv['sl'])}",
                f"🎯 Тейк 1: {fmt_price(lv['tp1'])}",
                f"🎯 Тейк 2: {fmt_price(lv['tp2'])}",
            ]
        po_name = f"{sym[:-4]}/USD" if res["source"] == "bybit" else f"{sym[:3]}/{sym[3:]}"
        lines += ["", f"📱 Pocket Option ({po_name}): <b>{'ВВЕРХ ⬆️' if buy else 'ВНИЗ ⬇️'}</b>, "
                      f"экспирация {int(tf) * EXPIRY_CANDLES} мин"]
        lines += timing_lines(res, now)
        if res.get("edge"):
            lines += ["", edge_line(res["edge"])]

    lines += ["", "<b>Индикаторы</b>"]
    lines += [f"{VOTE_ICON[v]} {name}: {text}" for name, v, text in ev["votes"]]
    if d == "WAIT":
        lines += ["", f"🕒 Свеча закрыта: {fmt_time(res['closed_at'])}, {fmt_age(now - res['closed_at'])} назад"]
    lines += ["", "<i>Это не финансовый совет. Сначала проверяйте на демо-счёте.</i>"]
    return "\n".join(lines)


def format_analysis(res, now=None):
    """Часовой или дневной разбор пары с временем: когда закрылась свеча и до какого момента разбор актуален."""
    now = time.time() if now is None else now
    sym, tf, ev, d = res["symbol"], res["tf"], res["ev"], res["dir"]
    src = "Bybit" if res["source"] == "bybit" else "Форекс"
    lines = [f"{ANALYSIS[tf]} · <b>{sym}</b> · {src}", f"🕒 Сейчас: {fmt_time(now)}",
             f"Свеча {TF_LABEL[tf]} закрылась: {fmt_time(res['closed_at'])}"]
    if res["stale"] or (res["source"] == "yahoo" and forex_weekend()):
        lines.append("⏸ Рынок форекс сейчас закрыт: это разбор по последним данным до паузы.")
    else:
        nxt = candle_end(res["closed_at"], tf)
        while nxt <= now:
            nxt = candle_end(nxt, tf)
        lines.append(f"Актуально до: <b>{fmt_time(nxt)}</b> (закроется следующая свеча, потом нажмите «Обновить»)")
    lines += ["", f"💰 Цена: {fmt_price(res['cd']['last'])}"]
    if d == "WAIT":
        lines.append(f"⚪ Вывод: <b>ждать</b> (счёт {ev['score']:+d} из 6)")
        if res.get("blocked"):
            lines.append(f"🚫 {escape(res['blocked'])}")
    else:
        word = "вверх (покупка)" if d == "BUY" else "вниз (продажа)"
        lines.append(f"{DIR_ICON[d]} Вывод: <b>{word}</b>, сила {abs(ev['score'])}/6")
        lv = trade_levels(res)
        if lv:
            lines += [f"🛑 Стоп-лосс: {fmt_price(lv['sl'])}", f"🎯 Тейк 1: {fmt_price(lv['tp1'])}",
                      f"🎯 Тейк 2: {fmt_price(lv['tp2'])}"]
        if res.get("edge"):
            lines += ["", edge_line(res["edge"]) + f" (итог через {candles_text(EXPIRY_CANDLES)})"]
    lines += ["", "<b>Индикаторы</b>"]
    lines += [f"{VOTE_ICON[v]} {name}: {text}" for name, v, text in ev["votes"]]
    lines += ["", "<i>Это разбор тренда, а не гарантия. В /journal он не записывается.</i>"]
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


def format_backtest(res):
    sym, tf, c = res["symbol"], res["tf"], res["cd"]["c"]
    raw, flt = backtest(res, filtered=False), backtest(res, filtered=True)
    e = edge(flt)
    hours = len(c) * int(tf) / 60
    period = f"{hours:.0f} ч" if hours < 48 else f"{hours / 24:.0f} дн"
    on = [name for name, active in (("ADX", ADX_MIN > 0), ("старший ТФ", MTF_FILTER)) if active]
    lines = [
        f"📈 <b>Проверка на истории · {sym} · {TF_LABEL[tf]}</b>",
        f"Период: последние {period} ({len(c)} свечей)",
        f"Правило: сигнал при силе ≥ {MIN_SCORE}/6, итог через {candles_text(EXPIRY_CANDLES)} "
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


def help_text():
    return (
        "👋 <b>Сигнальный бот · Bybit + Pocket Option</b>\n\n"
        "Анализирую графики по 6 индикаторам (тренд EMA50, EMA 9/21, MACD, RSI, стохастик, Боллинджер). "
        "Каждый голосует «вверх» или «вниз», сумма голосов — сила сигнала (в режиме «Максимум 6/6» вместо "
        "Боллинджера голосует ADX/DI). В сигнале — точное время входа и экспирации. "
        f"Сигнал даётся, когда сила ≥ {MIN_SCORE} из 6.\n"
        f"Режим сейчас: <b>{MODES[MODE]['short']}</b> (сила ≥ {MIN_SCORE}/6, ADX ≥ {ADX_MIN:.0f}). "
        "Переключить: /mode\n\n"
        "<b>Фильтры точности.</b> Сигнал не выдаётся, если рынок в боковике (низкий ADX) или идёт против "
        "тренда старшего таймфрейма. В каждом сигнале есть строка «История этой пары» — как те же правила "
        "сработали на последних свечах.\n\n"
        "<b>Как пользоваться</b>\n"
        "• Кнопки ниже или просто напишите пару: <code>BTCUSDT</code>, <code>EURUSD 1</code>, <code>eth 15</code>\n"
        "• /scan — найти самые сильные сигналы сейчас\n"
        "• /hour и /day — часовой и дневной анализ пары с временем\n"
        "• /ai BTCUSDT 5 — мнение ИИ о паре; нужен ключ Gemini (бесплатный) или OpenAI\n"
        "• /martin — учебный мартингейл на виртуальные деньги\n"
        "• /setups 1h 100 — сетапы: вход, стоп, тейки и объём под ваш депозит\n"
        "• /mtf BTCUSDT — все таймфреймы одной картинкой\n"
        "• /backtest EURUSD 1 — как эти правила сработали бы на истории\n"
        "• /auto — присылать сильные сигналы автоматически\n"
        "• /mode — чистый, максимум 6/6, только сильные сигналы или обычный режим\n"
        "• /tf — таймфрейм авто-сигналов: 1м, 5м, 15м, 30м, 1ч\n"
        "• /expiry — время экспирации: 5, 10, 15, 20 или 30 минут\n"
        "• /trade — автоторговля на Bybit (только для владельца бота), /link — подключение рынков\n"
        "• /demo — виртуальный демо-счёт Pocket Option: бот сам «ставит» по сигналам и считает баланс\n"
        "• /stats — результаты по парам и по часам суток\n"
        "• /journal — реальные результаты присланных сигналов, в том числе какая экспирация работает лучше"
        + ("; итог каждого сигнала бот присылает сам после экспирации" if RESULT_NOTIFY else "")
        + (f"; за {REMIND_SEC} с до выхода приходит напоминание" if REMIND_SEC > 0 and JOURNAL is not None else "") + "\n"
        "• Таймфреймы: 1, 5, 15, 30, 60 минут\n\n"
        "<b>Bybit</b> — вход, стоп-лосс и тейк-профиты (по ATR).\n"
        f"<b>Pocket Option</b> — направление ВВЕРХ/ВНИЗ и экспирация ({EXPIRY_CANDLES * int(AUTO_TF)} мин на "
        f"{TF_LABEL[AUTO_TF]}, меняется кнопкой «⏱ Экспирация»). "
        "Крипто-сигналы подходят и для пар BTC/USD, ETH/USD на Pocket Option.\n\n"
        f"ℹ️ {OTC_TEXT}\n\n"
        "⚠️ Ни один бот не угадывает рынок всегда. Сигнал — подсказка, а не гарантия. "
        "Перед торговлей проверьте пару через /backtest и потренируйтесь на демо-счёте."
    )


def mode_text():
    sc_c, adx_c = mode_limits("clean")
    sc_m, adx_m = mode_limits("max")
    sc_s, adx_s = mode_limits("strong")
    sc_n, adx_n = mode_limits("normal")
    return ("🎚 <b>Режим сигналов</b>\n"
            f"Сейчас: <b>{MODES[MODE]['title']}</b> (сила ≥ {MIN_SCORE}/6, ADX ≥ {ADX_MIN:.0f})\n\n"
            f"{MODES['clean']['title']}: всё, что в «Максимуме», но ADX ≥ {adx_c:.0f} и ещё три проверки: тренд "
            "второго, ближнего старшего таймфрейма на стороне сигнала; сигнальная свеча закрылась в сторону сигнала "
            f"с телом не меньше половины размаха; цена не дальше {CLEAN_STRETCH:g} ATR от EMA21 (не вход вдогонку). "
            "Сигналов совсем мало, бывает несколько дней без единого. Это не «сигналы без ошибок»: ошибки "
            "остаются, а каждая проверка — эвристика, точность не доказана. Сравнить режимы на деле можно в "
            "/journal, раздел «По режимам».\n"
            f"{MODES['max']['title']}: согласны все {sc_m} голосов из {sc_m} и ADX ≥ {adx_m:.0f}. Шестым голосует "
            "не Боллинджер, а ADX/DI (тренд набирает силу, перевес на стороне сигнала); Боллинджер не даёт входить "
            "за краем канала. Сигналов совсем мало, бывают сутки без единого.\n"
            f"{MODES['strong']['title']}: сила ≥ {sc_s}/6 и ADX ≥ {adx_s:.0f}. Сигналов меньше, они чище.\n"
            f"{MODES['normal']['title']}: сила ≥ {sc_n}/6 и ADX ≥ {adx_n:.0f}. Сигналов больше, слабых тоже.\n\n"
            "Режим общий для всех, кто пользуется ботом, и сохраняется после перезапуска. "
            "Строже режим — меньше сигналов, но точность это не гарантирует: проверяйте по /journal.")


# ═════════════════════════ КЛАВИАТУРЫ ═════════════════════════

def btn(text, data):
    return {"text": text, "callback_data": data}


def main_menu():
    return {"inline_keyboard": [
        [btn("₿ Крипто · Bybit", "menu:crypto"), btn("💱 Форекс · Pocket Option", "menu:forex")],
        [btn("🔍 Скан рынка", f"scan:{DEFAULT_TF}"), btn("🔔 Авто-сигналы", "auto")],
        [btn("🤖 Автоторговля", "trade"), btn("🔗 Подключение рынков", "link")],
        [btn("🎮 Демо-счёт Pocket Option", "paper")],
        [btn("🎚 Режим сигналов", "mode"), btn("⏱ Экспирация", "expiry")],
        [btn("⏲ Режим таймфрейма", "tf:")],
        [btn(ANALYSIS[tf], f"an:{tf}") for tf in ("60", "1440")],
        [btn("📊 Все интервалы", "an:"), btn("🧭 Все сразу (картинка)", "mtf:")],
        [btn("📍 Сетапы позиций", "stp:"), btn("🧠 ИИ-разбор", "ai:")],
        [btn("🎓 Учебный мартингейл (виртуально)", "mg:")],
        [btn("ℹ️ Помощь", "help")],
    ]}


def mode_keyboard():
    rows = [[btn(("✅ " if MODE == k else "") + v["title"], f"mode:{k}")] for k, v in MODES.items()]
    rows.append([btn("🏠 Меню", "menu:main")])
    return {"inline_keyboard": rows}


def expiry_text():
    tf = int(AUTO_TF)
    return ("⏱ <b>Время экспирации</b>\n"
            f"Сейчас: <b>{EXPIRY_CANDLES * tf} мин</b> ({candles_text(EXPIRY_CANDLES)} по {tf} мин, таймфрейм "
            f"авто-сигналов {TF_LABEL[AUTO_TF]})\n\n"
            "Через это время после закрытия сигнальной свечи бот считает итог сигнала: ставьте то же время в "
            "Pocket Option. По нему же считаются время выхода в сигнале, напоминание «Скоро выход», итог в чате, "
            "демо-счёт и закрытие сделки на Bybit по времени.\n"
            "Срок хранится в свечах, поэтому на другом таймфрейме он другой: на 1м это столько же минут, сколько "
            "свечей, на 15м каждая свеча по 15 минут.\n"
            "Новый срок действует для следующих сигналов, уже присланные досчитаются по старому. "
            "Настройка общая и сохраняется после перезапуска.\n\n"
            "Какой срок выгоднее, неизвестно: смотрите раздел «Какая экспирация работает лучше» в /journal, "
            "но выбирать по малой выборке нельзя. Команда: <code>/expiry 15</code> (минуты).")


def expiry_keyboard():
    tf = int(AUTO_TF)
    btns = [btn(("✅ " if n == EXPIRY_CANDLES else "") + f"{n * tf} мин", f"exp:{n}") for n in EXPIRY_CHOICES]
    rows = [btns[i:i + 3] for i in range(0, len(btns), 3)]
    rows.append([btn("🏠 Меню", "menu:main")])
    return {"inline_keyboard": rows}


def timeframe_text():
    mins = ", ".join(f"{TF_LABEL[t]} → {int(t) * EXPIRY_CANDLES} мин" for t in AUTO_TFS)
    return ("⏲ <b>Режим таймфрейма</b>\n"
            f"Сейчас: <b>{tfs_label()}</b>\nЭкспирация ({candles_text(EXPIRY_CANDLES)}): {mins}\n\n"
            f"Нажимайте, чтобы включить или выключить. Можно от 1 до {MAX_AUTO_TFS} сразу. "
            "На выбранных таймфреймах приходят авто-сигналы, работают демо-счёт и автоторговля "
            "(по одной паре на Bybit открывается только одна позиция).\n"
            "Сигналы с разных таймфреймов могут противоречить друг другу: один вверх, другой вниз.\n"
            "Больше таймфреймов не значит точнее: проверяйте на демо. Настройка общая и сохраняется после перезапуска.")


def timeframe_keyboard():
    row = [btn(("✅ " if t in AUTO_TFS else "") + TF_LABEL[t], f"tf:{t}") for t in SIGNAL_TFS]
    return {"inline_keyboard": [row[:3], row[3:], [btn("🏠 Меню", "menu:main")]]}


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


def interval_rows(symbol=None, current=None):
    """Кнопки интервалов по четыре в ряд; с парой — сразу разбор, без пары — дальше выбор пары."""
    tail = f":{symbol}" if symbol else ""
    btns = [btn(("✅ " if t == current else "") + TF_LABEL[t], f"an:{t}{tail}") for t in ANALYSIS_TFS]
    return [btns[i:i + 4] for i in range(0, len(btns), 4)]


def interval_keyboard():
    return {"inline_keyboard": interval_rows() + [[btn("🏠 Меню", "menu:main")]]}


def analysis_pairs_keyboard(tf):
    pairs = CRYPTO_PAIRS + FOREX_PAIRS
    rows = [[btn(p, f"an:{tf}:{p}") for p in pairs[i:i + 3]] for i in range(0, len(pairs), 3)]
    rows.append([btn("🏠 Меню", "menu:main")])
    return {"inline_keyboard": rows}


def analysis_keyboard(symbol, tf):
    return {"inline_keyboard": [
        *interval_rows(symbol, tf),
        [btn("🔄 Обновить", f"an:{tf}:{symbol}"), btn("Другая пара", f"an:{tf}")],
        [btn("🏠 Меню", "menu:main")],
    ]}


def signal_keyboard(symbol, tf):
    tfs = [btn(("• " if t == tf else "") + TF_LABEL[t], f"sig:{symbol}:{t}") for t in ("1", "5", "15", "60")]
    return {"inline_keyboard": [
        tfs,
        [btn("🔄 Обновить", f"sig:{symbol}:{tf}"), btn("📈 Проверка на истории", f"bt:{symbol}:{tf}")],
        *([[btn("🧠 Мнение ИИ", f"ai:{symbol}:{tf}")]] if AI is not None and AI.key else []),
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


def make_chart(res, expiry=None):
    """PNG-график к сигналу или None (картинки выключены, форекс закрыт, не получилось нарисовать)."""
    if not CHART or chart is None or res.get("stale"):
        return None
    try:
        return chart.render(res, fmt_price, TZ_OFFSET, EXPIRY_CANDLES if expiry is None else expiry, trade_levels(res))
    except Exception:
        log.exception("Не удалось нарисовать график %s", res.get("symbol"))
        return None


def send_signal(chat_id, res, keyboard, prefix=""):
    """Отправляет сигнал: график с подписью и кнопками. Если картинки нет или не ушла — обычным текстом,
    так что сигнал не теряется. Возвращает ответ Telegram на последнюю отправку."""
    text = prefix + format_signal(res)
    return send_with_chart(chat_id, text, make_chart(res), keyboard)


def send_with_chart(chat_id, text, png, keyboard):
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

PAPER = None
if paper is not None and journal is not None:
    PAPER = paper.PaperAccount(PAPER_FILE, PAPER_TRADES_FILE, get_candles, EXPIRY_CANDLES, PAYOUT,
                               defaults={"stake": PAPER_STAKE, "start": PAPER_START})

TRADER = None
if trader is not None:
    TRADER = trader.Trader(
        TRADER_FILE, BYBIT_API_KEY, BYBIT_API_SECRET, bool(BYBIT_TESTNET), tz=TZ, demo=bool(BYBIT_DEMO),
        defaults={"amount": env_num("TRADE_AMOUNT", 10, float), "leverage": env_num("TRADE_LEVERAGE", 1),
                  "max_positions": env_num("TRADE_MAX_POSITIONS", 3),
                  "daily_loss": env_num("TRADE_DAILY_LOSS", 20, float), "tp": env_num("TRADE_TP", 2),
                  "time_exit": env_num("TRADE_TIME_EXIT", 1)})


def journal_add(res, kind, chat=None):
    """Записывает присланный сигнал в журнал (только настоящие сигналы, не «ждать» и не закрытый рынок).
    chat — кому он ушёл: этому чату потом придёт итог."""
    if JOURNAL is None or res.get("stale") or res["dir"] == "WAIT":
        return
    try:
        JOURNAL.add(res, kind, EXPIRY_CANDLES, chat=chat, extra={"mode": MODE})
    except Exception:
        log.exception("Не удалось записать сигнал в журнал")


RESULT_ICON = {"win": "✅", "loss": "❌", "tie": "➖"}
RESULT_WORD = {"win": "выигрыш", "loss": "проигрыш", "tie": "ничья"}
RESULT_MAX_LINES = 15     # в одном сообщении с итогами; остальные отправятся следующим


def format_results(entries, tally):
    """Сообщение с итогами сигналов для одного чата. entries — проверенные записи журнала, tally — (победы, проигрыши, ничьи)."""
    lines = ["📍 <b>Итоги сигналов</b>"]
    for e in entries:
        when = datetime.fromtimestamp(e["sent_at"], TZ).strftime("%H:%M")
        lines.append(f"{RESULT_ICON[e['result']]} {e['symbol']} {TF_LABEL.get(e['tf'], e['tf'])} · "
                     f"{'вверх' if e['dir'] == 'BUY' else 'вниз'} {e['score']}/6 · сигнал в {when}: "
                     f"<b>{RESULT_WORD[e['result']]}</b> ({fmt_price(e['entry'])} → {fmt_price(e['exit'])})")
    w, l, t = tally
    lines += ["", f"За всё время проверено: {w}✅ {l}❌" + (f" {t}➖" if t else "") + " — подробнее /journal"]
    return "\n".join(lines)


def notify_results():
    """Присылает чатам итоги сигналов, которые они получили и которые журнал уже проверил. Итоги одного чата идут одним
    сообщением. Если отправить не удалось (нет связи), повторит в следующую минуту; заблокировавшего бота пропускает."""
    if not RESULT_NOTIFY:
        return 0
    by_chat = {}
    for chat, e in JOURNAL.pending_notifications():
        by_chat.setdefault(chat, []).append(e)
    if not by_chat:
        return 0
    done = [e for e in JOURNAL.snapshot() if e["result"] in ("win", "loss", "tie")]
    tally = _tally(done)
    sent = 0
    for chat, items in by_chat.items():
        items.sort(key=lambda e: e["sent_at"])
        for i in range(0, len(items), RESULT_MAX_LINES):
            part = items[i:i + RESULT_MAX_LINES]
            res = send(chat, format_results(part, tally))
            if res.get("ok") or res.get("error_code") in (400, 403):   # 400/403: чата нет или бот заблокирован — не повторяем
                JOURNAL.mark_notified([(chat, e["id"]) for e in part])
                sent += bool(res.get("ok"))
            else:
                break
    return sent


def format_reminders(items, now):
    """Напоминание о скором выходе для одного чата: по строке на каждый сигнал, у которого срок выхода близко."""
    lines = ["⏰ <b>Скоро выход</b>"]
    for e in sorted(items, key=lambda e: (e["bar_t"] + (e["exp"] + 1) * int(e["tf"]) * 60, e["symbol"])):
        due = e["bar_t"] + (e["exp"] + 1) * int(e["tf"]) * 60
        lines.append(f"{'🟢' if e['dir'] == 'BUY' else '🔴'} <b>{escape(e['symbol'])}</b> {TF_LABEL.get(e['tf'], e['tf'])} · "
                     f"{'вверх' if e['dir'] == 'BUY' else 'вниз'} {e['score']}/6 · вход ≈ {fmt_price(e['entry'])}\n"
                     f"   экспирация в <b>{fmt_hms(due)}</b>, через {fmt_age(due - now)}")
    lines += ["", "Итог пришлю сразу после проверки результата."]
    return "\n".join(lines)


def notify_reminders(now=None):
    """Присылает чатам напоминание за REMIND_SEC секунд до момента выхода. Каждому чату по каждому сигналу — один раз.
    Если отправить не удалось (нет связи), повторит на следующей проверке, пока окно не закрылось; заблокировавшего
    бота или исчезнувший чат (400/403) пропускает. Возвращает число отправленных сообщений."""
    if JOURNAL is None or REMIND_SEC <= 0:
        return 0
    now = time.time() if now is None else now
    by_chat = {}
    for chat, e in JOURNAL.pending_reminders(now, REMIND_SEC):
        by_chat.setdefault(chat, []).append(e)
    sent = 0
    for chat, items in by_chat.items():
        part = sorted(items, key=lambda e: e["sent_at"])[:RESULT_MAX_LINES]   # остальные уйдут на следующей проверке
        res = send(chat, format_reminders(part, now))
        if res.get("ok") or res.get("error_code") in (400, 403):
            JOURNAL.mark_reminded([(chat, e["id"]) for e in part])
            sent += bool(res.get("ok"))
    return sent


def reminder_loop():
    """Каждые несколько секунд смотрит, не подходит ли срок выхода у отправленных сигналов, и напоминает о нём."""
    while True:
        try:
            k = notify_reminders()
            if k:
                log.info("Напоминания о выходе отправлены: сообщений %d", k)
        except Exception:
            log.exception("Ошибка напоминаний о выходе")
        time.sleep(REMIND_TICK)


def journal_loop():
    """Раз в минуту проверяет сигналы, у которых прошла экспирация, записывает результат и присылает итоги в чат."""
    while True:
        try:
            n = JOURNAL.settle()
            if n:
                log.info("Журнал: проверено результатов: %d", n)
        except Exception:
            log.exception("Ошибка проверки журнала")
        try:
            JOURNAL.settle_horizons()
        except Exception:
            log.exception("Ошибка подсчёта исходов по срокам")
        try:
            k = notify_results()
            if k:
                log.info("Итоги сигналов отправлены: сообщений %d", k)
        except Exception:
            log.exception("Ошибка отправки итогов")
        if PAPER is not None:
            try:
                PAPER.settle()
                k = notify_paper()
                if k:
                    log.info("Итоги демо-ставок отправлены: сообщений %d", k)
            except Exception:
                log.exception("Ошибка демо-счёта")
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


def scan(tf, pairs=None):
    """Анализ всех пар (или только переданных [(символ, источник), ...])."""
    if pairs is None:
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


def scan_parts(pending=None, boundary=None, tf=None):
    """Результаты проверки рынка по частям, в порядке готовности.

    Проверка с контролем времени (boundary) делится на две независимые группы: Bybit (быстрый источник) и форекс
    (Yahoo — медленнее и иногда сам запаздывает). Форекс запрашивается в фоне сразу, а сигналы по крипте уходят,
    не дожидаясь его: раньше один медленный или зависший ответ Yahoo (таймаут до 15 с) задерживал вообще все
    сигналы. Повторные запросы (pending) и проверка без boundary идут одним куском, как раньше."""
    tf = tf or AUTO_TF
    if pending is not None:
        yield scan(tf, pending)
        return
    if boundary is None:
        yield scan(tf)
        return
    crypto = [(s, "bybit") for s in CRYPTO_PAIRS]
    forex = [(s, "yahoo") for s in FOREX_PAIRS]
    with ThreadPoolExecutor(max_workers=1) as ex:
        later = ex.submit(scan, tf, forex) if forex else None
        if crypto:
            yield scan(tf, crypto)
        if later is not None:
            yield later.result()


LAST_CYCLE = {}   # итоги последней проверки рынка для авто-сигналов — показывает команда /status


def candle_boundary(now=None, tf=None):
    """Время закрытия последней закрытой свечи (она же открытие текущей)."""
    size = int(tf or AUTO_TF) * 60
    return int((time.time() if now is None else now) // size) * size


def next_check_time(now=None, tf=None):
    """Когда авто-проверка стартует в следующий раз: через AUTO_DELAY_SEC после ближайшего закрытия свечи
    (раз в AUTO_INTERVAL_MIN минут, кратно длине свечи)."""
    now = time.time() if now is None else now
    if tf is None:   # ближайшая проверка по всем выбранным
        return min(next_check_time(now, t) for t in AUTO_TFS)
    size = int(tf) * 60
    # на 1м проверяем каждую свечу, иначе четыре свечи из пяти пропадали бы
    step = size if size == 60 else max(size, round(AUTO_INTERVAL_MIN * 60 / size) * size)
    return (int(now // step) + 1) * step + AUTO_DELAY_SEC


def auto_cycle(sent_state, subs, boundary=None, tf=None):
    """Одна проверка рынка для авто-сигналов. Возвращает статистику: почему сигналов нет или сколько отправлено.

    boundary — время закрытия свечи, к которому идёт проверка (так зовёт auto_loop). Тогда включается контроль
    времени: пара, по которой источник ещё не отдал эту свечу, перезапрашивается (RETRY_WAITS), а сигнал старше
    SIGNAL_MAX_DELAY секунд после закрытия свечи или «тянущийся» с прошлых свечей не отправляется: вход по нему
    уже неточный. Без boundary — старое поведение (проверка «как есть»)."""
    tf = tf or AUTO_TF
    st = {"time": time.time(), "pairs": 0, "errors": 0, "closed": 0, "raw": 0, "live": 0,
          "sent": 0, "repeat": 0, "skipped_edge": 0, "late": 0, "behind": 0, "retries": 0,
          "boundary": boundary, "lag": None if boundary is None else max(0.0, time.time() - boundary),
          "delays": [],   # сколько секунд после закрытия свечи дошёл каждый отправленный сигнал
          "error_text": ""}
    latest, pending, waits, dead = {}, None, list(RETRY_WAITS) if boundary is not None else [], set()

    def handle(part):
        """Разбирает результаты одной группы пар: торговля, демо-счёт, отправка подписчикам. Возвращает пары,
        по которым источник ещё не отдал свечу, закрывшуюся на границе (их запросят повторно)."""
        for r in part:
            latest[r["symbol"]] = r
        results = [r for r in part if "error" not in r and not r["stale"]]
        now = time.time()
        behind = [r for r in results if boundary is not None and r["closed_at"] < boundary]
        late = {id(r) for r in results if boundary is not None and r["closed_at"] >= boundary
                and now - r["closed_at"] > SIGNAL_MAX_DELAY}
        behind_ids = {id(r) for r in behind}
        results = [r for r in results if id(r) not in behind_ids]
        fresh = [r for r in results if id(r) not in late]    # по ним можно торговать и слать сигналы
        if TRADER is not None and TRADER.enabled and fresh:
            threading.Thread(target=run_trading, args=(fresh,), daemon=True).start()
        if PAPER is not None and PAPER.enabled and fresh:
            try:
                run_paper(fresh)
            except Exception:
                log.exception("Ошибка демо-счёта")
        for chat in subs:
            if chat in dead:
                continue
            state = sent_state.setdefault(chat, {})
            for r in results:
                d, was = r["dir"], state.get(r["symbol"])
                if d == "WAIT":
                    state[r["symbol"]] = d
                    continue
                if d == was:
                    st["repeat"] += 1   # этот же сигнал уже отправляли, пока он не пропадёт
                    continue
                if boundary is not None and (id(r) in late or not is_fresh_signal(r)):
                    # запоздал, либо тянется с прошлых свечей (например, бот перезапускали) — это не точка входа
                    if id(r) in late:
                        st["late"] += 1
                    else:
                        st["repeat"] += 1
                        state[r["symbol"]] = d
                    continue
                if AUTO_REQUIRE_EDGE and r.get("edge", {}).get("skip"):
                    st["skipped_edge"] += 1   # история пары статистически в минусе; пользователю не отправляли
                    state[r["symbol"]] = "WAIT"
                    continue
                res = send_signal(chat, r, signal_keyboard(r["symbol"], tf), prefix="🔔 <b>Авто-сигнал</b>\n")
                if res.get("error_code") == 403:  # пользователь заблокировал бота
                    with _subs_lock:
                        SUBS.discard(chat)
                        save_subs()
                    sent_state.pop(chat, None)
                    dead.add(chat)
                    break
                if res.get("ok"):
                    state[r["symbol"]] = d   # запоминаем только доставленный сигнал: при сбое сети повторим в след. цикле
                    st["sent"] += 1
                    st["delays"].append(max(0.0, time.time() - r["closed_at"]))
                    journal_add(r, "auto", chat)
                    if AI_AUTO and AI is not None and AI.key and OWNER_ID and chat == OWNER_ID:
                        start_ai(send_ai, chat, r)   # после сигнала, чтобы не задерживать его
        return behind

    while True:
        behind = []
        for part in scan_parts(pending, boundary, tf):
            behind += handle(part)
        if not behind or not waits:
            break
        # источник (чаще форекс) ещё не отдал свечу, закрывшуюся на границе: подождать и спросить только эти пары
        time.sleep(waits.pop(0))
        st["retries"] += 1
        for r in behind:
            drop_cache(r["symbol"], tf)
        pending = [(r["symbol"], r["source"]) for r in behind]
    allres = list(latest.values())
    errors = [r for r in allres if "error" in r]
    good = [r for r in allres if "error" not in r]
    live = [r for r in good if not r["stale"]]
    st.update(pairs=len(allres), errors=len(errors), closed=sum(1 for r in good if r["stale"]),
              raw=sum(1 for r in live if r["raw_dir"] != "WAIT"),       # сигналы до фильтров
              live=sum(1 for r in live if r["dir"] != "WAIT"),          # после фильтров
              behind=len(behind), error_text="; ".join(sorted({r["error"] for r in errors}))[:300])
    return st


def run_check(tf, state, subs):
    """Проверка одного таймфрейма с записью в лог."""
    try:
        st = auto_cycle(state, subs, candle_boundary(tf=tf), tf)
        LAST_CYCLE.clear()
        LAST_CYCLE.update(st)
        log.info("Авто %s: пар %d (ошибок %d, форекс закрыт %d) · сигналов до фильтров %d, после %d · "
                 "отправлено %d, уже были %d, запоздало %d, отсеяно по истории %d · старт через %.0f с "
                 "после закрытия свечи, повторов %d",
                 TF_LABEL[tf], st["pairs"], st["errors"], st["closed"], st["raw"], st["live"],
                 st["sent"], st["repeat"], st["late"], st["skipped_edge"], st["lag"], st["retries"])
        if st["delays"]:
            log.info("Авто: сигналы дошли через %.1f с после закрытия свечи (самый поздний — %.1f с)",
                     sum(st["delays"]) / len(st["delays"]), max(st["delays"]))
        if st["errors"]:
            log.warning("Авто: не удалось получить данные: %s", st["error_text"])
        if st["behind"]:
            log.warning("Авто: источник не отдал свежую свечу по %d парам — пропущены до следующей проверки",
                        st["behind"])
    except Exception:
        log.exception("Ошибка в авто-сигналах")


def auto_loop():
    states, next_at = {}, {}   # по таймфрейму: {chat_id: {symbol: направление}} и время следующей проверки
    while True:
        try:
            with _subs_lock:
                subs = list(SUBS)
            for tf in list(states):
                if tf not in AUTO_TFS:   # таймфрейм выключили: его «уже отправляли» больше не нужно
                    del states[tf]
                    next_at.pop(tf, None)
            if subs or wants_market():   # автоторговля и демо-счёт работают и без подписчиков на авто-сигналы
                now = time.time()
                due = [t for t in AUTO_TFS if now >= next_at.get(t, 0) - 0.5]
                for t in due:
                    next_at[t] = next_check_time(tf=t)
                jobs = [(t, states.setdefault(t, {}), subs) for t in due]
                if len(jobs) == 1:
                    run_check(*jobs[0])
                elif jobs:   # одновременно, чтобы второй таймфрейм не опаздывал из-за первого
                    with ThreadPoolExecutor(max_workers=len(jobs)) as ex:
                        list(ex.map(lambda j: run_check(*j), jobs))
            for state in states.values():
                for chat in list(state):
                    if chat not in SUBS:
                        state.pop(chat, None)
        except Exception:
            log.exception("Ошибка в авто-сигналах")
        # следующая проверка — сразу после ближайшего закрытия свечи, а не «через 5 минут от конца этой»
        due_at = min(next_at.values()) if next_at else next_check_time()
        if _wake.wait(max(1.0, due_at - time.time())):
            next_at.clear()   # разбудили (подписка, новый таймфрейм) — проверить всё сразу
        _wake.clear()


def format_status(chat_id):
    on = chat_id in SUBS
    lines = [f"ℹ️ <b>Состояние бота</b>",
             f"Авто-сигналы: {'🔔 включены' if on else '🔕 выключены — включить: /auto'}",
             f"Режим сигналов: {MODES[MODE]['title']} (сменить: /mode)",
             f"Фильтры: ADX ≥ {ADX_MIN:.0f}" + (" · старший таймфрейм" if MTF_FILTER else "")
             + f" · сила ≥ {MIN_SCORE}/6 · таймфрейм {tfs_label()}",
             f"Проверка рынка — сразу после закрытия свечи. Следующая: {fmt_hms(next_check_time())}"]
    st = LAST_CYCLE
    if not st:
        lines.append("Проверок рынка ещё не было" + ("." if on else " (авто выключено)."))
        return "\n".join(lines)
    ago = int(time.time() - st["time"])
    lines += [
        "", f"<b>Последняя проверка</b> {ago // 60} мин {ago % 60} с назад:",
        f"• пар проверено: {st['pairs'] - st['errors']} из {st['pairs']}"
        + (f" (форекс закрыт: {st['closed']})" if st["closed"] else ""),
        f"• сигналов по индикаторам: {st['raw']}, после фильтров: {st['live']}",
        f"• отправлено: {st['sent']}, уже отправляли ранее: {st['repeat']}, отсеяно по истории: {st['skipped_edge']}",
    ]
    if st.get("lag") is not None:
        lines.append(f"• проверка стартовала через {st['lag']:.0f} с после закрытия свечи"
                     + (f", повторных запросов к источнику: {st['retries']}" if st.get("retries") else ""))
    if st.get("delays"):
        d = st["delays"]
        lines.append(f"• сигналы дошли через {sum(d) / len(d):.0f} с после закрытия свечи"
                     + (f" (самый поздний — {max(d):.0f} с)" if len(d) > 1 else ""))
    if st.get("late"):
        lines.append(f"• запоздавших сигналов (старше {SIGNAL_MAX_DELAY} с после закрытия свечи) не отправлено: {st['late']}")
    if st.get("behind"):
        lines.append(f"• источник не успел отдать свежую свечу по {st['behind']} парам — они пропущены до следующей проверки")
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


def horizon_lines(stats):
    """Раздел /journal «какая экспирация лучше»: доля побед при выходе через 1, 2, 3… свечей по присланным сигналам.
    Бот экспирацию сам не подбирает: на малой выборке «лучший срок» — это шум, поэтому до MIN_TRADES сигналов
    выводов нет, а после — осторожное сравнение с безубытком."""
    rows = [(h, edge(v)) for h, v in sorted(stats.items()) if sum(v[:2])]
    if not rows:
        return []
    size = int(AUTO_TF)
    n_max = max(e["n"] for _, e in rows)
    lines = ["", "<b>⏱ Какая экспирация работает лучше</b> (исход тех же сигналов при выходе через N свечей)"]
    for h, e in rows:
        mark = " ◀ сейчас" if h == EXPIRY_CANDLES else ""
        lines.append(f"• {h} св. ({h * size} мин): {e['rate']:.0f}% из {e['n']} "
                     f"(интервал {e['lo']:.0f}–{e['hi']:.0f}%){mark}")
    if n_max < MIN_TRADES:
        lines.append(f"Сигналов с известным исходом пока {n_max}: для сравнения сроков нужно хотя бы {MIN_TRADES}. "
                     f"Бот ничего не подбирает сам, экспирация остаётся {EXPIRY_CANDLES * size} мин "
                     "(меняется кнопкой «⏱ Экспирация» в меню или командой /expiry).")
        return lines
    best = max(rows, key=lambda r: r[1]["rate"])
    good = [h for h, e in rows if e["verdict"] == "good"]
    if good:
        lines.append(f"Выше безубытка даже по нижней границе интервала — сроки (в свечах): {', '.join(str(h) for h in good)}. "
                     f"Лучшая доля побед у {best[0]} св. Но срок выбирают по тем же данным, на которых его оценивают, "
                     "поэтому часть превосходства случайна: сначала проверьте его на новых сигналах.")
    else:
        lines.append("Ни у одного срока доля побед не доказана выше безубытка: разница между сроками пока в пределах случайности.")
    return lines


SPEED_LAST = 20   # по скольким последним авто-сигналам считается скорость


def _sec_text(sec):
    """«7 с» или «2 мин 27 с»."""
    return f"{int(sec)} с" if sec < 60 else _mmss(sec)


def speed_lines(items):
    """Раздел /journal про скорость сигналов. Авто-сигналы и ручные проверки считаются порознь: ручная проверка
    идёт от закрытия последней свечи до момента, когда вы нажали кнопку, — это минуты, и к скорости бота она не
    относится. Раньше они усреднялись вместе, и казалось, что бот опаздывает на 2–3 минуты."""
    def delays(kind):
        return [e["delay"] for e in items if e.get("kind") == kind and e.get("delay") is not None]

    auto, manual = delays("auto")[-SPEED_LAST:], delays("manual")
    lines = [""]
    if auto:
        lines.append(f"⏱ <b>Скорость авто-сигналов</b> (последние {len(auto)}): в среднем {_sec_text(sum(auto) / len(auto))} "
                     f"после закрытия свечи, самый поздний — {_sec_text(max(auto))}.")
    else:
        lines.append("⏱ Авто-сигналов в журнале пока нет, поэтому скорость бота ещё не измерена.")
    if manual:
        lines.append(f"Ручные проверки (кнопки «Сигнал» и «Скан») сюда не входят: они считаются от закрытия последней "
                     f"свечи до вашего нажатия, в среднем {_sec_text(sum(manual) / len(manual))}. "
                     "Поэтому для точного входа лучше ждать авто-сигнал.")
    lines.append("Результат в журнале считается от закрытия свечи: если вы входили позже, у вас он мог быть другим.")
    return lines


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
    known = [e for e in done if e.get("mode") in MODES]   # в каком режиме пришёл сигнал, записывается с этого обновления
    if len({e["mode"] for e in known}) >= 2:
        by_mode = [x for x in (_tally_line(MODES[k]["title"], [e for e in known if e["mode"] == k]) for k in MODES) if x]
        lines += ["", "<b>По режимам сигналов</b> (строже — точнее? смотрите и на число сделок)"] + by_mode

    lines += horizon_lines(JOURNAL.horizon_stats())

    lines += speed_lines(items)

    icon = {"win": "✅", "loss": "❌", "tie": "➖", "void": "⚪", None: "⏳"}
    lines += ["", "<b>Последние сигналы</b>"]
    for e in items[-5:][::-1]:
        when = datetime.fromtimestamp(e["sent_at"], TZ).strftime("%d.%m %H:%M")
        lines.append(f"{icon[e['result']]} {when} · {e['symbol']} {TF_LABEL.get(e['tf'], e['tf'])} · "
                     f"{'вверх' if e['dir'] == 'BUY' else 'вниз'} {e['score']}/6")
    lines += ["", "<i>Прошлые результаты не гарантируют будущих. Выводы можно делать от ~30 проверенных сделок.</i>"]
    return "\n".join(lines)


def format_breakdown():
    """Результаты журнала по парам и по часам суток (без демо-счёта), с числом сделок."""
    if JOURNAL is None:
        return "📒 Журнал недоступен: рядом с main.py нет файла journal.py."
    done = [e for e in JOURNAL.snapshot() if e["result"] in ("win", "loss", "tie") and e.get("kind") != "paper"]
    if not done:
        return "📊 <b>По парам и часам</b>\nПроверенных сигналов пока нет."

    def row(title, items):
        w, l, _ = _tally(items)
        few = " ⚠️" if w + l < MIN_TRADES else ""
        pct = f"{w / (w + l) * 100:.0f}%" if w + l else "—"
        return f"• {title}: {pct} из {w + l}{few}"

    pairs, hours = {}, {}
    for e in done:
        pairs.setdefault(e["symbol"], []).append(e)
        hour = datetime.fromtimestamp(e["bar_t"] + int(e["tf"]) * 60, TZ).hour
        hours.setdefault(hour, []).append(e)
    lines = ["📊 <b>По парам и часам</b>", "Процент побед и число сделок (без ничьих).", "", "<b>По парам</b>"]
    lines += [row(k, v) for k, v in sorted(pairs.items(), key=lambda x: (-len(x[1]), x[0]))]
    lines += ["", f"<b>По часам</b> (UTC{TZ_OFFSET:+d}, время закрытия свечи сигнала)"]
    lines += [row(f"{h:02d}:00–{h:02d}:59", hours[h]) for h in sorted(hours)]
    lines += ["", f"⚠️ — меньше {MIN_TRADES} сделок, выводы делать нельзя.",
              "<i>Строк много, поэтому часть будет выглядеть хорошо просто случайно. "
              "Высокий процент в прошлом не обещает выигрыш дальше.</i>"]
    return "\n".join(lines)


def journal_keyboard():
    return {"inline_keyboard": [[btn("📊 По парам и часам", "stats")]] + main_menu()["inline_keyboard"]}


# ═════════════════════════ АВТОТОРГОВЛЯ ═════════════════════════

TRADE_CHOICES = {   # ключ кнопки → (настройка, варианты, заголовок, пояснение)
    "amt": ("amount", (10, 25, 50, 100, 250), "💵 Сумма сделки (маржа), USDT",
            "Сколько своих USDT бот вкладывает в одну сделку. У биржи есть минимальный объём ордера: у BTC и ETH он "
            "крупный, и при маленькой сумме бот пропустит эти пары и напишет, сколько нужно."),
    "lev": ("leverage", (1, 2, 3, 5, 10), "⚙️ Плечо",
            "Плечо умножает размер позиции, а с ним и прибыль, и убыток. ×1 — без плеча."),
    "max": ("max_positions", (1, 2, 3, 5, 10), "📊 Максимум открытых позиций",
            "Когда открыто столько сделок, новые сигналы пропускаются."),
    "loss": ("daily_loss", (10, 20, 50, 100, 200), "🛡 Дневной лимит убытка, USDT",
             "Если убыток за сегодня (по всему аккаунту Bybit) дошёл до этой суммы, автоторговля сама выключается."),
    "tp": ("tp", (1, 2), "🎯 Тейк-профит",
           "Тейк 1: прибыль 1.5 ATR при риске 1.5 ATR, срабатывает чаще. "
           "Тейк 2: прибыль 3 ATR при том же риске, срабатывает реже, но выигрыш вдвое больше риска."),
}
TRADE_ICON = {"open": "🟢", "closed": "🏁", "skipped": "⏭", "error": "⚠️", "unknown": "❓", "sending": "⏳"}
_trade_lock = threading.Lock()


def _num(x, default=0.0):
    try:
        return float(x)
    except (TypeError, ValueError):
        return default


def trade_gate(chat_id):
    """Автоторговлей управляет только владелец бота и только в личной переписке. Остальным — понятный отказ."""
    if TRADER is None:
        send(chat_id, "⚠️ Модуль автоторговли не найден: положите файл trader.py рядом с main.py.", main_menu())
        return False
    if chat_id < 0:
        send(chat_id, "🔒 Автоторговля управляется только в личной переписке с ботом.")
        return False
    if not OWNER_ID:
        send(chat_id, "🔒 Автоторговля выключена, пока не задан владелец бота.\n"
                      f"Ваш Telegram ID: <code>{chat_id}</code>. Если вы владелец, допишите в файл .env строку "
                      f"<code>OWNER_ID={chat_id}</code> и перезапустите бота. Как подключить Bybit: /link", main_menu())
        return False
    if chat_id != OWNER_ID:
        send(chat_id, "🔒 Автоторговля доступна только владельцу бота.", main_menu())
        return False
    return True


def notify_owner(text, keyboard=None):
    if OWNER_ID:
        send(OWNER_ID, text, keyboard)


def trade_line(t):
    """Одна строка в списке последних сигналов, по которым бот торговал или не торговал."""
    when = datetime.fromtimestamp(t.get("at", 0), TZ).strftime("%d.%m %H:%M")
    side = "LONG" if t.get("dir") == "BUY" else "SHORT"
    st = t.get("status")
    if st == "open":
        what = "сделка открыта"
    elif st == "closed":
        pnl = t.get("pnl")
        what = ("закрыта, результат не получен" if pnl is None
                else f"закрыта: {'✅' if pnl > 0 else '❌' if pnl < 0 else '➖'} {pnl:+.2f} USDT")
    else:
        what = {"skipped": "пропущено", "error": "ошибка", "unknown": "неясно", "sending": "отправляется"}.get(st, str(st))
        if t.get("reason"):
            what += ": " + escape(str(t["reason"])[:90])
    return f"{TRADE_ICON.get(st, '•')} {when} {escape(str(t.get('symbol', '')))} {side} — {what}"


def today_line():
    """Результат за сегодня по аккаунту Bybit (запрос к бирже; при сбое — причина)."""
    try:
        return f"📅 Закрыто сегодня по аккаунту: <b>{TRADER.today_pnl():+.2f} USDT</b>"
    except trader.TradeError as e:
        return f"📅 Результат за сегодня получить не удалось: {escape(str(e))}"


def exit_minutes():
    """Через сколько минут после закрытия сигнальной свечи наступает выход по времени."""
    return int(AUTO_TF) * EXPIRY_CANDLES


def time_exit_line():
    if TRADER.settings["time_exit"]:
        return (f"⏱ Выход по времени: <b>включён</b> — если стоп-лосс и тейк-профит не сработали, позиция закрывается "
                f"рыночным ордером в момент экспирации сигнала (через {exit_minutes()} мин после закрытия свечи)")
    return "⏱ Выход по времени: выключен — позиция держится до стоп-лосса или тейк-профита"


def trade_text():
    s = TRADER.settings
    on = TRADER.enabled
    lines = ["🤖 <b>Автоторговля · Bybit</b>",
             "Статус: " + ("✅ <b>ВКЛЮЧЕНА</b>" if on else "⏸ выключена"),
             "Счёт: " + ("🎮 демо Bybit (виртуальные деньги)" if TRADER.demo else
                         "🧪 тестовая сеть (виртуальные деньги)" if TRADER.testnet else "💰 реальный"), ""]
    if not TRADER.configured:
        lines += ["⚠️ Ключи Bybit не заданы. Как подключить: /link", ""]
    lines += [
        f"💵 Сумма сделки (маржа): <b>{s['amount']:g} USDT</b>",
        f"⚙️ Плечо: <b>×{s['leverage']}</b>, размер позиции ≈ {s['amount'] * s['leverage']:g} USDT",
        f"📊 Максимум открытых позиций: <b>{s['max_positions']}</b>",
        f"🛡 Дневной лимит убытка: <b>{s['daily_loss']:g} USDT</b> (потом автоторговля сама выключится)",
        f"🎯 Тейк-профит: <b>тейк {s['tp']}</b> ({trader.TP_ATR[s['tp']]:g} ATR), стоп-лосс {trader.SL_ATR:g} ATR",
        time_exit_line(), "",
        f"Торгует только по свежим авто-сигналам Bybit в текущем режиме ({MODES[MODE]['short']}: сила ≥ {MIN_SCORE}/6, "
        f"ADX ≥ {ADX_MIN:.0f}), пропуская пары, где история в минусе. Работает независимо от /auto. "
        "Стоп-лосс и тейк-профит стоят на бирже и сработают, даже если бот или телефон выключены.",
    ]
    if TRADER.configured:
        lines += ["", today_line()]
    recent = TRADER.recent(5)
    if recent:
        lines += ["", "<b>Последние сигналы для торговли</b>"] + [trade_line(t) for t in recent]
    lines += ["", "<i>Это реальные деньги. Бот не гарантирует прибыль: сколько сигналов выигрывает, "
                  "пока неизвестно, смотрите /journal.</i>"]
    return "\n".join(lines)


def trade_keyboard():
    first = btn("⏹ Выключить", "trade:off") if TRADER.enabled else btn("▶️ Включить", "trade:on")
    return {"inline_keyboard": [
        [first],
        [btn("💵 Сумма", "trade:set:amt"), btn("⚙️ Плечо", "trade:set:lev"), btn("📊 Позиций", "trade:set:max")],
        [btn("🛡 Лимит убытка", "trade:set:loss"), btn("🎯 Тейк", "trade:set:tp")],
        [btn("⏱ Выход по времени: " + ("✅ вкл" if TRADER.settings["time_exit"] else "выкл"), "trade:tx")],
        [btn("📋 Открытые позиции", "trade:pos"), btn("🔄 Обновить", "trade")],
        [btn("🔗 Подключение рынков", "link"), btn("🏠 Меню", "menu:main")],
    ]}


def choice_label(key, v):
    return {"lev": f"×{v}", "tp": f"Тейк {v}"}.get(key, f"{v:g}" if isinstance(v, float) else str(v))


def choice_text(key):
    name, _, title, hint = TRADE_CHOICES[key]
    cur = TRADER.settings[name]
    return (f"{title}\nСейчас: <b>{choice_label(key, cur)}</b>\n\n{hint}\n\n"
            f"Своё значение: <code>/trade {key} 15</code>")


def choice_keyboard(key):
    name, options, _, _ = TRADE_CHOICES[key]
    cur = TRADER.settings[name]
    row = [btn(("✅ " if cur == v else "") + choice_label(key, v), f"trade:set:{key}:{v}") for v in options]
    return {"inline_keyboard": [row, [btn("⬅️ Назад", "trade"), btn("🏠 Меню", "menu:main")]]}


def confirm_text():
    s = TRADER.settings
    where = ("на <b>ДЕМО-счёте</b> Bybit (виртуальные деньги)" if TRADER.demo else
             "на <b>ТЕСТОВОЙ сети</b> Bybit (виртуальные деньги)" if TRADER.testnet else "на <b>РЕАЛЬНОМ</b> счёте Bybit")
    return (f"⚠️ <b>Включить автоторговлю?</b>\n\nБот сам будет открывать сделки {where} по авто-сигналам:\n"
            f"• {s['amount']:g} USDT × плечо {s['leverage']} на сделку, до {s['max_positions']} позиций одновременно\n"
            f"• стоп-лосс {trader.SL_ATR:g} ATR и тейк-профит {trader.TP_ATR[s['tp']]:g} ATR ставятся на бирже вместе с ордером\n"
            f"• при убытке {s['daily_loss']:g} USDT за день автоторговля выключится сама\n"
            + ((f"• если стоп-лосс и тейк-профит не сработали, бот сам закроет позицию рыночным ордером через "
                f"{exit_minutes()} мин после закрытия свечи (выход по времени)\n") if s["time_exit"] else "")
            + "\n"
            "Доля выигрышных сигналов пока не доказана (журнал /journal ещё копит статистику). "
            "Вы можете потерять вложенные деньги.\n"
            "Выключить можно в любой момент; уже открытые позиции останутся со своими стоп-лоссом и тейк-профитом.")


def confirm_keyboard():
    return {"inline_keyboard": [[btn("✅ Да, включить", "trade:on_yes")], [btn("Отмена", "trade")]]}


def format_positions(rows):
    if not rows:
        return "📋 <b>Открытые позиции</b>\nСейчас нет."
    lines = ["📋 <b>Открытые позиции</b>"]
    for p in rows:
        long = p.get("side") == "Buy"
        pnl = _num(p.get("unrealisedPnl"))
        sl, tp = _num(p.get("stopLoss")), _num(p.get("takeProfit"))
        lines.append(f"{'🟢 LONG' if long else '🔴 SHORT'} <b>{escape(str(p.get('symbol', '')))}</b> · объём {escape(str(p.get('size')))}"
                     f" · ×{escape(str(p.get('leverage', '?')))}")
        lines.append(f"   вход {fmt_price(_num(p.get('avgPrice')))} → сейчас {fmt_price(_num(p.get('markPrice')))} · "
                     f"{pnl:+.2f} USDT · 🛑 {fmt_price(sl) if sl else '—'} · 🎯 {fmt_price(tp) if tp else '—'}")
    lines += ["", "Позиции закрываются по стоп-лоссу или тейк-профиту на бирже"
              + (" либо ботом по времени (выход по времени включён)" if TRADER.settings["time_exit"] else "")
              + ". Вручную закрыть можно в приложении Bybit."]
    return "\n".join(lines)


def format_trade_opened(rec):
    buy = rec["dir"] == "BUY"
    return (f"🤖 <b>Сделка открыта</b>\n{'🟢 LONG' if buy else '🔴 SHORT'} <b>{escape(rec['symbol'])}</b> · "
            f"{TF_LABEL.get(rec['tf'], rec['tf'])} · сила {rec['score']}/6\n"
            f"Вход по рынку ≈ {fmt_price(rec['entry'])} · объём {rec['qty']} "
            f"({rec['amount']:g} USDT × плечо {rec['leverage']})\n"
            f"🛑 Стоп-лосс: {rec['sl']}\n🎯 Тейк-профит: {rec['tp']}\n"
            "Стоп-лосс и тейк-профит уже стоят на бирже."
            + (f"\n⏱ Если они не сработают, бот закроет позицию по времени в {fmt_hms(rec['exit_at'])}."
               if rec.get("exit_at") and TRADER is not None and TRADER.settings["time_exit"] else ""))


def format_trade_closed(rec):
    buy = rec["dir"] == "BUY"
    head = f"{'🟢 LONG' if buy else '🔴 SHORT'} <b>{escape(rec['symbol'])}</b>"
    pnl = rec.get("pnl")
    if pnl is None:
        by_time = "\n⏱ Закрыта ботом по времени." if rec.get("exit_state") == "filled" else ""
        return f"🏁 <b>Сделка закрыта</b>\n{head}{by_time}\nРезультат получить не удалось, смотрите в приложении Bybit."
    icon, word = ("✅", "прибыль") if pnl > 0 else ("❌", "убыток") if pnl < 0 else ("➖", "ноль")
    out = f" → {fmt_price(rec['exit'])}" if rec.get("exit") else ""
    by_time = "⏱ Закрыта ботом по времени (срок экспирации сигнала).\n" if rec.get("exit_state") == "filled" else ""
    return (f"{icon} <b>Сделка закрыта: {word} {pnl:+.2f} USDT</b>\n{head} · вход ≈ {fmt_price(rec['entry'])}{out}\n"
            f"{by_time}Результат по данным Bybit (комиссии могут быть учтены не полностью).")


def key_report(info):
    """Текст проверки подключения Bybit для кнопки «Проверить»."""
    lines = ["🔌 <b>Проверка Bybit</b>",
             "Счёт: " + ("🎮 демо Bybit" if info.get("demo") else "🧪 тестовая сеть" if info["testnet"] else "💰 реальный")]
    if not info["configured"]:
        return "\n".join(lines + ["❌ Ключи не заданы: допишите BYBIT_API_KEY и BYBIT_API_SECRET в .env и перезапустите бота."])
    if info.get("error"):
        return "\n".join(lines + [f"❌ Не получилось: {escape(info['error'])}"])
    if info.get("demo"):
        return "\n".join(lines + ["✅ Связь с демо-счётом есть, ключ принят",
                                  f"💰 Баланс USDT: капитал {info['equity']:.2f}, свободно {info['available']:.2f}"])
    k = info["key"]
    lines.append("✅ Связь с биржей есть, ключ принят")
    if k["read_only"]:
        lines.append("❌ Ключ только для чтения: торговать им нельзя. Создайте ключ с правом на ордера.")
    elif k["can_trade"] is False:
        lines.append("❌ У ключа нет права «Контракты: ордера и позиции».")
    elif k["can_trade"]:
        lines.append("✅ Право торговли контрактами есть")
    else:
        lines.append("❔ Права торговли определить не удалось")
    if k["can_withdraw"]:
        lines.append("⚠️ <b>У ключа включён вывод средств.</b> Создайте новый ключ без этого права: "
                     "если файл .env попадёт в чужие руки, деньги можно будет вывести.")
    elif k["can_withdraw"] is False:
        lines.append("✅ В ответе Bybit права вывода средств нет (на всякий случай проверьте и в настройках ключа на сайте Bybit)")
    lines.append("🔒 Привязка к IP: " + ("нет (любой адрес)" if k["ips"] in ("", "*") else escape(k["ips"])))
    if k["expires"]:
        lines.append(f"⏳ Ключ действует до: {escape(str(k['expires']))}")
    lines.append(f"💰 Баланс USDT: капитал {info['equity']:.2f}, свободно {info['available']:.2f}")
    return "\n".join(lines)


def link_text(chat_id):
    key_ok = TRADER is not None and TRADER.configured
    if not OWNER_ID:
        owner = f"❌ не задан. Допишите в .env строку <code>OWNER_ID={chat_id}</code> (это ваш ID)"
    elif chat_id == OWNER_ID:
        owner = "✅ задан, это вы"
    else:
        owner = "✅ задан"
    return (
        "🔗 <b>Подключение рынков</b>\n\n"
        "<b>Bybit</b> — сигналы и автоторговля\n"
        f"Ключ API: {'✅ найден в .env' if key_ok else '❌ не задан'}\n"
        f"Счёт: {'🎮 демо (BYBIT_DEMO=1)' if BYBIT_DEMO else '🧪 тестовая сеть (BYBIT_TESTNET=1)' if BYBIT_TESTNET else '💰 реальный'}\n"
        f"Владелец бота: {owner}\n\n"
        "<b>Pocket Option</b> — только сигналы\n"
        "У Pocket Option нет официального API для торговли, поэтому бот там сделок не открывает: "
        "сигнал приходит в чат, сделку вы открываете сами. Вместо автоторговли есть виртуальный демо-счёт: /demo.\n\n"
        "<b>Как подключить Bybit</b>\n"
        "1. Bybit → профиль → API → создать ключ (системный).\n"
        "2. Права: только «Контракты: ордера и позиции». <b>Вывод средств не включайте.</b>\n"
        "3. В Termux откройте файл: <code>nano ~/bot/.env</code> и допишите строки:\n"
        "<code>BYBIT_API_KEY=ваш_ключ\nBYBIT_API_SECRET=ваш_секрет\nOWNER_ID=ваш_id</code>\n"
        "4. Перезапустите бота и нажмите «Проверить подключение».\n\n"
        "<b>Демо-счёт Bybit (без настоящих денег)</b>: ключ создаётся внутри режима «Демо-трейдинг», "
        "а в .env добавляется строка <code>BYBIT_DEMO=1</code>.\n\n"
        "Ключи вводите только в .env, никогда не присылайте их в чат: переписка остаётся у Telegram."
    )


def link_keyboard():
    return {"inline_keyboard": [
        [btn("🔌 Проверить подключение", "link:test")],
        [btn("🤖 Автоторговля", "trade"), btn("🏠 Меню", "menu:main")],
    ]}


def do_link(chat_id, test=False):
    if TRADER is None or chat_id < 0:
        trade_gate(chat_id)
        return
    if not OWNER_ID and not test:
        send(chat_id, link_text(chat_id), link_keyboard())   # пока владелец не задан, инструкцию видят все: секретов в ней нет
        return
    if not trade_gate(chat_id):
        return
    if test:
        typing(chat_id)
        send(chat_id, key_report(TRADER.check_connection()), link_keyboard())
    else:
        send(chat_id, link_text(chat_id), link_keyboard())


def show_trade(chat_id, note=""):
    typing(chat_id)
    send(chat_id, (note + "\n\n" if note else "") + trade_text(), trade_keyboard())


def do_trade(chat_id, args=()):
    """Панель автоторговли; /trade amt 15 — своё значение настройки."""
    if not trade_gate(chat_id):
        return
    if args and args[0].lower() in ("exit", "tx", "выход"):
        do_trade_exit(chat_id, args[1] if len(args) > 1 else None)
        return
    if args and args[0].lower() in TRADE_CHOICES:
        key = args[0].lower()
        if len(args) < 2:
            send(chat_id, choice_text(key), choice_keyboard(key))
            return
        do_trade_set(chat_id, key, args[1].replace(",", "."))
        return
    show_trade(chat_id)


def do_trade_set(chat_id, key, raw):
    name = TRADE_CHOICES[key][0]
    try:
        value = TRADER.set(name, raw)
    except ValueError as e:
        send(chat_id, f"⚠️ Не подходит: {escape(str(e))}.", choice_keyboard(key))
        return
    log.info("Автоторговля: %s = %s (чат %s)", name, value, chat_id)
    note = f"✅ {TRADE_CHOICES[key][2]}: <b>{choice_label(key, value)}</b>"
    if name in ("amount", "leverage") and TRADER.settings["amount"] * TRADER.settings["leverage"] < 5:
        note += "\n⚠️ Позиция получается меньше примерно 5 USDT: биржа может отказать в ордере."
    show_trade(chat_id, note)


def do_trade_exit(chat_id, raw=None):
    """Выход по времени: без аргумента переключает, «/trade exit on|off» задаёт явно."""
    try:
        value = (not TRADER.settings["time_exit"]) if raw is None else TRADER.clean("time_exit", raw)
    except ValueError:
        send(chat_id, "⚠️ Напишите /trade exit on или /trade exit off.", trade_keyboard())
        return
    TRADER.set("time_exit", value)
    log.info("Автоторговля: выход по времени %s (чат %s)", "включён" if value else "выключен", chat_id)
    if value:
        note = (f"✅ <b>Выход по времени включён.</b> Позиция, у которой стоп-лосс и тейк-профит не сработали, закроется "
                f"рыночным ордером через {exit_minutes()} мин после закрытия сигнальной свечи. Касается и уже открытых "
                "сделок, открытых этой версией бота.")
    else:
        note = "⏸ <b>Выход по времени выключен.</b> Позиции держатся до стоп-лосса или тейк-профита."
    show_trade(chat_id, note)


def do_trade_callback(chat_id, rest):
    if not trade_gate(chat_id):
        return
    parts = rest.split(":")
    action = parts[0]
    if action == "":
        show_trade(chat_id)
    elif action == "set" and len(parts) >= 2 and parts[1] in TRADE_CHOICES:
        key = parts[1]
        if len(parts) >= 3:
            do_trade_set(chat_id, key, parts[2])
        else:
            send(chat_id, choice_text(key), choice_keyboard(key))
    elif action == "tx":
        do_trade_exit(chat_id)
    elif action == "off":
        TRADER.set("enabled", False)
        log.info("Автоторговля выключена (чат %s)", chat_id)
        show_trade(chat_id, "⏸ Автоторговля выключена. Новых сделок не будет.")
    elif action == "on":
        if not TRADER.configured:
            send(chat_id, "⚠️ Сначала подключите ключи Bybit.\n\n" + link_text(chat_id), link_keyboard())
        else:
            send(chat_id, confirm_text(), confirm_keyboard())
    elif action == "on_yes":
        typing(chat_id)
        info = TRADER.check_connection()
        if info.get("error") or not info.get("configured"):
            send(chat_id, "❌ Не включаю: проверка подключения не прошла.\n\n" + key_report(info), link_keyboard())
            return
        k = info["key"]
        if k["read_only"] or k["can_trade"] is False:
            send(chat_id, "❌ Не включаю: у ключа нет права торговли.\n\n" + key_report(info), link_keyboard())
            return
        TRADER.set("enabled", True)
        log.info("Автоторговля ВКЛЮЧЕНА (чат %s, %s)", chat_id, TRADER.account)
        note = "✅ <b>Автоторговля включена.</b> Новые сделки появятся по свежим сильным сигналам."
        if info["available"] < TRADER.settings["amount"]:
            note += (f"\n⚠️ Свободно {info['available']:.2f} USDT, а сумма сделки {TRADER.settings['amount']:g}: "
                     "пополните счёт, иначе сделки будут пропускаться.")
        if k["can_withdraw"]:
            note += "\n⚠️ У ключа включён вывод средств, лучше заменить его на ключ без этого права (/link)."
        show_trade(chat_id, note)
    elif action == "pos":
        typing(chat_id)
        try:
            send(chat_id, format_positions(TRADER.positions()), trade_keyboard())
        except trader.TradeError as e:
            send(chat_id, f"⚠️ Не удалось получить позиции: {escape(str(e))}", trade_keyboard())


def is_fresh_signal(r):
    """Сигнал появился на последней закрытой свече, а не тянется с прошлых. Торгуем только такие: это же защищает от
    повторных входов в один и тот же сигнал, а после перезапуска бота — от входа по уже устаревшему."""
    c = r["cd"]["c"]
    i = len(c) - 2
    if i < 1:
        return True
    ev = evaluate(r["ind"], i)
    if ev is None:
        return True
    d = direction(ev["score"])
    return not (d == r["dir"] and check_filters(r["ind"], i, d, r["tf"])[0])


def trade_signal(r):
    cd = r["cd"]
    return {"id": f"{r['symbol']}|{r['tf']}|{cd['t'][-1]}|{r['dir']}", "symbol": r["symbol"], "dir": r["dir"],
            "tf": r["tf"], "score": abs(r["ev"]["score"]), "price": cd["last"], "atr": r["ev"]["atr"],
            "closed_at": r["closed_at"], "exit_at": r["closed_at"] + int(r["tf"]) * 60 * EXPIRY_CANDLES}


def trade_candidates(results):
    """Сигналы цикла, по которым можно торговать: Bybit, не закрыт рынок, история пары не в минусе, сигнал свежий."""
    out = []
    for r in results:
        if r["source"] != "bybit" or r["dir"] == "WAIT" or r["stale"]:
            continue
        if r.get("edge", {}).get("skip") or not is_fresh_signal(r):
            continue
        out.append(trade_signal(r))
    return out


_trading_lock = threading.Lock()


def run_trading(results):
    with _trading_lock:
        _run_trading(results)


def _run_trading(results):
    """Открывает сделки по сигналам цикла и сообщает владельцу. Работает в отдельном потоке, чтобы не задерживать чаты."""
    if TRADER is None:
        return
    try:
        with _trade_lock:
            errors = []
            for sig in trade_candidates(results):
                if not TRADER.enabled:
                    break
                try:
                    out = TRADER.try_open(sig)
                except Exception:
                    log.exception("Автоторговля: сбой при открытии %s", sig["id"])
                    errors.append(f"{sig['symbol']}: внутренняя ошибка, подробности в логе бота")
                    continue
                st = out["status"]
                if st == "duplicate":
                    continue
                log.info("Автоторговля %s: %s%s", sig["id"], st, f" ({out['reason']})" if out.get("reason") else "")
                if st == "opened":
                    notify_owner(format_trade_opened(out["trade"]), trade_keyboard())
                elif st in ("error", "unknown"):
                    errors.append(f"{sig['symbol']}: {escape(out['reason'])}")
                elif out.get("limit"):
                    notify_owner("🛑 <b>Автоторговля выключена:</b> " + escape(out["reason"]), trade_keyboard())
            if errors:
                notify_owner("⚠️ <b>Автоторговля: сделки не открыты</b>\n" + "\n".join(errors[:8]))
    except Exception:
        log.exception("Ошибка автоторговли")


def check_daily_limit():
    """Выключает автоторговлю, если убыток за день дошёл до лимита (проверка раз в минуту, помимо проверки перед сделкой)."""
    pnl = TRADER.today_pnl()
    limit = TRADER.settings["daily_loss"]
    if pnl <= -limit:
        TRADER.set("enabled", False)
        log.warning("Автоторговля выключена: убыток за день %.2f при лимите %.2f", pnl, limit)
        notify_owner(f"🛑 <b>Автоторговля выключена:</b> убыток за сегодня {pnl:+.2f} USDT дошёл до лимита {limit:g}.",
                     trade_keyboard())


def handle_time_exits():
    """Закрывает по времени сделки, у которых вышел срок, и сообщает владельцу только о проблемах: об успешном закрытии
    он узнает из обычного сообщения «Сделка закрыта». Возвращает события trader.close_due."""
    events = TRADER.close_due()
    for ev in events:
        t, kind = ev["trade"], ev["event"]
        name = f"{'LONG' if t['dir'] == 'BUY' else 'SHORT'} {escape(t['symbol'])}"
        why = escape(ev.get("reason", ""))
        if kind == "retry":
            notify_owner(f"⚠️ <b>Не получается закрыть по времени</b> {name}: {why}. Пробую ещё раз; "
                         "стоп-лосс и тейк-профит на бирже на месте.")
        elif kind == "failed":
            notify_owner(f"🛑 <b>Не удалось закрыть по времени</b> {name}: {why}. Позиция осталась со стоп-лоссом и "
                         "тейк-профитом на бирже. Закройте её вручную в приложении Bybit, если нужно.", trade_keyboard())
        elif kind == "foreign":
            notify_owner(f"ℹ️ <b>По времени не закрываю</b> {name}: {why}. Это могла быть ваша ручная сделка, поэтому бот её не трогает.")
    return events


def report_closed():
    for t in TRADER.sync_closed():
        notify_owner(format_trade_closed(t), trade_keyboard())


TRADE_TICK = 5      # как часто trade_loop проверяет срок выхода по времени, секунд (к бирже ходит, только когда срок наступил)
TRADE_SLOW = 60     # как часто trade_loop делает остальные проверки (закрытые сделки, дневной лимит), секунд


def trade_loop():
    """Каждые несколько секунд закрывает по времени сделки, у которых вышел срок; раз в минуту сообщает о закрытых
    сделках, следит за дневным лимитом убытка и предупреждает о неясных ордерах."""
    next_slow = 0.0
    while True:
        now = time.time()
        try:
            if TRADER.configured:
                if any(e["event"] in ("sent", "filled") for e in handle_time_exits()):
                    next_slow = min(next_slow, now + 8)      # скоро спросить у биржи итог закрытой сделки
        except trader.TradeError as e:
            log.warning("Автоторговля, выход по времени: %s", e)
        except Exception:
            log.exception("Ошибка выхода по времени")
        if now >= next_slow:
            try:
                for t in TRADER.pop_unreported():
                    notify_owner(f"❓ <b>Неясно, открылась ли сделка</b> {escape(t['symbol'])}: {escape(t.get('reason', ''))}. "
                                 "Проверьте позиции в приложении Bybit.")
                if TRADER.configured:
                    report_closed()
                    if TRADER.enabled:
                        check_daily_limit()
            except trader.TradeError as e:
                log.warning("Автоторговля: %s", e)
            except Exception:
                log.exception("Ошибка проверки автоторговли")
            next_slow = time.time() + TRADE_SLOW
        time.sleep(TRADE_TICK)


# ═════════════════════════ ВИРТУАЛЬНЫЙ ДЕМО-СЧЁТ ═════════════════════════

PAPER_STAKES = (1, 5, 10, 25, 50, 100)
PAPER_STARTS = (100, 500, 1000, 5000, 10000)
PAPER_ICON = {None: "⏳", "win": "✅", "loss": "❌", "tie": "➖", "void": "❔"}
PAPER_MAX_LINES = 15


def paper_can_edit(chat_id):
    """Демо-счёт виртуальный, поэтому смотреть его может любой. Менять: владелец, а пока владелец не задан — любой."""
    return not OWNER_ID or chat_id == OWNER_ID


def paper_gate(chat_id):
    if PAPER is None:
        send(chat_id, "⚠️ Демо-счёт недоступен: положите файлы paper.py и journal.py рядом с main.py.", main_menu())
        return False
    return True


def paper_edit_gate(chat_id):
    if not paper_can_edit(chat_id):
        send(chat_id, "🔒 Менять демо-счёт может только владелец бота. Смотреть его можно: /demo", main_menu())
        return False
    return True


def paper_bet_pnl(e):
    stake, pay = e.get("stake", 0.0), e.get("payout", PAYOUT)
    return stake * pay / 100 if e["result"] == "win" else -stake if e["result"] == "loss" else 0.0


def paper_bet_line(e):
    d = "вверх" if e["dir"] == "BUY" else "вниз"
    head = f"{PAPER_ICON.get(e['result'], '•')} {escape(e['symbol'])} {TF_LABEL.get(e['tf'], e['tf'])} · {d} {e['score']}/6 · ставка {e.get('stake', 0):g} $"
    if e["result"] is None:
        until = datetime.fromtimestamp(e["bar_t"] + (e["exp"] + 1) * int(e["tf"]) * 60, TZ).strftime("%H:%M")
        return head + f" · итог около {until}"
    if e["result"] == "void":
        return head + " · не удалось проверить, ставка возвращена"
    return head + f" · {paper_bet_pnl(e):+.2f} $"


def paper_text(chat_id):
    s, st = PAPER.settings, PAPER.stats()
    ret = st["pnl"] / st["start"] * 100 if st["start"] else 0.0
    lines = ["🎮 <b>Демо-счёт Pocket Option</b> · виртуальный",
             "Статус: " + ("✅ <b>ВКЛЮЧЁН</b>, бот сам ставит по каждому новому сигналу" if PAPER.enabled else "⏸ выключен"),
             "Итоги ставок в этот чат: " + ("🔔 приходят" if chat_id in s["chats"] else "🔕 не приходят"), "",
             f"💰 Баланс: <b>{st['equity']:,.2f} $</b> (старт {st['start']:,.0f} $, {st['pnl']:+,.2f} $, {ret:+.1f}%)"]
    if st["pending"]:
        lines.append(f"⏳ Сейчас идёт ставок: {st['pending']} на {st['reserved']:,.2f} $, свободно {st['free']:,.2f} $")
    lines.append(f"Ставка: <b>{s['stake']:g} $</b> · выплата {PAYOUT:g}% (ставки окупаются, если побед больше {st['be']:.1f}%)")
    if PAPER.note:
        lines.append("⚠️ " + escape(PAPER.note))
    if st["n"] or st["ties"]:
        w, l, t = st["wins"], st["losses"], st["ties"]
        lines += ["", f"📊 Закрыто ставок: {w + l + t}: {w}✅ {l}❌" + (f" {t}➖" if t else "")]
        if st["n"]:
            lines[-1] += f" · побед {st['rate']:.0f}% (интервал {st['lo']:.0f}–{st['hi']:.0f}%)"
        if st["n"] < MIN_TRADES:
            lines.append(f"Ставок пока мало для выводов: нужно хотя бы {MIN_TRADES}.")
        elif st["lo"] > st["be"]:
            lines.append("Доля побед выше безубытка даже по нижней границе интервала.")
        elif st["hi"] < st["be"]:
            lines.append("⚠️ Доля побед ниже безубытка даже по верхней границе интервала: на этих правилах пока в минусе.")
        else:
            lines.append("Интервал накрывает безубыток: сказать, в плюсе правила или в минусе, пока нельзя.")
    recent = PAPER.recent(5)
    if recent:
        lines += ["", "<b>Последние ставки</b>"] + [paper_bet_line(e) for e in recent]
    lines += ["", "<i>Это не настоящие деньги и не настоящий счёт. Условия идеальные: ставка открывается в момент сигнала, "
                  "без задержки и проскальзывания, поэтому на настоящем счёте результат будет хуже.</i>"]
    return "\n".join(lines)


def paper_keyboard(chat_id):
    rows = []
    if paper_can_edit(chat_id):
        rows.append([btn("⏹ Выключить", "paper:off") if PAPER.enabled else btn("▶️ Включить", "paper:on")])
        rows.append([btn("💵 Ставка", "paper:set:stake"), btn("🔄 Сбросить счёт", "paper:reset")])
    rows.append([btn("🔕 Итоги сюда: выключить" if chat_id in PAPER.settings["chats"] else "🔔 Итоги сюда: включить", "paper:notify")])
    rows.append([btn("🔄 Обновить", "paper"), btn("🏠 Меню", "menu:main")])
    return {"inline_keyboard": rows}


def show_paper(chat_id, note=""):
    send(chat_id, (note + "\n\n" if note else "") + paper_text(chat_id), paper_keyboard(chat_id))


def paper_stake_screen(chat_id):
    cur = PAPER.settings["stake"]
    row = [btn(("✅ " if cur == v else "") + f"{v} $", f"paper:set:stake:{v}") for v in PAPER_STAKES]
    send(chat_id, f"💵 <b>Ставка демо-счёта</b>\nСейчас: <b>{cur:g} $</b>\n\nСколько бот ставит на каждый сигнал. "
                  "Своё значение: <code>/demo stake 15</code>",
         {"inline_keyboard": [row[:3], row[3:], [btn("⬅️ Назад", "paper"), btn("🏠 Меню", "menu:main")]]})


def paper_reset_screen(chat_id):
    st = PAPER.stats()
    row = [btn(f"{v:,}".replace(",", " ") + " $", f"paper:reset_to:{v}") for v in PAPER_STARTS]
    send(chat_id, "🔄 <b>Сбросить демо-счёт?</b>\nИстория ставок и статистика начнутся заново с выбранного баланса. "
                  f"Сейчас на счёте {st['equity']:,.2f} $.\n\nСвой баланс: <code>/demo reset 750</code>",
         {"inline_keyboard": [row[:3], row[3:], [btn("Отмена", "paper")]]})


def do_paper_set(chat_id, name, raw):
    try:
        v = PAPER.set(name, raw)
    except ValueError as e:
        send(chat_id, f"⚠️ Не подходит: {escape(str(e))}.")
        return
    log.info("Демо-счёт: %s = %s (чат %s)", name, v, chat_id)
    show_paper(chat_id, f"✅ Ставка: <b>{v:g} $</b>")


def do_paper_reset(chat_id, raw):
    try:
        v = PAPER.reset(raw)
    except ValueError as e:
        send(chat_id, f"⚠️ Не подходит: {escape(str(e))}.")
        return
    log.info("Демо-счёт сброшен: старт %s (чат %s)", v, chat_id)
    show_paper(chat_id, f"🔄 Счёт сброшен: стартовый баланс <b>{v:,.0f} $</b>")


def do_paper(chat_id, args=()):
    """/demo — панель. /demo on|off, /demo stake 15, /demo reset 750 — для того, кто может менять счёт."""
    if not paper_gate(chat_id):
        return
    cmd = args[0].lower() if args else ""
    if cmd in ("on", "off", "stake", "reset"):
        if not paper_edit_gate(chat_id):
            return
        if cmd in ("on", "off"):
            do_paper_callback(chat_id, cmd)
        elif cmd == "stake" and len(args) >= 2:
            do_paper_set(chat_id, "stake", args[1].replace(",", "."))
        elif cmd == "reset" and len(args) >= 2:
            do_paper_reset(chat_id, args[1].replace(",", "."))
        elif cmd == "stake":
            paper_stake_screen(chat_id)
        else:
            paper_reset_screen(chat_id)
        return
    show_paper(chat_id)


def do_paper_callback(chat_id, rest):
    if not paper_gate(chat_id):
        return
    parts = rest.split(":")
    action = parts[0]
    if action == "":
        show_paper(chat_id)
    elif action == "notify":
        on = PAPER.toggle_chat(chat_id)
        show_paper(chat_id, "🔔 Итоги ставок будут приходить в этот чат." if on else "🔕 Итоги ставок в этот чат больше не приходят.")
    elif not paper_edit_gate(chat_id):
        return
    elif action == "on":
        PAPER.set("enabled", True)
        if chat_id not in PAPER.settings["chats"]:
            PAPER.toggle_chat(chat_id)
        log.info("Демо-счёт включён (чат %s)", chat_id)
        _wake.set()    # сразу проверить рынок, не дожидаясь следующего цикла
        show_paper(chat_id, "✅ Демо-счёт включён. Ставки появятся по новым сигналам, итоги придут в этот чат.")
    elif action == "off":
        PAPER.set("enabled", False)
        log.info("Демо-счёт выключен (чат %s)", chat_id)
        show_paper(chat_id, "⏸ Демо-счёт выключен. Новых ставок не будет, идущие досчитаются.")
    elif action == "set" and parts[1:2] == ["stake"]:
        if len(parts) >= 3:
            do_paper_set(chat_id, "stake", parts[2])
        else:
            paper_stake_screen(chat_id)
    elif action == "reset":
        paper_reset_screen(chat_id)
    elif action == "reset_to" and len(parts) >= 2:
        do_paper_reset(chat_id, parts[1])


def paper_candidates(results):
    """Сигналы цикла для виртуальных ставок: те же, что получает пользователь (рынок открыт, история пары не в минусе),
    и только свежие: сигнал появился на последней закрытой свече."""
    return [r for r in results if r["dir"] != "WAIT" and not r["stale"]
            and not r.get("edge", {}).get("skip") and is_fresh_signal(r)]


def run_paper(results):
    """Открывает виртуальные ставки по сигналам цикла. Сети здесь нет, только запись в файл. Возвращает число ставок."""
    if PAPER is None or not PAPER.enabled:
        return 0
    opened = 0
    for r in paper_candidates(results):
        try:
            status, info = PAPER.open_bet(r)
        except Exception:
            log.exception("Демо-счёт: сбой при открытии ставки %s", r.get("symbol"))
            continue
        if status == "opened":
            opened += 1
            log.info("Демо-ставка: %s %s %s", r["symbol"], r["dir"], r["tf"])
        elif status == "skipped":
            log.info("Демо-ставка %s пропущена: %s", r["symbol"], info)
    return opened


def format_paper_results(entries, st):
    lines = ["🎮 <b>Итоги демо-ставок</b>"]
    for e in entries:
        when = datetime.fromtimestamp(e["sent_at"], TZ).strftime("%H:%M")
        word = {"win": "выигрыш", "loss": "проигрыш", "tie": "ничья"}[e["result"]]
        pnl = paper_bet_pnl(e)
        lines.append(f"{PAPER_ICON[e['result']]} {escape(e['symbol'])} {TF_LABEL.get(e['tf'], e['tf'])} · "
                     f"{'вверх' if e['dir'] == 'BUY' else 'вниз'} {e['score']}/6 · ставка {e.get('stake', 0):g} $ в {when}: "
                     f"<b>{word}" + (f" {pnl:+.2f} $" if pnl else "") + "</b>")
    lines += ["", f"💰 Баланс: {st['equity']:,.2f} $ ({st['pnl']:+,.2f} $ с начала) — подробнее /demo"]
    return "\n".join(lines)


def notify_paper():
    """Присылает чатам итоги виртуальных ставок. Чатам, которые выключили итоги, ничего не шлёт. Если отправить не вышло
    (нет связи), повторит в следующую минуту."""
    by_chat, silent = {}, []
    wanted = set(PAPER.settings["chats"])
    for chat, e in PAPER.pending_notifications():
        if chat in wanted:
            by_chat.setdefault(chat, []).append(e)
        else:
            silent.append((chat, e["id"]))
    if silent:
        PAPER.mark_notified(silent)
    if not by_chat:
        return 0
    st = PAPER.stats()
    sent = 0
    for chat, items in by_chat.items():
        items.sort(key=lambda e: e["sent_at"])
        for i in range(0, len(items), PAPER_MAX_LINES):
            part = items[i:i + PAPER_MAX_LINES]
            res = send(chat, format_paper_results(part, st))
            if res.get("ok") or res.get("error_code") in (400, 403):
                PAPER.mark_notified([(chat, e["id"]) for e in part])
                sent += bool(res.get("ok"))
            else:
                break
    return sent


def wants_market():
    """Нужно ли проверять рынок, даже если нет подписчиков на авто-сигналы: идёт автоторговля или демо-счёт."""
    return bool(TRADER is not None and TRADER.enabled) or bool(PAPER is not None and PAPER.enabled)


def start_trading():
    """Автоторговля при запуске бота: проверка безопасности, фоновая проверка сделок и сообщение владельцу."""
    if TRADER is None:
        return
    if TRADER.settings["enabled"] and not (OWNER_ID and TRADER.configured):
        TRADER.set("enabled", False)   # без владельца и ключей автоторговлю включённой не оставляем: выключить её было бы некому
        log.warning("Автоторговля выключена: в .env нет OWNER_ID или ключей Bybit")
    threading.Thread(target=trade_loop, daemon=True).start()
    if TRADER.enabled:
        where = "демо Bybit" if TRADER.demo else "тестовая сеть" if TRADER.testnet else "реальный счёт"
        log.info("Автоторговля ВКЛЮЧЕНА (%s)", where)
        notify_owner(f"🤖 Бот запущен, <b>автоторговля включена</b> ({where}). Выключить: /trade", trade_keyboard())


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
        journal_add(res, "manual", chat_id)


def do_analysis(chat_id, symbol, source, tf):
    typing(chat_id)
    try:
        res = analyze(symbol, source, tf)
    except DataError as e:
        send(chat_id, f"⚠️ {escape(str(e))}")
        return
    # expiry=0: разбор — не сделка, отметку экспирации на графике не рисуем
    send_with_chart(chat_id, format_analysis(res), make_chart(res, expiry=0), analysis_keyboard(symbol, tf))


def do_backtest(chat_id, symbol, source, tf):
    typing(chat_id)
    try:
        res = analyze(symbol, source, tf)
    except DataError as e:
        send(chat_id, f"⚠️ {escape(str(e))}")
        return
    send(chat_id, format_backtest(res), signal_keyboard(symbol, tf))


def ai_keyboard():
    pairs = CRYPTO_PAIRS + FOREX_PAIRS
    rows = [[btn(p, f"ai:{p}:{DEFAULT_TF}") for p in pairs[i:i + 3]] for i in range(0, len(pairs), 3)]
    return {"inline_keyboard": rows + [[btn("🏠 Меню", "menu:main")]]}


def ai_ready(chat_id):
    """Можно ли этому чату спрашивать ИИ (запросы платные, поэтому только владельцу). Иначе объясняет почему."""
    if AI is None or not AI.key:
        send(chat_id, "🧠 <b>ИИ-разбор не подключён</b>\n\nНужно добавить в файл .env две строки и перезапустить "
                      "бота:\n<code>GEMINI_API_KEY=ваш_ключ</code>\n<code>OWNER_ID=ваш_ID</code> (узнать: /myid)\n\n"
                      "Бесплатный ключ берётся на aistudio.google.com. В чат его не присылайте.")
        return False
    if not OWNER_ID or chat_id != OWNER_ID:
        send(chat_id, "🧠 ИИ-разбор доступен только владельцу бота (строка OWNER_ID в .env, узнать ID: /myid).")
        return False
    return True


def send_ai(chat_id, res):
    try:
        text = AI.ask(res)
    except ai.AIError as e:
        send(chat_id, f"⚠️ ИИ: {escape(str(e))}")
        return
    except Exception:
        log.exception("Ошибка ИИ-разбора %s", res.get("symbol"))
        send(chat_id, "⚠️ ИИ: не получилось сделать разбор")
        return
    send(chat_id, f"🧠 <b>{res['symbol']} · {TF_LABEL[res['tf']]}</b>, свеча {fmt_time(res['closed_at'])}\n"
                  f"{escape(text)}\n\n<i>Это мнение ИИ, а не гарантия: он тоже часто ошибается.</i>")


def do_ai(chat_id, symbol, source, tf):
    if not ai_ready(chat_id):
        return
    typing(chat_id)
    try:
        res = analyze(symbol, source, tf)
    except DataError as e:
        send(chat_id, f"⚠️ {escape(str(e))}")
        return
    if res["stale"]:
        send(chat_id, "⏸ Рынок форекс сейчас закрыт, разбирать нечего.")
        return
    send_ai(chat_id, res)


def start_ai(target, *args):
    """ИИ отвечает несколько секунд: в отдельном потоке, чтобы не задерживать сигналы и кнопки."""
    threading.Thread(target=target, args=args, daemon=True).start()


def do_scan(chat_id, tf):
    typing(chat_id)
    text, strong = format_scan(scan(tf), tf)
    send(chat_id, text, scan_keyboard(strong, tf))


SETUP_TF, SETUP_DEPOSIT, SETUP_RISK = "60", 100.0, 0.01


def setup_text(res, deposit):
    """Один сетап: вход, стоп, тейки и объём, при котором на стопе теряется SETUP_RISK депозита."""
    levels, price = trade_levels(res), res["cd"]["last"]
    stop = abs(price - levels["sl"]) / price
    if stop <= 0:
        return None
    size = min(deposit * SETUP_RISK / stop, deposit)       # без плеча: не больше самого депозита
    side = "ПОКУПКА" if res["dir"] == "BUY" else "ПРОДАЖА"
    return (f"{DIR_ICON[res['dir']]} <b>{res['symbol']} — {side}</b> ({abs(res['ev']['score'])}/6)\n"
            f"Вход: {fmt_price(price)}\nСтоп: {fmt_price(levels['sl'])} (−{stop:.2%})\n"
            f"Тейк 1: {fmt_price(levels['tp1'])} · Тейк 2: {fmt_price(levels['tp2'])}\n"
            f"Объём: {size:.0f} $ (на стопе ≈ −{size * stop:.2f} $ без комиссии)")


def setups_keyboard(deposit):
    return {"inline_keyboard": [
        [btn(TF_LABEL[tf], f"stp:{tf}:{deposit:g}") for tf in ("5", "15", "60", "240") if tf in SIGNAL_TFS or tf == "240"],
        [btn("🏠 Меню", "menu:main")],
    ]}


def do_setups(chat_id, tf=SETUP_TF, deposit=SETUP_DEPOSIT):
    typing(chat_id)
    results = scan(tf, [(p, "bybit") for p in CRYPTO_PAIRS])
    found = [t for r in results if "error" not in r and r["dir"] != "WAIT" for t in [setup_text(r, deposit)] if t]
    errors = [r for r in results if "error" in r]
    head = f"📍 <b>Сетапы · {TF_LABEL.get(tf, tf)}</b> · депозит {deposit:g} $, риск {SETUP_RISK:.0%}\n\n"
    if found:
        body = "\n\n".join(found)
    elif len(errors) == len(results):
        body = f"⚠️ Не удалось получить данные: {escape(errors[0]['error'])}"
    else:
        body = "Сейчас подходящих сетапов нет. Не входить — тоже решение."
    note = "\n\n<i>Это не гарантия прибыли. Свой депозит: /setups 1h 250</i>"
    send(chat_id, head + body + note, setups_keyboard(deposit))


def mtf_keyboard(symbol=None):
    pairs = CRYPTO_PAIRS + FOREX_PAIRS
    rows = [[btn("🔄 Обновить", f"mtf:{symbol}"), btn("Другая пара", "mtf:")]] if symbol else [
        [btn(p, f"mtf:{p}") for p in pairs[i:i + 3]] for i in range(0, len(pairs), 3)]
    return {"inline_keyboard": rows + [[btn("🏠 Меню", "menu:main")]]}


def mtf_summary(symbol, results):
    """Короткая подпись к картинке: куда смотрит большинство таймфреймов."""
    got = [r for r in results.values() if r]
    up = sum(r["ev"]["score"] > 0 for r in got)
    down = sum(r["ev"]["score"] < 0 for r in got)
    signals = [f"{TF_LABEL[tf]} {'покупка' if r['dir'] == 'BUY' else 'продажа'}"
               for tf, r in results.items() if r and r["dir"] != "WAIT"]
    if up >= len(got) - 1 and up > down:
        view = "почти все смотрят <b>вверх</b>"
    elif down >= len(got) - 1 and down > up:
        view = "почти все смотрят <b>вниз</b>"
    else:
        view = "таймфреймы <b>расходятся</b>, лучше не спешить"
    return (f"🧭 <b>{symbol}: все таймфреймы</b>\nВверх: {up}, вниз: {down} из {len(got)}: {view}.\n"
            f"Сигналы после фильтров: {', '.join(signals) or 'нет'}.\n<i>Это не гарантия прибыли.</i>")


def do_mtf(chat_id, symbol, source):
    if mtf is None or chart is None:
        send(chat_id, "Нет файла mtf.py или chart.py: обновите бота (git pull origin main).")
        return
    typing(chat_id)
    results, error = {}, ""
    for tf in mtf.TFS:
        try:
            res = analyze(symbol, source, tf)
            if res["stale"]:
                send(chat_id, "⏸ Рынок форекс сейчас закрыт, анализировать нечего.", mtf_keyboard())
                return
            results[tf] = res
        except DataError as e:
            results[tf], error = None, str(e)
        except Exception:
            log.exception("Ошибка анализа %s %s", symbol, tf)
            results[tf], error = None, "внутренняя ошибка анализа"
    if not any(results.values()):
        send(chat_id, f"⚠️ {escape(error)}", mtf_keyboard())
        return
    try:
        png = mtf.render(symbol, results)
    except Exception:
        log.exception("Не удалось нарисовать таймфреймы %s", symbol)
        png = None
    send_with_chart(chat_id, mtf_summary(symbol, results), png, mtf_keyboard(symbol))


def do_auto(chat_id):
    if toggle_sub(chat_id):
        send(chat_id, f"🔔 <b>Авто-сигналы включены.</b>\nПроверяю {len(CRYPTO_PAIRS) + len(FOREX_PAIRS)} пар на "
                      f"таймфрейме {tfs_label()} сразу после закрытия каждой свечи и пишу, когда появляется "
                      f"сигнал силой ≥ {MIN_SCORE}/6, прошедший фильтры. В сигнале указаны точное время входа и "
                      f"экспирации; запоздавший больше чем на {SIGNAL_MAX_DELAY} с не отправляю — вход по нему уже "
                      "неточный."
                      + (" Пары, где история статистически в минусе, пропускаю." if AUTO_REQUIRE_EDGE else "")
                      + (f"\n⏰ За {REMIND_SEC} с до выхода пришлю напоминание." if REMIND_SEC > 0 and JOURNAL is not None else "")
                      + f"\nСледующая проверка: {fmt_hms(next_check_time())}."
                      + "\nПочему нет сигналов: /status. Выключить: /auto")
    else:
        send(chat_id, "🔕 Авто-сигналы выключены. Включить снова: /auto")


def do_expiry(chat_id, n=None):
    """Показывает срок экспирации; если передан другой срок (в свечах) — сначала переключает на него.
    Менять может владелец, а пока владелец не задан в .env — любой."""
    if n is not None and n != EXPIRY_CANDLES:
        if OWNER_ID and chat_id != OWNER_ID:
            send(chat_id, "⚠️ Менять время экспирации может только владелец бота.\n\n" + expiry_text(), expiry_keyboard())
            return
        if set_expiry(n):
            log.info("Экспирация: %d св. (%d мин), сменил чат %s", n, n * int(AUTO_TF), chat_id)
            send(chat_id, f"✅ Экспирация: <b>{n * int(AUTO_TF)} мин</b>.\n\n" + expiry_text(), expiry_keyboard())
            return
    send(chat_id, expiry_text(), expiry_keyboard())


def do_timeframe(chat_id, tfs=None):
    """Показывает таймфреймы авто-сигналов; если передан новый набор — включает его. Менять может владелец, если задан."""
    if tfs is None or set(tfs) == set(AUTO_TFS):
        send(chat_id, timeframe_text(), timeframe_keyboard())
        return
    if OWNER_ID and chat_id != OWNER_ID:
        note = "⚠️ Менять таймфрейм может только владелец бота."
    elif set_auto_tfs(tfs):
        log.info("Таймфреймы авто-сигналов: %s, сменил чат %s", tfs_label(), chat_id)
        note = f"✅ Таймфреймы: <b>{tfs_label()}</b>."
    else:
        note = f"⚠️ Нужно от 1 до {MAX_AUTO_TFS} таймфреймов. Чтобы убрать последний, сначала включите другой."
    send(chat_id, note + "\n\n" + timeframe_text(), timeframe_keyboard())


def do_mode(chat_id, name=None):
    """Показывает режим сигналов; если передано имя другого режима — сначала переключает на него."""
    if name in MODES and name != MODE:
        set_mode(name)
        log.info("Режим сигналов: %s (сила ≥ %d, ADX ≥ %.0f), сменил чат %s", name, MIN_SCORE, ADX_MIN, chat_id)
        send(chat_id, f"✅ Режим переключён: <b>{MODES[name]['title']}</b>.\n\n" + mode_text(), mode_keyboard())
    else:
        send(chat_id, mode_text(), mode_keyboard())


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


MARTIN = martin.Sim(MARTIN_FILE) if martin else None
MARTIN_SYMBOLS = (("BTC", "BTCUSDT"), ("ETH", "ETHUSDT"), ("Золото", "XAUUSDT"))
MARTIN_WARNING = "<i>Деньги виртуальные, на биржу ничего не отправляется.</i>"


def martin_keyboard():
    return {"inline_keyboard": [
        [btn(f"▶️ {name}", f"mg:start:{sym}") for name, sym in MARTIN_SYMBOLS],
        [btn(f"⏩ История {name}", f"mg:test:{sym}") for name, sym in MARTIN_SYMBOLS],
        [btn("📊 Состояние", "mg:status"), btn("⏹ Стоп", "mg:stop")],
        [btn("🏠 Меню", "menu:main")],
    ]}


def do_martin(chat_id, action="", raw=""):
    if MARTIN is None:
        send(chat_id, "Нет файла martin.py: обновите бота (git pull origin main).")
        return
    symbol, source = resolve_symbol(raw) if raw else (None, None)
    if action in ("start", "test") and not source:
        send(chat_id, "Напишите пару, например: <code>/martin test btc</code>", martin_keyboard())
        return
    try:
        if action == "start":
            cd = get_candles(symbol, source, "1")
            MARTIN.start(chat_id, symbol, cd["t"][-1])
            send(chat_id, f"▶️ <b>Учебный мартингейл: {symbol}</b>\nВиртуальный счёт {martin.BALANCE:.0f} $. Напишу, "
                          f"когда серия дойдёт до 5 покупок или счёт сгорит.\n{MARTIN_WARNING}", martin_keyboard())
        elif action == "test":
            typing(chat_id)
            state, price, n = martin.history(symbol, get_candles(symbol, source, "60"))
            send(chat_id, f"⏩ <b>{symbol}: мартингейл на последних часовых свечах</b> ({n // 24} дн.)\n"
                          f"{martin.report(state, price)}\n\n<i>Расчёт приблизительный. Хороший итог за этот отрезок "
                          f"не значит, что так будет дальше.</i>\n{MARTIN_WARNING}", martin_keyboard())
        elif action == "stop":
            state = MARTIN.stop(chat_id)
            send(chat_id, "⏹ Остановлено." if state else "Учебный счёт не запущен.", martin_keyboard())
        else:
            state = MARTIN.get(chat_id)
            if not state:
                send(chat_id, "🎓 <b>Учебный мартингейл</b>\nРобот покупает, а при падении докупает всё больше. "
                              "«История» покажет результат сразу, «▶️» запустит на живой цене.\n" + MARTIN_WARNING,
                     martin_keyboard())
                return
            sym, src = resolve_symbol(state["symbol"])
            price = get_candles(sym, src, "1")["c"][-1]
            send(chat_id, f"🎓 <b>{sym}</b>\n{martin.report(state, price)}\n{MARTIN_WARNING}", martin_keyboard())
    except DataError as e:
        send(chat_id, f"⚠️ {escape(str(e))}", martin_keyboard())


def martin_check():
    """Один проход: новые минутные свечи для всех запущенных учебных счетов."""
    for chat, symbol in MARTIN.active():
        try:
            sym, src = resolve_symbol(symbol)
            events = MARTIN.feed(chat, symbol, get_candles(sym, src, "1"))
            for e in events:
                if e[0] == "buy":
                    text = f"⚠️ {symbol}: цена падает, уже {e[1]}-я покупка по {fmt_price(e[2])}."
                elif e[0] == "win":
                    text = f"✅ {symbol}: серия из {e[1]} покупок закрыта, {e[2]:+.2f} $."
                else:
                    text = f"💥 <b>{symbol}: виртуальный счёт сгорел</b> на цене {fmt_price(e[1])}."
                send(chat, f"🎓 {text}\n{MARTIN_WARNING}")
        except DataError as e:
            log.warning("Учебный мартингейл %s: %s", symbol, e)
        except Exception:
            log.exception("Ошибка учебного мартингейла %s", symbol)


def martin_loop():
    while True:
        time.sleep(60)
        martin_check()


def handle_text(chat_id, text):
    parts = text.split()
    if not parts:
        return
    cmd, args = parts[0].lower().split("@")[0], parts[1:]

    if cmd in ("/start", "/menu", "/help"):
        send(chat_id, help_text(), main_menu())
    elif cmd in ("/hour", "/day"):
        tf = "60" if cmd == "/hour" else "1440"
        symbol, source = resolve_symbol("".join(args)) if args else (None, None)
        if source:
            do_analysis(chat_id, symbol, source, tf)
        else:
            send(chat_id, f"{ANALYSIS[tf]}: выберите пару.", analysis_pairs_keyboard(tf))
    elif cmd in ("/tf", "/timeframe"):
        tfs = [TF_ALIASES.get(a.lower()) for a in args]
        do_timeframe(chat_id, tfs if tfs and None not in tfs else None)
    elif cmd == "/martin":
        action = args[0].lower() if args else ""
        do_martin(chat_id, action, "".join(args[1:]))
    elif cmd == "/setups":
        tf = TF_ALIASES.get(args[0].lower()) if args else SETUP_TF
        try:
            deposit = float(args[1].replace(",", ".")) if len(args) > 1 else SETUP_DEPOSIT
        except ValueError:
            deposit = 0
        if not tf or not 0 < deposit < 1e9:
            send(chat_id, "Пример: <code>/setups 1h 100</code> (таймфрейм и депозит в $).")
        else:
            do_setups(chat_id, tf, deposit)
    elif cmd == "/mtf":
        symbol, source = resolve_symbol("".join(args)) if args else (None, None)
        if source:
            do_mtf(chat_id, symbol, source)
        else:
            send(chat_id, "🧭 <b>Все таймфреймы</b>: выберите пару.", mtf_keyboard())
    elif cmd == "/mode":
        do_mode(chat_id, MODE_ALIASES.get(args[0].lower()) if args else None)
    elif cmd == "/expiry":
        n = parse_expiry_minutes(" ".join(args)) if args else None
        if args and n is None:
            send(chat_id, "Такого срока нет. Напишите минуты: " + ", ".join(
                f"<code>/expiry {k * int(AUTO_TF)}</code>" for k in EXPIRY_CHOICES) + ".", expiry_keyboard())
        else:
            do_expiry(chat_id, n)
    elif cmd == "/trade":
        do_trade(chat_id, args)
    elif cmd == "/link":
        do_link(chat_id)
    elif cmd in ("/demo", "/paper"):
        do_paper(chat_id, args)
    elif cmd == "/myid":
        send(chat_id, f"Ваш Telegram ID: <code>{chat_id}</code>\n(в личной переписке с ботом; "
                      "он нужен для строки OWNER_ID в файле .env)")
    elif cmd == "/pairs":
        send(chat_id, "<b>Крипто (Bybit, круглосуточно):</b>\n" + ", ".join(CRYPTO_PAIRS)
             + "\n\n<b>Форекс (Pocket Option, по будням):</b>\n" + ", ".join(FOREX_PAIRS)
             + "\n\nМожно написать и другую пару Bybit, например <code>AVAXUSDT</code>.", main_menu())
    elif cmd == "/ai":
        if args:
            parsed = symbol_and_tf(chat_id, args, "Напишите пару и таймфрейм: <code>/ai BTCUSDT 5</code>")
            if parsed:
                start_ai(do_ai, chat_id, *parsed)
        elif ai_ready(chat_id):
            send(chat_id, "🧠 <b>ИИ-разбор</b>: выберите пару.", ai_keyboard())
    elif cmd == "/scan":
        tf = TF_ALIASES.get(args[0].lower()) if args else DEFAULT_TF
        do_scan(chat_id, tf or DEFAULT_TF)
    elif cmd == "/auto":
        do_auto(chat_id)
    elif cmd == "/status":
        send(chat_id, format_status(chat_id), main_menu())
    elif cmd == "/journal":
        send(chat_id, format_journal(), journal_keyboard())
    elif cmd == "/stats":
        send(chat_id, format_breakdown(), main_menu())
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
        send(chat_id, help_text(), main_menu())
    elif kind == "mg":
        action, _, raw = rest.partition(":")
        do_martin(chat_id, action, raw)
    elif kind == "stp":
        tf, _, dep = rest.partition(":")
        try:
            deposit = float(dep) if dep else SETUP_DEPOSIT
        except ValueError:
            deposit = SETUP_DEPOSIT
        do_setups(chat_id, tf if tf in TF_LABEL else SETUP_TF, deposit)
    elif kind == "mtf":
        symbol, source = resolve_symbol(rest) if rest else (None, None)
        if source:
            do_mtf(chat_id, symbol, source)
        else:
            send(chat_id, "🧭 <b>Все таймфреймы</b>: выберите пару.", mtf_keyboard())
    elif kind == "tf":
        do_timeframe(chat_id, set(AUTO_TFS) ^ {rest} if rest in SIGNAL_TFS else None)
    elif kind == "mode":
        do_mode(chat_id, rest if rest in MODES else None)
    elif kind == "expiry":
        do_expiry(chat_id)
    elif kind == "exp":
        do_expiry(chat_id, int(rest) if rest.isdigit() and int(rest) in EXPIRY_CHOICES else None)
    elif kind == "trade":
        do_trade_callback(chat_id, rest)
    elif kind == "link":
        do_link(chat_id, test=rest == "test")
    elif kind == "paper":
        do_paper_callback(chat_id, rest)
    elif kind == "an":
        tf, _, raw = rest.partition(":")
        if not tf:
            send(chat_id, "📊 <b>Интервал анализа</b>\nВыберите:", interval_keyboard())
            return
        if tf not in ANALYSIS:
            return
        symbol, source = resolve_symbol(raw) if raw else (None, None)
        if source:
            do_analysis(chat_id, symbol, source, tf)
        else:
            send(chat_id, f"{ANALYSIS[tf]}: выберите пару.", analysis_pairs_keyboard(tf))
    elif kind in ("sig", "bt"):
        symbol, _, tf = rest.partition(":")
        symbol, source = resolve_symbol(symbol)
        if source and tf in SIGNAL_TFS:
            (do_signal if kind == "sig" else do_backtest)(chat_id, symbol, source, tf)
    elif kind == "ai":
        symbol, _, tf = rest.partition(":")
        symbol, source = resolve_symbol(symbol) if symbol else (None, None)
        if source and tf in SIGNAL_TFS:
            start_ai(do_ai, chat_id, symbol, source, tf)
        elif ai_ready(chat_id):
            send(chat_id, "🧠 <b>ИИ-разбор</b>: выберите пару.", ai_keyboard())
    elif kind == "scan":
        do_scan(chat_id, rest if rest in SIGNAL_TFS else DEFAULT_TF)
    elif kind == "auto":
        do_auto(chat_id)
    elif kind == "stats":
        send(chat_id, format_breakdown(), main_menu())
    elif kind == "help":
        send(chat_id, help_text(), main_menu())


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
        {"command": "hour", "description": "Часовой анализ пары"},
        {"command": "day", "description": "Дневной анализ пары"},
        {"command": "mode", "description": "Режим: только сильные сигналы или обычный"},
        {"command": "tf", "description": "Таймфрейм авто-сигналов: 1м–1ч"},
        {"command": "expiry", "description": "Время экспирации: 5, 10, 15 минут…"},
        {"command": "trade", "description": "Автоторговля на Bybit (для владельца)"},
        {"command": "demo", "description": "Виртуальный демо-счёт Pocket Option"},
        {"command": "link", "description": "Подключение рынков и ключей"},
        {"command": "myid", "description": "Узнать свой Telegram ID"},
        {"command": "status", "description": "Почему нет авто-сигналов: итоги проверки"},
        {"command": "journal", "description": "Журнал: реальные результаты сигналов"},
        {"command": "stats", "description": "Результаты по парам и часам"},
        {"command": "ai", "description": "ИИ-разбор пары"},
        {"command": "martin", "description": "Учебный мартингейл (виртуально)"},
        {"command": "setups", "description": "Сетапы: вход, стоп, тейки, объём"},
        {"command": "mtf", "description": "Все таймфреймы одной картинкой"},
        {"command": "pairs", "description": "Список пар"},
    ])
    threading.Thread(target=auto_loop, daemon=True).start()
    if JOURNAL is not None:
        threading.Thread(target=journal_loop, daemon=True).start()
        if REMIND_SEC > 0:
            threading.Thread(target=reminder_loop, daemon=True).start()
    if MARTIN is not None:
        threading.Thread(target=martin_loop, daemon=True).start()
    start_trading()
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
