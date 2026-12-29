"""Учебный мартингейл: только виртуальные деньги, заявок на биржу здесь нет и быть не может.

Робот покупает; если цена падает на STEP — докупает в MULT раз больше; когда цена поднимается выше средней на
TAKE — закрывает всё и начинает заново. Показывает и мелкие плюсы, и то, как счёт сгорает на долгом падении.
"""
import json
import os
import threading

BALANCE = 1000.0      # стартовый виртуальный счёт, $
FIRST = 20.0          # объём первой покупки, $
MULT = 1.7            # во сколько раз больше каждая докупка
STEP = 0.005          # докупка через каждые 0,5 % падения
TAKE = 0.003          # закрытие: на 0,3 % выше средней цены
LEVERAGE = 100        # больше этого плеча докупать нельзя
FEE = 0.00055         # комиссия за сторону
MAINT = 0.005         # при таком остатке от объёма биржа закрывает позицию принудительно


def new_state(symbol):
    return {"symbol": symbol, "balance": BALANCE, "qty": 0.0, "cost": 0.0, "level": 0, "last_buy": 0.0,
            "size": FIRST, "wins": 0, "max_level": 0, "worst": 0.0, "blown": False, "last_t": 0}


def _buy(s, price, usd):
    s["qty"] += usd / price
    s["cost"] += usd
    s["balance"] -= usd * FEE
    s["level"] += 1
    s["last_buy"], s["size"] = price, usd * MULT
    s["max_level"] = max(s["max_level"], s["level"])


def floating(s, price):
    return s["qty"] * price - s["cost"]


def step(s, o, h, l, c):
    """Одна свеча. Возвращает список событий: ('buy', уровень, цена), ('win', уровней, прибыль), ('blown', цена)."""
    events = []
    if s["blown"]:
        return events
    if not s["qty"]:
        _buy(s, o, FIRST)
    added = False
    while True:  # сначала худшее: падение внутри свечи
        price = min(s["last_buy"] * (1 - STEP), o)
        if price < l or s["cost"] + s["size"] > max(s["balance"], 0) * LEVERAGE:
            break
        if s["balance"] + floating(s, price) <= s["qty"] * price * MAINT:
            break
        _buy(s, price, s["size"])
        added = True
        events.append(("buy", s["level"], price))
    loss = floating(s, l)
    s["worst"] = min(s["worst"], loss)
    if s["balance"] + loss <= s["qty"] * l * MAINT:
        # цена, на которой остаток равен порогу принудительного закрытия
        price = max(l, (s["cost"] - s["balance"]) / (s["qty"] * (1 - MAINT)))
        s["worst"] = -s["balance"]
        s.update(balance=0.0, qty=0.0, cost=0.0, blown=True)
        events.append(("blown", price))
        return events
    target = s["cost"] / s["qty"] * (1 + TAKE)
    # если в этой свече докупали, максимум мог быть ДО падения: верим только цене закрытия
    if (c if added else h) >= target:
        gain = floating(s, target) - s["qty"] * target * FEE
        s["balance"] += gain
        events.append(("win", s["level"], gain))
        s.update(qty=0.0, cost=0.0, level=0, size=FIRST, wins=s["wins"] + 1)
    return events


def report(s, price):
    lines = [f"Счёт: <b>{s['balance']:.2f} $</b> (старт {BALANCE:.0f} $)",
             f"Прибыльных закрытий: {s['wins']}",
             f"Самая длинная серия: {s['max_level']} покупок",
             f"Самый большой минус по открытым: {s['worst']:.2f} $"]
    if s["blown"]:
        lines.append("💥 <b>Счёт сгорел.</b> Все мелкие плюсы пропали вместе с депозитом.")
    elif s["qty"]:
        lines.append(f"Открыто сейчас: {s['level']} покупок на {s['cost']:.0f} $, результат "
                     f"<b>{floating(s, price):+.2f} $</b>")
    return "\n".join(lines)


def history(symbol, cd):
    """Прогон по истории: итоговое состояние, цена в конце и число свечей, до момента сгорания."""
    s, n = new_state(symbol), 0
    for n, row in enumerate(zip(cd["o"], cd["h"], cd["l"], cd["c"]), 1):
        step(s, *row)
        if s["blown"]:
            break
    return s, cd["c"][n - 1], n


class Sim:
    """Виртуальный счёт, который идёт по свежим минутным свечам и переживает перезапуск."""

    def __init__(self, path):
        self.path, self.lock = path, threading.Lock()
        try:
            with open(path, encoding="utf-8") as f:
                self.data = json.load(f)
        except (OSError, ValueError):
            self.data = {}

    def _save(self):
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self.data, f)
        os.replace(tmp, self.path)

    def start(self, chat, symbol, last_t):
        with self.lock:
            self.data[str(chat)] = dict(new_state(symbol), last_t=last_t)
            self._save()

    def stop(self, chat):
        with self.lock:
            s = self.data.pop(str(chat), None)
            self._save()
        return s

    def get(self, chat):
        with self.lock:
            s = self.data.get(str(chat))
            return dict(s) if s else None

    def active(self):
        with self.lock:
            return [(int(c), s["symbol"]) for c, s in self.data.items() if not s["blown"]]

    def feed(self, chat, symbol, cd):
        """Прогоняет новые закрытые свечи. Возвращает события, о которых стоит написать."""
        with self.lock:
            s = self.data.get(str(chat))
            if not s or s["symbol"] != symbol:
                return []
            out, seen = [], s["last_t"]
            for t, o, h, l, c in zip(cd["t"], cd["o"], cd["h"], cd["l"], cd["c"]):
                if t <= seen:
                    continue
                s["last_t"] = t
                for e in step(s, o, h, l, c):
                    if e[0] == "blown" or (e[0] == "buy" and e[1] >= 5) or (e[0] == "win" and e[1] >= 5):
                        out.append(e)
            self._save()
            return out
