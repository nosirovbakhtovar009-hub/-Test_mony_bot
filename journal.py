"""Журнал сигналов: бот записывает каждый отправленный сигнал и после экспирации сам проверяет, чем он закончился.

Результат считается так же, как в /backtest: вход — закрытие свечи, на которой появился сигнал, выход — закрытие
свечи через `exp` свечей. Поэтому цифры журнала и бэктеста можно сравнивать между собой.
"""

import json
import logging
import os
import threading
import time

log = logging.getLogger("journal")

MAX_ENTRIES = 5000        # старые проверенные записи удаляются, когда журнал разрастается
MARGIN = 20               # секунд после закрытия свечи выхода, прежде чем проверять результат
GIVE_UP = 24 * 3600       # если выходной свечи нет сутки после срока (выходные и т.п.) — запись «не проверена»


class Journal:
    def __init__(self, path, fetch):
        """path — файл журнала; fetch(symbol, source, tf) — функция, возвращающая закрытые свечи (как get_candles)."""
        self.path, self.fetch = path, fetch
        self.lock = threading.Lock()
        self.entries = self._load()
        self.keys = {e["id"] for e in self.entries}

    def _load(self):
        try:
            with open(self.path, encoding="utf-8") as f:
                data = json.load(f)
        except (FileNotFoundError, ValueError, OSError):
            return []
        return [e for e in data if isinstance(e, dict) and "id" in e] if isinstance(data, list) else []

    def _save(self):
        """Сохраняет журнал. Вызывать, держа self.lock."""
        if len(self.entries) > MAX_ENTRIES:
            keep_pending = [e for e in self.entries if e["result"] is None]
            rest = [e for e in self.entries if e["result"] is not None]
            self.entries = sorted(rest + keep_pending, key=lambda e: e["sent_at"])[-MAX_ENTRIES:]
            self.keys = {e["id"] for e in self.entries}
        tmp = self.path + ".tmp"
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self.entries, f, ensure_ascii=False)
            os.replace(tmp, self.path)
        except OSError as e:
            log.warning("Не удалось сохранить журнал: %s", e)

    def snapshot(self):
        with self.lock:
            return [dict(e) for e in self.entries]

    def add(self, res, kind, exp, now=None):
        """Записывает сигнал из результата analyze(). Повторная запись той же свечи и направления игнорируется.
        kind — «auto» или «manual», exp — экспирация в свечах. Возвращает True, если запись добавлена."""
        cd = res["cd"]
        now = int(now if now is not None else time.time())
        bar_t = cd["t"][-1]
        key = f"{res['symbol']}|{res['tf']}|{bar_t}|{res['dir']}"
        entry = {
            "id": key, "symbol": res["symbol"], "source": res["source"], "tf": res["tf"], "dir": res["dir"],
            "score": abs(res["ev"]["score"]), "entry": cd["c"][-1], "bar_t": bar_t, "exp": exp,
            "sent_at": now, "delay": max(0, now - int(res.get("closed_at") or now)), "kind": kind,
            "result": None, "exit": None,
        }
        with self.lock:
            if key in self.keys:
                return False
            self.entries.append(entry)
            self.keys.add(key)
            self._save()
        return True

    @staticmethod
    def _due(e):
        """Момент закрытия свечи выхода."""
        return e["bar_t"] + (e["exp"] + 1) * int(e["tf"]) * 60

    def settle(self, now=None):
        """Проверяет результаты сигналов, у которых экспирация уже прошла. Возвращает, сколько записей закрыто."""
        now = now if now is not None else time.time()
        with self.lock:
            groups = {}
            for e in self.entries:
                if e["result"] is None and self._due(e) + MARGIN <= now:
                    groups.setdefault((e["symbol"], e["source"], e["tf"]), []).append(e["id"])
        changed = 0
        for (symbol, source, tf), ids in groups.items():
            try:
                cd = self.fetch(symbol, source, tf)
            except Exception as exc:       # нет связи, лимиты и т.п. — попробуем в следующий раз
                log.info("Журнал: нет свечей %s %s: %s", symbol, tf, exc)
                continue
            closes = dict(zip(cd["t"], cd["c"]))
            newest = cd["t"][-1]
            with self.lock:
                by_id = {e["id"]: e for e in self.entries}
                for i in ids:
                    e = by_id.get(i)
                    if e is None or e["result"] is not None:
                        continue
                    exit_t = e["bar_t"] + e["exp"] * int(tf) * 60
                    if exit_t in closes:
                        px = closes[exit_t]
                        diff = px - e["entry"]
                        if diff == 0:
                            e["result"] = "tie"
                        else:
                            e["result"] = "win" if (diff > 0) == (e["dir"] == "BUY") else "loss"
                        e["exit"] = px
                    elif newest > exit_t or now - self._due(e) > GIVE_UP:
                        e["result"] = "void"   # свечи выхода нет (перерыв торгов или запись старше окна данных)
                    else:
                        continue
                    changed += 1
        if changed:
            with self.lock:
                self._save()
        return changed
