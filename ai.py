"""ИИ-разбор сигнала: бесплатно через Google Gemini или платно через OpenAI (ChatGPT). Это второе мнение по тем же свечам, а не гарантия.

В .env нужен один ключ: GEMINI_API_KEY (бесплатный тариф, aistudio.google.com) или OPENAI_API_KEY (платный,
platform.openai.com). Если заданы оба, берётся бесплатный Gemini.
"""
import os
import threading
from datetime import datetime, timezone

import requests

URL = "https://api.openai.com/v1/chat/completions"
GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions"
CANDLES = 40

SYSTEM = (
    "Ты помощник трейдера-новичка. Тебе дают свечи, индикаторы и сигнал бота. Оцени их и ответь по-русски, "
    "простым языком, не длиннее 100 слов, без разметки. Первая строка: «Мнение: согласен», «Мнение: против» "
    "или «Мнение: лучше ждать». Потом 2–3 причины и главный риск. Опирайся только на присланные числа: "
    "не выдумывай новости, не обещай прибыль и не называй процент успеха."
)


class AIError(Exception):
    pass


class Advisor:
    def __init__(self, key, model="gpt-6-luna", effort="low", daily_limit=50, gemini=False):
        self.key, self.model, self.effort, self.daily_limit = key.strip(), model, effort, daily_limit
        self.gemini = gemini
        self.name, self.url = ("Gemini", GEMINI_URL) if gemini else ("OpenAI", URL)
        self._lock = threading.Lock()
        self._cache, self._day, self._used = {}, None, 0

    @classmethod
    def from_env(cls):
        try:
            limit = int(os.getenv("AI_DAILY_LIMIT", "50"))
        except ValueError:
            limit = 50
        effort = os.getenv("AI_EFFORT", "low").strip()
        gemini = os.getenv("GEMINI_API_KEY", "").strip()
        if gemini:
            return cls(gemini, os.getenv("GEMINI_MODEL", "") or "gemini-3.5-flash-lite", effort, limit, gemini=True)
        return cls(os.getenv("OPENAI_API_KEY", ""), os.getenv("OPENAI_MODEL", "") or "gpt-6-luna", effort, limit)

    def prompt(self, res):
        cd, ind, i = res["cd"], res["ind"], len(res["cd"]["c"]) - 1
        rows = [" ".join(f"{cd[k][j]:.6g}" for k in "ohlc") for j in range(max(0, i - CANDLES + 1), i + 1)]
        names = (("ema9", "EMA9"), ("ema21", "EMA21"), ("ema50", "EMA50"), ("rsi", "RSI14"), ("k", "Stoch K"),
                 ("d", "Stoch D"), ("hist", "MACD hist"), ("adx", "ADX"), ("atr", "ATR14"))
        values = ", ".join(f"{title} {ind[k][i]:.6g}" for k, title in names if ind[k][i] is not None)
        signal = {"BUY": "покупка", "SELL": "продажа", "WAIT": "ждать"}[res["dir"]]
        return (f"Пара {res['symbol']}, таймфрейм {res['tf']} мин. Сигнал бота: {signal}, "
                f"сила {res['ev']['score']:+d} из 6. {res['blocked']}\n{values}\n"
                f"Закрытые свечи (open high low close), старые сверху:\n" + "\n".join(rows))

    def ask(self, res):
        """Текст мнения ИИ. Одна свеча — один платный запрос (повторное нажатие берёт из памяти)."""
        if not self.key:
            raise AIError("не задан ключ GEMINI_API_KEY или OPENAI_API_KEY")
        cache_key = (res["symbol"], res["tf"], res["closed_at"])
        with self._lock:
            if cache_key in self._cache:
                return self._cache[cache_key]
            day = datetime.now(timezone.utc).date()
            if day != self._day:
                self._day, self._used, self._cache = day, 0, {}
            if self._used >= self.daily_limit:
                raise AIError(f"дневной лимит запросов ({self.daily_limit}) исчерпан")
            self._used += 1
        body = {"model": self.model,
                "messages": [{"role": "system", "content": SYSTEM}, {"role": "user", "content": self.prompt(res)}]}
        if not self.gemini:
            body["max_completion_tokens"] = 2000     # ограничить расходы на платном тарифе
        if self.effort:
            body["reasoning_effort"] = self.effort
        try:
            r = requests.post(self.url, json=body, headers={"Authorization": f"Bearer {self.key}"}, timeout=60)
        except requests.RequestException as e:
            raise AIError(f"нет связи с {self.name} ({e.__class__.__name__})")
        if r.status_code != 200:
            limit = ("бесплатный лимит исчерпан, попробуйте позже" if self.gemini
                     else "кончились деньги на счёте API или слишком много запросов")
            reason = {400: "запрос не принят (проверьте ключ)", 401: "ключ не принят", 403: "доступ запрещён (возможно, из вашей страны)",
                      404: "такой модели нет (проверьте OPENAI_MODEL)",
                      429: limit}.get(r.status_code, "ошибка")
            raise AIError(f"{self.name}: {reason}, код {r.status_code}")
        try:
            text = (r.json()["choices"][0]["message"]["content"] or "").strip()
        except (ValueError, KeyError, IndexError, TypeError):
            raise AIError(f"{self.name} прислал непонятный ответ")
        if not text:
            raise AIError(f"{self.name} прислал пустой ответ")
        with self._lock:
            self._cache[cache_key] = text[:1500]
        return text[:1500]
