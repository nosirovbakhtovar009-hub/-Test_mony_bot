"""Виртуальный демо-счёт Pocket Option: бот сам «открывает» виртуальные ставки по сигналам и считает баланс.

Ни с какой биржей и ни с каким брокером модуль не связан: у Pocket Option нет официального API для торговли, а настоящие
деньги и аккаунт тут не нужны. Ставки хранятся в журнале (journal.Journal, отдельный файл), а результат проверяется теми же
правилами, что и в /journal и /backtest: вход по закрытию сигнальной свечи, выход по закрытию свечи через `exp` свечей.
Выигрыш приносит ставку × выплата, проигрыш забирает ставку, ничья возвращает ставку.

Условия идеализированы: ставка открывается точно в момент сигнала, без задержки и проскальзывания. На настоящем счёте
результат будет хуже.
"""

import json
import logging
import os
import threading
import time

import journal as journal_mod

log = logging.getLogger("paper")

MAX_DELAY = 600       # сигнал старше стольки секунд (с закрытия свечи) виртуальной ставкой не берём
DEFAULTS = {"enabled": False, "stake": 10.0, "start": 1000.0, "since": 0, "chats": []}


def wilson(wins, n, z=1.96):
    """95%-й доверительный интервал для доли побед (нижняя и верхняя граница, в %)."""
    if n == 0:
        return 0.0, 100.0
    p, k = wins / n, 1 + z * z / n
    centre = (p + z * z / (2 * n)) / k
    half = z * ((p * (1 - p) / n + z * z / (4 * n * n)) ** 0.5) / k
    return max(0.0, centre - half) * 100, min(1.0, centre + half) * 100


class PaperAccount:
    def __init__(self, path, trades_path, fetch, exp, payout=85.0, defaults=None, clock=time.time):
        """path — файл настроек; trades_path — файл ставок; fetch(symbol, source, tf) — свечи (как get_candles);
        exp — экспирация в свечах; payout — выплата в процентах."""
        self.path, self.exp, self.payout, self.clock = path, exp, float(payout), clock
        self.lock = threading.RLock()
        self.settings = {k: (list(v) if isinstance(v, list) else v) for k, v in DEFAULTS.items()}
        for k, v in (defaults or {}).items():
            try:
                self.settings[k] = self.clean(k, v)
            except (ValueError, KeyError):
                pass
        self.settings["enabled"] = False
        self._load()
        self.journal = journal_mod.Journal(trades_path, fetch)
        self.note = ""     # почему последняя ставка не открылась (показывает панель)

    # ───────────── настройки ─────────────

    @staticmethod
    def clean(name, value):
        """Проверяет значение настройки; ValueError с понятным текстом, если оно недопустимо."""
        if name == "enabled":
            return bool(value)
        if name == "chats":
            if not isinstance(value, (list, tuple)):
                raise ValueError("список чатов")
            out = []
            for c in value:
                if isinstance(c, bool) or not isinstance(c, int):
                    raise ValueError("список чатов")
                if c not in out:
                    out.append(c)
            return out

        def num(cast):
            try:
                v = cast(value)
            except (TypeError, ValueError):
                raise ValueError("нужно число")
            if v != v or v in (float("inf"), float("-inf")):
                raise ValueError("нужно обычное число")
            return v

        if name == "stake":
            v = num(float)
            if not 1 <= v <= 100000:
                raise ValueError("ставка от 1 до 100000")
            return round(v, 2)
        if name == "start":
            v = num(float)
            if not 10 <= v <= 10000000:
                raise ValueError("стартовый баланс от 10 до 10000000")
            return round(v, 2)
        if name == "since":
            v = num(int)
            if v < 0:
                raise ValueError("время не может быть отрицательным")
            return v
        raise KeyError(name)

    def _load(self):
        try:
            with open(self.path, encoding="utf-8") as f:
                data = json.load(f)
        except (FileNotFoundError, ValueError, OSError):
            return
        saved = data.get("settings") if isinstance(data, dict) and isinstance(data.get("settings"), dict) else {}
        for k, v in saved.items():
            try:
                self.settings[k] = self.clean(k, v)
            except (ValueError, KeyError):
                pass

    def _save(self):
        """Сохраняет настройки. Вызывать, держа self.lock."""
        tmp = self.path + ".tmp"
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump({"settings": self.settings}, f, ensure_ascii=False)
            os.replace(tmp, self.path)
        except OSError as e:
            log.warning("Не удалось сохранить настройки демо-счёта: %s", e)

    def set(self, name, value):
        v = self.clean(name, value)
        with self.lock:
            self.settings[name] = v
            self._save()
        return v

    @property
    def enabled(self):
        return bool(self.settings["enabled"])

    def toggle_chat(self, chat):
        """Включает или выключает присылку итогов ставок в этот чат. Возвращает True, если теперь присылаем."""
        with self.lock:
            chats = self.settings["chats"]
            if chat in chats:
                chats.remove(chat)
                on = False
            else:
                chats.append(chat)
                on = True
            self._save()
        return on

    def reset(self, start):
        """Начинает счёт заново с суммы `start`. Старые ставки остаются в файле, но в баланс и статистику не входят."""
        v = self.clean("start", start)
        with self.lock:
            self.settings["start"] = v
            self.settings["since"] = int(self.clock())
            self.note = ""
            self._save()
        return v

    # ───────────── ставки и баланс ─────────────

    def entries(self):
        since = self.settings["since"]
        with self.journal.lock:
            return [dict(e) for e in self.journal.entries if e.get("kind") == "paper" and e["sent_at"] >= since]

    def stats(self):
        """Баланс и результаты с момента последнего сброса. free — свободные деньги (минус ставки, которые ещё идут)."""
        st = {"wins": 0, "losses": 0, "ties": 0, "void": 0, "pending": 0, "pnl": 0.0, "reserved": 0.0}
        for e in self.entries():
            stake, pay, r = e.get("stake", 0.0), e.get("payout", self.payout), e["result"]
            if r is None:
                st["pending"] += 1
                st["reserved"] += stake
            elif r == "win":
                st["wins"] += 1
                st["pnl"] += stake * pay / 100
            elif r == "loss":
                st["losses"] += 1
                st["pnl"] -= stake
            elif r == "tie":
                st["ties"] += 1
            else:
                st["void"] += 1
        st["start"] = self.settings["start"]
        st["equity"] = st["start"] + st["pnl"]
        st["free"] = st["equity"] - st["reserved"]
        n = st["wins"] + st["losses"]
        st["n"] = n
        st["rate"] = st["wins"] / n * 100 if n else None
        st["lo"], st["hi"] = wilson(st["wins"], n)
        st["be"] = 100 / (1 + self.payout / 100)     # при такой выплате ставки окупаются, если побед больше этой доли
        return st

    def recent(self, n=5):
        return sorted(self.entries(), key=lambda e: e["sent_at"])[-n:][::-1]

    def open_bet(self, res):
        """Открывает виртуальную ставку по сигналу (результат analyze()). Возвращает (статус, запись или причина),
        статус: opened / duplicate / skipped."""
        with self.lock:
            s = self.settings
            if not s["enabled"]:
                return "skipped", "демо-счёт выключен"
            now = int(self.clock())
            age = now - int(res.get("closed_at") or now)
            if age > MAX_DELAY:
                return "skipped", f"сигнал устарел: свеча закрылась {age // 60} мин назад"
            free = self.stats()["free"]
            if free < s["stake"]:
                self.note = f"на счёте свободно {free:.2f}, а ставка {s['stake']:g}: сбросьте счёт или уменьшите ставку"
                return "skipped", self.note
            self.note = ""
            extra = {"stake": s["stake"], "payout": self.payout, "chats": list(s["chats"])}
            if not self.journal.add(res, "paper", self.exp, now=now, extra=extra):
                return "duplicate", None
            key = f"{res['symbol']}|{res['tf']}|{res['cd']['t'][-1]}|{res['dir']}"
            return "opened", next((e for e in self.entries() if e["id"] == key), {"id": key})

    def settle(self):
        """Проверяет ставки, у которых прошла экспирация. Возвращает, сколько закрыто."""
        return self.journal.settle()

    def pending_notifications(self):
        return self.journal.pending_notifications()

    def mark_notified(self, pairs):
        self.journal.mark_notified(pairs)
