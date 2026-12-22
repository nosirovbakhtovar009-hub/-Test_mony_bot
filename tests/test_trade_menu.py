import importlib.util
import json
import os
import re
import sys
import tempfile
import threading
import time as real_time
import types

import requests

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, REPO)
sys.path.insert(0, SCR)
spec = importlib.util.spec_from_file_location("botmain", REPO + "/main.py")
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)
from fake_bybit import FakeBybit

ok = True


def check(name, cond, extra=""):
    global ok
    print(("PASS" if cond else "FAIL"), name, extra)
    ok &= bool(cond)


NOW = [1_700_000_000.0]
clock = lambda: NOW[0]
tmp = tempfile.mkdtemp(prefix="trmenu_")
cnt = [0]

SENT = []
m.send = lambda chat, text, kb=None: (SENT.append((chat, text, kb)), {"ok": True})[1]
m.typing = lambda chat: None
OWNER, STRANGER = 111, 222


def new_trader(configured=True, enabled=False, testnet=False, amount=30):
    cnt[0] += 1
    fake = FakeBybit(clock)
    tr = m.trader.Trader(os.path.join(tmp, f"tr{cnt[0]}.json"), "KEY123" if configured else "", "SECRET456" if configured else "",
                         testnet=testnet, session=fake, clock=clock, tz=m.TZ)
    tr.set("amount", amount)
    if enabled:
        tr.set("enabled", True)
    m.TRADER = tr
    return tr, fake


def texts(since=0):
    return [t for _, t, _ in SENT[since:]]


def last():
    return SENT[-1]


def btns(kb):
    return [(b["text"], b["callback_data"]) for row in (kb or {}).get("inline_keyboard", []) for b in row]


def say(chat, text):
    n = len(SENT)
    m.handle_text(chat, text)
    return SENT[n:]


def press(chat, data):
    n = len(SENT)
    m.handle_callback(chat, data)
    return SENT[n:]


m.OWNER_ID = OWNER
tr, fake = new_trader()

# ───────────────────────── меню и права ─────────────────────────
mb = btns(m.main_menu())
check("в главном меню есть «Автоторговля» и «Подключение рынков»", ("🤖 Автоторговля", "trade") in mb and ("🔗 Подключение рынков", "link") in mb, str(mb))
check("справка упоминает /trade и /link", "/trade" in m.help_text() and "/link" in m.help_text())
src = open(REPO + "/main.py", encoding="utf-8").read()
check("команды trade, link, myid добавлены в меню Telegram", all(f'"command": "{c}"' in src for c in ("trade", "link", "myid")))

out = say(STRANGER, "/myid")
check("/myid показывает ID любому", f"<code>{STRANGER}</code>" in out[0][1])
for label, fn in (("/trade", lambda: say(STRANGER, "/trade")), ("/trade amt 99", lambda: say(STRANGER, "/trade amt 99")),
                  ("кнопка trade", lambda: press(STRANGER, "trade")), ("кнопка включить (подтверждено)", lambda: press(STRANGER, "trade:on_yes")),
                  ("кнопка суммы", lambda: press(STRANGER, "trade:set:amt:100")), ("кнопка off", lambda: press(STRANGER, "trade:off")),
                  ("кнопка позиций", lambda: press(STRANGER, "trade:pos")), ("/link", lambda: say(STRANGER, "/link")),
                  ("link:test", lambda: press(STRANGER, "link:test"))):
    calls_before = len(fake.calls)
    out = fn()
    check(f"чужой: {label} → отказ, к бирже не ходили", len(out) == 1 and "только владельцу" in out[0][1] and len(fake.calls) == calls_before, out[0][1][:60] if out else "нет ответа")
check("чужой ничего не изменил", tr.settings["amount"] == 30 and tr.settings["enabled"] is False)
out = say(-100500, "/trade")
check("в группе — отказ «в личной переписке»", "личной переписке" in out[0][1])
out = press(-100500, "link")
check("в группе кнопка link — тоже отказ", "личной переписке" in out[0][1])

m.OWNER_ID = 0
out = say(STRANGER, "/trade")
check("OWNER_ID не задан: /trade объясняет, как задать, и показывает ID", f"OWNER_ID={STRANGER}" in out[0][1] and "не задан владелец" in out[0][1])
out = say(STRANGER, "/link")
check("OWNER_ID не задан: /link показывает инструкцию", "Подключение рынков" in out[0][1] and f"OWNER_ID={STRANGER}" in out[0][1])
out = press(STRANGER, "trade:on_yes")
check("OWNER_ID не задан: включить нельзя", "не задан владелец" in out[0][1] and tr.settings["enabled"] is False)
out = press(STRANGER, "link:test")
check("OWNER_ID не задан: проверка подключения закрыта", "не задан владелец" in out[0][1] and not fake.calls)
m.OWNER_ID = OWNER

m.TRADER, saved = None, m.TRADER
out = say(OWNER, "/trade")
check("нет модуля trader.py: понятное сообщение, бот не падает", "trader.py" in out[0][1])
out = press(OWNER, "link")
check("нет модуля trader.py: /link тоже", "trader.py" in out[0][1])
m.TRADER = saved

# ───────────────────────── панель ─────────────────────────
tr, fake = new_trader()
fake.closed.append({"symbol": "ETHUSDT", "closedPnl": "1.25", "updatedTime": str(int(NOW[0] * 1000))})
out = say(OWNER, "/trade")
txt, kb = out[-1][1], out[-1][2]
check("панель: статус выключена, реальный счёт", "выключена" in txt and "реальный" in txt)
check("панель: настройки", "30 USDT" in txt and "×1" in txt and "<b>3</b>" in txt and "20 USDT" in txt and "тейк 2" in txt, txt[:300])
check("панель: результат за сегодня с биржи", "+1.25 USDT" in txt)
check("панель: кнопки", all(x in dict(btns(kb)).values() for x in ("trade:on", "trade:set:amt", "trade:set:lev", "trade:set:max", "trade:set:loss", "trade:set:tp", "trade:pos", "link", "menu:main")), str(btns(kb)))
check("панель: предупреждение, что это реальные деньги", "реальные деньги" in txt)
fake.fail["/v5/position/closed-pnl"] = requests.ConnectionError("нет сети")
check("панель при сбое биржи: не падает, пишет причину", "получить не удалось" in say(OWNER, "/trade")[-1][1])
fake.fail.clear()
tr_nokey, _ = new_trader(configured=False)
out = say(OWNER, "/trade")
check("панель без ключей: подсказка про /link", "Ключи Bybit не заданы" in out[-1][1] and "за сегодня" not in out[-1][1])
tr, fake = new_trader(testnet=True)
check("панель: тестовая сеть", "тестовая сеть" in say(OWNER, "/trade")[-1][1])

# ───────────────────────── настройки кнопками и командой ─────────────────────────
tr, fake = new_trader()
out = say(OWNER, "/trade amt")
check("/trade amt без значения — экран выбора с пресетами", [b[1] for b in btns(out[-1][2])][:5] == [f"trade:set:amt:{v}" for v in (10, 25, 50, 100, 250)], str(btns(out[-1][2])))
check("на экране выбора отмечено текущее значение ✅", "✅ 10" not in out[-1][1] and any(t.startswith("✅") for t, _ in btns(out[-1][2])) is False)  # текущее 30 — среди пресетов нет
tr.set("amount", 25)
check("текущее значение среди пресетов отмечено", any(t == "✅ 25" for t, _ in btns(say(OWNER, "/trade amt")[-1][2])))
out = say(OWNER, "/trade amt 40")
check("/trade amt 40 → сохранено, панель", tr.settings["amount"] == 40.0 and "Сумма сделки" in out[-1][1] and "40 USDT" in out[-1][1])
out = say(OWNER, "/trade amt 12,5")
check("запятая в числе понимается", tr.settings["amount"] == 12.5)
before = dict(tr.settings)
for bad in ("abc", "-5", "nan", "99999999"):
    out = say(OWNER, f"/trade amt {bad}")
    check(f"/trade amt {bad} → «Не подходит», настройка цела", "Не подходит" in out[-1][1] and tr.settings["amount"] == 12.5, out[-1][1][:80])
out = say(OWNER, "/trade lev 2.5")
check("плечо 2.5 отклонено", "Не подходит" in out[-1][1] and tr.settings["leverage"] == 1)
press(OWNER, "trade:set:lev:5")
press(OWNER, "trade:set:max:2")
press(OWNER, "trade:set:loss:50")
press(OWNER, "trade:set:tp:1")
check("кнопки пресетов меняют настройки", (tr.settings["leverage"], tr.settings["max_positions"], tr.settings["daily_loss"], tr.settings["tp"]) == (5, 2, 50.0, 1))
out = press(OWNER, "trade:set:lev")
check("trade:set:lev без значения → экран плеча", "Плечо" in out[-1][1] and ("✅ ×5", "trade:set:lev:5") in btns(out[-1][2]))
n = len(SENT)
press(OWNER, "trade:set:bogus:1")
press(OWNER, "trade:bogus")
check("неизвестные кнопки игнорируются без падения", len(SENT) == n)
tr.set("leverage", 1)
out = say(OWNER, "/trade amt 1")
check("позиция меньше ~5 USDT — предупреждение", "меньше примерно 5 USDT" in out[-1][1])
tr.set("amount", 30)
tr.set("leverage", 1)

# ───────────────────────── включение ─────────────────────────
tr, fake = new_trader()
out = press(OWNER, "trade:on")
check("«Включить» → экран подтверждения, пока не включено", tr.settings["enabled"] is False and "РЕАЛЬНОМ" in out[-1][1] and "потерять" in out[-1][1]
      and ("✅ Да, включить", "trade:on_yes") in btns(out[-1][2]) and ("Отмена", "trade") in btns(out[-1][2]))
out = press(OWNER, "trade:on_yes")
check("подтверждение → включено", tr.enabled is True and "включена" in out[-1][1] and "ВКЛЮЧЕНА" in out[-1][1] and ("⏹ Выключить", "trade:off") in btns(out[-1][2]))
check("после перезапуска включённость сохранилась", m.trader.Trader(tr.path, "KEY123", "SECRET456").enabled)
out = press(OWNER, "trade:off")
check("«Выключить» → выключено сразу", tr.enabled is False and "выключена" in out[-1][1])

tr, fake = new_trader(testnet=True)
check("подтверждение на тестовой сети говорит «ТЕСТОВОЙ»", "ТЕСТОВОЙ" in press(OWNER, "trade:on")[-1][1])

tr, fake = new_trader(configured=False)
out = press(OWNER, "trade:on")
check("без ключей включить нельзя, объясняет как подключить", "Сначала подключите ключи" in out[-1][1] and "BYBIT_API_KEY" in out[-1][1] and tr.settings["enabled"] is False)
out = press(OWNER, "trade:on_yes")
check("без ключей даже подтверждение не включает", tr.settings["enabled"] is False and "Не включаю" in out[-1][1])

tr, fake = new_trader()
fake.key_info["readOnly"] = 1
out = press(OWNER, "trade:on_yes")
check("ключ только для чтения → не включаем", not tr.settings["enabled"] and "Не включаю" in out[-1][1] and "только для чтения" in out[-1][1])
tr, fake = new_trader()
fake.key_info["permissions"]["ContractTrade"] = []
out = press(OWNER, "trade:on_yes")
check("у ключа нет права торговли → не включаем", not tr.settings["enabled"] and "нет права" in out[-1][1])
tr, fake = new_trader()
fake.fail["/v5/user/query-api"] = (10003, "API key is invalid")
out = press(OWNER, "trade:on_yes")
check("ключ неверный → не включаем, причина показана", not tr.settings["enabled"] and "ключ API не найден" in out[-1][1])
tr, fake = new_trader()
fake.fail["/v5/user/query-api"] = requests.ConnectionError("нет сети")
out = press(OWNER, "trade:on_yes")
check("нет связи с биржей → не включаем", not tr.settings["enabled"] and "нет связи" in out[-1][1])
tr, fake = new_trader()
fake.key_info["permissions"]["Wallet"] = ["AccountTransfer", "Withdraw"]
out = press(OWNER, "trade:on_yes")
check("у ключа есть вывод средств → включено, но с громким предупреждением", tr.enabled and "вывод средств" in out[-1][1])
tr, fake = new_trader(amount=30)
fake.account["list"][0]["totalAvailableBalance"] = "12"
out = press(OWNER, "trade:on_yes")
check("мало свободных USDT → включено, предупреждение", tr.enabled and "Свободно 12.00" in out[-1][1])

# ───────────────────────── позиции ─────────────────────────
tr, fake = new_trader()
out = press(OWNER, "trade:pos")
check("позиций нет", "Сейчас нет" in out[-1][1])
fake.positions.append({"symbol": "SOLUSDT", "side": "Buy", "size": "0.2", "avgPrice": "150", "markPrice": "151.5", "unrealisedPnl": "0.3",
                       "stopLoss": "148.5", "takeProfit": "153", "leverage": "1"})
fake.positions.append({"symbol": "XRPUSDT", "side": "Sell", "size": "10", "avgPrice": "2.2", "markPrice": "2.19", "unrealisedPnl": "-0.1",
                       "stopLoss": "", "takeProfit": "", "leverage": "3"})
out = press(OWNER, "trade:pos")
check("позиции показаны: LONG/SHORT, PnL, SL/TP, прочерки", all(x in out[-1][1] for x in ("LONG", "SHORT", "SOLUSDT", "XRPUSDT", "+0.30", "-0.10", "148.5", "—")), out[-1][1])
fake.fail["/v5/position/list"] = (10003, "bad")
check("позиции: ошибка биржи показана", "Не удалось получить позиции" in press(OWNER, "trade:pos")[-1][1])
fake.fail.clear()

# ───────────────────────── подключение рынков ─────────────────────────
tr, fake = new_trader()
out = say(OWNER, "/link")
txt = out[-1][1]
check("/link: Bybit, Pocket Option, инструкция", all(x in txt for x in ("Bybit", "Pocket Option", "nano ~/bot/.env", "BYBIT_API_KEY", "OWNER_ID", "Вывод средств не включайте", "✅ найден в .env", "это вы")), txt)
check("/link: кнопка проверки", ("🔌 Проверить подключение", "link:test") in btns(out[-1][2]))
check("/link: Pocket Option — только сигналы, без обещаний автоторговли", "сделок не открывает" in txt)
out = press(OWNER, "link:test")
txt = out[-1][1]
check("проверка: ключ принят, торговля есть, вывода нет, баланс", all(x in txt for x in ("ключ принят", "Право торговли", "права вывода средств нет", "капитал 1000.50", "свободно 900.25", "реальный")), txt)
check("проверка: срок ключа и привязка к IP", "2027-01-01" in txt and "любой адрес" in txt)
fake.key_info.update(readOnly=1)
check("проверка: только чтение", "только для чтения" in press(OWNER, "link:test")[-1][1])
fake.key_info.update(readOnly=0)
fake.key_info["permissions"]["Wallet"] = ["Withdraw"]
fake.key_info["ips"] = ["1.2.3.4"]
txt = press(OWNER, "link:test")[-1][1]
check("проверка: вывод средств — предупреждение, IP показан", "вывод средств" in txt and "1.2.3.4" in txt)
fake.fail["/v5/account/wallet-balance"] = (10005, "no")
check("проверка: ошибка биржи показана", "❌ Не получилось" in press(OWNER, "link:test")[-1][1])
fake.fail.clear()
tr, fake = new_trader(configured=False)
txt = say(OWNER, "/link")[-1][1]
check("/link без ключей: «не задан»", "❌ не задан" in txt)
check("проверка без ключей: инструкция", "Ключи не заданы" in press(OWNER, "link:test")[-1][1])
m.BYBIT_TESTNET = 1
check("/link в тестовой сети", "тестовая сеть" in say(OWNER, "/link")[-1][1])
m.BYBIT_TESTNET = 0

# ───────────────────────── отбор сигналов для торговли ─────────────────────────
def mk(symbol="SOLUSDT", d="BUY", price=150.0, atr=1.0, score=5, tf="5", t=1_699_999_700, source="bybit", stale=False, edge=None):
    return {"symbol": symbol, "source": source, "tf": tf, "dir": d, "raw_dir": d, "stale": stale, "closed_at": int(NOW[0]) - 60,
            "cd": {"c": [1.0] * 10, "t": [t], "last": price}, "ind": {}, "ev": {"score": score if d != "SELL" else -score, "atr": atr},
            "edge": edge or {}}


orig_ev, orig_cf = m.evaluate, m.check_filters
m.evaluate = lambda ind, i: None
check("нет данных о прошлой свече → сигнал считается свежим", m.is_fresh_signal(mk()) is True)
m.evaluate = lambda ind, i: {"score": 5}
m.check_filters = lambda ind, i, d, tf: (True, "")
check("на прошлой свече тот же сигнал и фильтры проходили → не свежий", m.is_fresh_signal(mk()) is False)
m.check_filters = lambda ind, i, d, tf: (False, "боковик")
check("на прошлой свече сигнал был, но фильтр не пускал → свежий", m.is_fresh_signal(mk()) is True)
m.evaluate = lambda ind, i: {"score": -5}
m.check_filters = lambda ind, i, d, tf: (True, "")
check("на прошлой свече был противоположный сигнал → свежий", m.is_fresh_signal(mk()) is True)
m.evaluate = lambda ind, i: {"score": 1}
check("на прошлой свече было «ждать» → свежий", m.is_fresh_signal(mk()) is True)
r = mk()
r["cd"]["c"] = [1.0, 2.0]
check("слишком мало свечей → свежий (не падает)", m.is_fresh_signal(r) is True)
m.evaluate = lambda ind, i: None

cands = m.trade_candidates([mk(), mk("ETHUSDT", "SELL"), mk("EURUSD", source="yahoo"), mk("XRPUSDT", "WAIT"), mk("BNBUSDT", stale=True),
                            mk("LTCUSDT", edge={"skip": True}), mk("DOGEUSDT", edge={"skip": False})])
check("кандидаты: Bybit BUY/SELL, пары с нормальной историей; без форекса, «ждать», закрытого рынка и истории «в минусе»",
      [c["symbol"] for c in cands] == ["SOLUSDT", "ETHUSDT", "DOGEUSDT"], str([c["symbol"] for c in cands]))
c = cands[1]
check("сигнал для торговли: id, направление, сила, ATR, цена", c["id"] == "ETHUSDT|5|1699999700|SELL" and c["dir"] == "SELL" and c["score"] == 5
      and c["atr"] == 1.0 and c["price"] == 150.0 and c["closed_at"] == int(NOW[0]) - 60)

# ───────────────────────── run_trading ─────────────────────────
OUT = lambda n: SENT[n:]
tr, fake = new_trader(enabled=True)
n = len(SENT)
m.run_trading([mk()])
msgs = texts(n)
check("сделка открыта, владельцу пришло сообщение", len(fake.posts("/v5/order/create")) == 1 and len(msgs) == 1 and msgs[0].startswith("🤖 <b>Сделка открыта"), str(msgs))
check("сообщение о сделке: пара, LONG, объём, SL, TP", all(x in msgs[0] for x in ("LONG", "SOLUSDT", "0.2", "148.5", "153", "на бирже")), msgs[0])
check("сообщение ушло именно владельцу и с кнопками", SENT[n][0] == OWNER and ("⏹ Выключить", "trade:off") in btns(SENT[n][2]))
n = len(SENT)
m.run_trading([mk()])
check("тот же сигнал повторно: ни ордера, ни сообщения", len(fake.posts("/v5/order/create")) == 1 and len(SENT) == n)
n = len(SENT)
m.run_trading([mk("XRPUSDT", price=2.2, atr=0.01, t=1_699_999_700)])
check("другая пара в том же цикле тоже торгуется (XRP: 30 USDT / 2.2 = 13.6 монет)",
      len(fake.posts("/v5/order/create")) == 2 and fake.posts("/v5/order/create")[1][2]["qty"] == "13.6" and len(SENT) == n + 1,
      str(fake.posts("/v5/order/create")[-1][2]))
tr, fake = new_trader(enabled=True)
fake.account["list"][0]["totalAvailableBalance"] = "5"
n = len(SENT)
m.run_trading([mk()])
check("отказ по правилам риска: ордера нет, сообщения нет, причина в панели", not fake.posts("/v5/order/create") and len(SENT) == n
      and "свободно 5.00" in say(OWNER, "/trade")[-1][1])
tr, fake = new_trader(enabled=True)
fake.fail["/v5/order/create"] = (110007, "not enough")
n = len(SENT)
m.run_trading([mk(), mk("XRPUSDT", price=2.2, atr=0.01, t=1_699_999_701)])
msgs = texts(n)
check("ошибки биржи — одним сообщением на цикл, с пометкой по каждой паре", len(msgs) == 1 and "не открыты" in msgs[0] and "SOLUSDT" in msgs[0], str(msgs))
tr, fake = new_trader(enabled=True)
fake.closed.append({"symbol": "ETHUSDT", "closedPnl": "-30", "updatedTime": str(int(NOW[0] * 1000) - 5)})
n = len(SENT)
m.run_trading([mk(), mk("XRPUSDT", price=2.2, atr=0.01, t=1_699_999_701)])
msgs = texts(n)
check("дневной лимит: автоторговля выключена, владельцу об этом сказано, второй сигнал не обработан", tr.enabled is False and len(msgs) == 1
      and "Автоторговля выключена" in msgs[0] and not fake.posts("/v5/order/create"), str(msgs))
tr, fake = new_trader(enabled=True)
tr.try_open = lambda s: (_ for _ in ()).throw(RuntimeError("сбой"))
n = len(SENT)
m.run_trading([mk()])
check("неожиданное исключение: не падает, владельцу общее сообщение", len(texts(n)) == 1 and "внутренняя ошибка" in texts(n)[0])
tr, fake = new_trader(enabled=False)
n = len(SENT)
m.run_trading([mk()])
check("автоторговля выключена: run_trading ничего не делает", not fake.calls and len(SENT) == n)
m.TRADER = None
m.run_trading([mk()])
check("без модуля trader: run_trading не падает", True)
tr, fake = new_trader(enabled=True)
m.OWNER_ID = 0
n = len(SENT)
m.run_trading([mk()])
check("OWNER_ID=0: сообщений некому слать, но и не падает", len(SENT) == n)
m.OWNER_ID = OWNER

# ───────────────────────── auto_cycle / auto_loop ─────────────────────────
def wait_for(cond, sec=3):
    end = real_time.time() + sec
    while real_time.time() < end:
        if cond():
            return True
        real_time.sleep(0.02)
    return cond()


def mk_full(**kw):
    r = mk(**kw)
    r.update(raw_dir=r["dir"], stale=r["stale"])
    return r


tr, fake = new_trader(enabled=True)
m.scan = lambda tf: [mk_full()]
m.auto_cycle({}, [])
check("auto_cycle: автоторговля включена → ордер ушёл (в отдельном потоке), подписчиков нет", wait_for(lambda: len(fake.posts("/v5/order/create")) == 1))
tr, fake = new_trader(enabled=False)
st = m.auto_cycle({}, [])
real_time.sleep(0.3)
check("auto_cycle: автоторговля выключена → ордеров нет", not fake.posts("/v5/order/create") and st["live"] == 1)
tr, fake = new_trader(enabled=True)
m.TRADER, saved = None, m.TRADER
st = m.auto_cycle({}, [])
check("auto_cycle без модуля trader работает как раньше", st["live"] == 1)
m.TRADER = saved


class Wake:
    def __init__(self):
        self.waits = 0

    def wait(self, t):
        self.waits += 1
        raise SystemExit

    def clear(self):
        pass

    def set(self):
        pass


def run_auto_loop():
    scans = []
    m.scan = lambda tf, pairs=None: (scans.append(tf), [])[1]
    m._wake = Wake()
    with m._subs_lock:
        m.SUBS.clear()
    try:
        m.auto_loop()
    except SystemExit:
        pass
    return len(scans)


tr, fake = new_trader(enabled=True)
check("auto_loop: подписчиков нет, но автоторговля включена → рынок проверяется", run_auto_loop() >= 1)
tr, fake = new_trader(enabled=False)
check("auto_loop: подписчиков нет и автоторговля выключена → рынок не трогаем (как раньше)", run_auto_loop() == 0)

# ───────────────────────── trade_loop ─────────────────────────
class TimeProxy:
    def __getattr__(self, name):
        return getattr(real_time, name)

    def sleep(self, s):
        raise SystemExit


m.time = TimeProxy()


def run_trade_loop():
    n = len(SENT)
    try:
        m.trade_loop()
    except SystemExit:
        pass
    return texts(n)


tr, fake = new_trader(enabled=True)
tr.try_open(mk()["cd"] and m.trade_signal(mk()))
fake.positions.clear()
fake.closed.append({"symbol": "SOLUSDT", "closedPnl": "0.75", "avgExitPrice": "153.0", "updatedTime": str(int(NOW[0] * 1000) + 5)})
msgs = run_trade_loop()
check("trade_loop: сделка закрылась с прибылью — владельцу сообщение", len(msgs) == 1 and "прибыль +0.75" in msgs[0] and "SOLUSDT" in msgs[0] and "153" in msgs[0], str(msgs))
check("trade_loop: повторно то же не сообщает", run_trade_loop() == [])

tr, fake = new_trader(enabled=True)
tr.try_open(m.trade_signal(mk()))
fake.positions.clear()
fake.closed.append({"symbol": "SOLUSDT", "closedPnl": "-0.4", "avgExitPrice": "148.5", "updatedTime": str(int(NOW[0] * 1000) + 5)})
msgs = run_trade_loop()
check("trade_loop: убыток", len(msgs) == 1 and "убыток -0.40" in msgs[0] and msgs[0].startswith("❌"), str(msgs))

tr, fake = new_trader(enabled=True)
tr.try_open(m.trade_signal(mk()))
fake.positions.clear()
NOW[0] += 100
run_trade_loop()
NOW[0] += m.trader.CLOSE_WAIT + 5
msgs = run_trade_loop()
check("trade_loop: результата нет 15 минут — «не удалось получить»", len(msgs) == 1 and "получить не удалось" in msgs[0], str(msgs))

tr, fake = new_trader(enabled=True)
fake.closed.append({"symbol": "ETHUSDT", "closedPnl": "-25", "updatedTime": str(int(NOW[0] * 1000) - 5)})
msgs = run_trade_loop()
check("trade_loop: убыток за день дошёл до лимита → автоторговля выключена и владельцу сообщено", tr.enabled is False and len(msgs) == 1 and "до лимита" in msgs[0], str(msgs))
tr, fake = new_trader(enabled=True)
fake.closed.append({"symbol": "ETHUSDT", "closedPnl": "-5", "updatedTime": str(int(NOW[0] * 1000) - 5)})
check("trade_loop: убыток ниже лимита — молчим", run_trade_loop() == [] and tr.enabled)

tr, fake = new_trader(enabled=True)
tr.trades.append({"id": "u1", "symbol": "SOLUSDT", "dir": "BUY", "status": "unknown", "reason": "ответ биржи не получен", "at": 1})
msgs = run_trade_loop()
check("trade_loop: «неизвестная» сделка — владельцу один раз", len(msgs) == 1 and "Неясно" in msgs[0] and run_trade_loop() == [])

tr, fake = new_trader(enabled=True)
fake.fail["/v5/position/closed-pnl"] = requests.ConnectionError("нет сети")
check("trade_loop: обрыв связи не роняет цикл и не шлёт сообщений", run_trade_loop() == [])
tr, fake = new_trader(enabled=False)
run_trade_loop()
check("trade_loop: выключено и сделок нет → к бирже не ходим", not fake.calls)
tr, fake = new_trader(configured=False)
run_trade_loop()
check("trade_loop: без ключей к бирже не ходим", not fake.calls)
m.time = real_time

# ───────────────────────── start_trading ─────────────────────────
started = []


class DummyThread:
    def __init__(self, target=None, daemon=None, **kw):
        started.append(target)

    def start(self):
        pass


real_thread = m.threading.Thread
m.threading = types.SimpleNamespace(Thread=DummyThread, Lock=threading.Lock, Event=threading.Event, RLock=threading.RLock)


def run_start(owner=OWNER, **kw):
    started.clear()
    m.OWNER_ID = owner
    tr, fake = new_trader(**kw)
    tr.settings["enabled"] = True
    n = len(SENT)
    m.start_trading()
    return tr, texts(n)


tr, msgs = run_start(owner=0)
check("запуск: включено, а OWNER_ID нет → выключаем", tr.settings["enabled"] is False and not msgs)
tr, msgs = run_start(configured=False)
check("запуск: включено, а ключей нет → выключаем", tr.settings["enabled"] is False and not msgs)
tr, msgs = run_start()
check("запуск: всё есть → остаётся включённой, владельцу сообщение, поток проверки сделок запущен",
      tr.enabled and len(msgs) == 1 and "автоторговля включена" in msgs[0] and "реальный счёт" in msgs[0] and started == [m.trade_loop], str(msgs))
tr, msgs = run_start(testnet=True)
check("запуск на тестовой сети говорит об этом", "тестовая сеть" in msgs[0])
started.clear()
m.OWNER_ID = OWNER
tr, fake = new_trader()
n = len(SENT)
m.start_trading()
check("запуск: выключена → молча, но поток для сделок запущен", len(SENT) == n and started == [m.trade_loop])
m.TRADER = None
started.clear()
m.start_trading()
check("запуск без trader.py: ничего не делает", started == [])
m.threading = threading

# ───────────────────────── общие проверки всех отправленных сообщений ─────────────────────────
bad_html, too_long, secret_leak, long_cb = [], [], [], []
for chat, text, kb in SENT:
    stripped = re.sub(r"</?(b|i|code)>", "", text)
    if "<" in stripped.replace("&lt;", "") or len(re.findall(r"<b>", text)) != len(re.findall(r"</b>", text)) \
            or len(re.findall(r"<code>", text)) != len(re.findall(r"</code>", text)):
        bad_html.append(text[:80])
    if len(text) > 4000:
        too_long.append(len(text))
    if "SECRET456" in text or "KEY123" in text:
        secret_leak.append(text[:80])
    for _, data in btns(kb):
        if len(data.encode()) > 64:
            long_cb.append(data)
check(f"во всех {len(SENT)} сообщениях разметка HTML цела", not bad_html, str(bad_html[:3]))
check("ни одно сообщение не длиннее лимита Telegram", not too_long)
check("ключ и секрет Bybit нигде не попали в сообщения", not secret_leak, str(secret_leak[:2]))
check("callback_data кнопок не длиннее 64 байт", not long_cb, str(long_cb[:2]))
check("тесты не создали trader.json в папке бота", not os.path.exists(os.path.join(REPO, "trader.json")))

print("\nИТОГО:", "ALL OK" if ok else "ЕСТЬ ОШИБКИ")
sys.exit(0 if ok else 1)
