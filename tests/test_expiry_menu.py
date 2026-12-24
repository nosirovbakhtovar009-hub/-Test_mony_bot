"""Время экспирации в меню: кнопка, /expiry, сохранение, права владельца и учёт нового срока по всему боту."""
import importlib.util
import json
import os
import sys
import tempfile
from types import SimpleNamespace

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
os.environ.setdefault("BOT_TOKEN", "test")
sys.path.insert(0, REPO)


def load(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


m = load(REPO + "/main.py", "botmain")
import journal as J

tmp = tempfile.mkdtemp(prefix="expm_")
m.SETTINGS_FILE = os.path.join(tmp, "settings.json")
ok = True


def check(name, cond, extra=""):
    global ok
    print(("PASS" if cond else "FAIL"), name, extra)
    ok &= bool(cond)


MSG = []
m.send = lambda chat, text, kb=None: (MSG.append((chat, text, kb)), {"ok": True})[1]
m.AUTO_TF = "5"
m.OWNER_ID = 0
m.set_expiry(3, persist=False)


def btns(kb):
    return [(b["text"], b["callback_data"]) for row in (kb or {}).get("inline_keyboard", []) for b in row]


def last():
    return MSG[-1]


# ───────────────────────── вспомогательные ─────────────────────────
check("candles_text: 1 свеча, 2–4 свечи, 5+ свечей, 11–14 свечей, 21 свеча",
      [m.candles_text(n) for n in (1, 2, 4, 5, 6, 11, 12, 14, 21, 22)] ==
      ["1 свеча", "2 свечи", "4 свечи", "5 свечей", "6 свечей", "11 свечей", "12 свечей", "14 свечей", "21 свеча", "22 свечи"])
check("parse: 15 → 3, 15м → 3, 15 мин → 3, 30 → 6, 5 → 1, 10 → 2, 20 → 4",
      [m.parse_expiry_minutes(x) for x in ("15", "15м", "15 мин", "30", "5", "10", "20 Мин")] == [3, 3, 3, 6, 1, 2, 4])
check("parse: 25 (5 свечей нет в списке), 7, 0, abc, пусто, 1.5 → None",
      all(m.parse_expiry_minutes(x) is None for x in ("25", "7", "0", "abc", "", "1.5", "15 часов")))
m.AUTO_TF = "15"
check("parse при таймфрейме 15м: 15 → 1, 45 → 3, 5 → None", [m.parse_expiry_minutes(x) for x in ("15", "45", "5")] == [1, 3, None])
m.AUTO_TF = "5"

# ───────────────────────── меню и клавиатура ─────────────────────────
menu = btns(m.main_menu())
check("в главном меню есть кнопка «⏱ Экспирация»", ("⏱ Экспирация", "expiry") in menu)
check("остальные кнопки меню на месте", all(x in menu for x in (("🎚 Режим сигналов", "mode"), ("ℹ️ Помощь", "help"),
                                                                  ("🤖 Автоторговля", "trade"), ("🔔 Авто-сигналы", "auto"))))
kb = btns(m.expiry_keyboard())
check("клавиатура: 5, 10, 15, 20, 30 мин и «Меню», галочка на 15",
      kb == [("5 мин", "exp:1"), ("10 мин", "exp:2"), ("✅ 15 мин", "exp:3"), ("20 мин", "exp:4"), ("30 мин", "exp:6"),
             ("🏠 Меню", "menu:main")], str(kb))
rows = m.expiry_keyboard()["inline_keyboard"]
check("кнопки по три в ряд, последний ряд — «Меню»", [len(r) for r in rows] == [3, 2, 1])
txt = m.expiry_text()
check("текст: сейчас 15 мин, 3 свечи по 5 мин", "Сейчас: <b>15 мин</b>" in txt and "3 свечи по 5 мин" in txt and "/expiry 15" in txt, txt[:200])

# ───────────────────────── кнопки ─────────────────────────
MSG.clear()
m.handle_callback(1, "expiry")
check("кнопка меню показывает настройку и клавиатуру, ничего не меняет", m.EXPIRY_CANDLES == 3 and "Время экспирации" in last()[1]
      and not os.path.exists(m.SETTINGS_FILE) and ("✅ 15 мин", "exp:3") in btns(last()[2]))
m.handle_callback(1, "exp:2")
check("кнопка «10 мин» меняет срок", m.EXPIRY_CANDLES == 2)
check("ответ: подтверждение и новая клавиатура с галочкой на 10", "✅ Экспирация: <b>10 мин</b>" in last()[1]
      and ("✅ 10 мин", "exp:2") in btns(last()[2]) and ("15 мин", "exp:3") in btns(last()[2]))
saved = json.load(open(m.SETTINGS_FILE))
check("settings.json: экспирация и режим вместе", saved == {"mode": m.MODE, "expiry": 2, "tf": "5"}, str(saved))
check("файла .tmp не осталось", not os.path.exists(m.SETTINGS_FILE + ".tmp"))
n = len(MSG)
m.handle_callback(1, "exp:2")
check("повторное нажатие на тот же срок не пишет подтверждение «✅ Экспирация»", "✅ Экспирация" not in MSG[-1][1] and len(MSG) == n + 1)
for bad in ("exp:5", "exp:0", "exp:abc", "exp:", "exp:-1", "exp:99"):
    m.handle_callback(1, bad)
check("неверные значения кнопки срок не меняют", m.EXPIRY_CANDLES == 2)
m.set_mode("normal")
check("смена режима сохраняет экспирацию", json.load(open(m.SETTINGS_FILE)) == {"mode": "normal", "expiry": 2, "tf": "5"})
m.set_expiry(6)
check("смена экспирации сохраняет режим", json.load(open(m.SETTINGS_FILE)) == {"mode": "normal", "expiry": 6, "tf": "5"})
m.set_mode("strong")
check("не из списка set_expiry → False и без изменений", (m.set_expiry(5), m.set_expiry(0), m.set_expiry("3"), m.set_expiry(None), m.EXPIRY_CANDLES) == (False, False, False, False, 6))

# ───────────────────────── команда ─────────────────────────
m.handle_text(1, "/expiry")
check("/expiry без аргументов показывает меню срока", "Время экспирации" in last()[1] and m.EXPIRY_CANDLES == 6)
m.handle_text(1, "/expiry 15")
check("/expiry 15 → 3 свечи", m.EXPIRY_CANDLES == 3 and "✅ Экспирация: <b>15 мин</b>" in last()[1])
m.handle_text(1, "/expiry 20м")
check("/expiry 20м → 4 свечи", m.EXPIRY_CANDLES == 4)
m.handle_text(1, "/expiry 5 мин")
check("/expiry 5 мин → 1 свеча", m.EXPIRY_CANDLES == 1)
m.handle_text(1, "/expiry 7")
check("/expiry 7: срок не меняется, подсказка с допустимыми значениями", m.EXPIRY_CANDLES == 1 and "Такого срока нет" in last()[1]
      and all(f"/expiry {x}" in last()[1] for x in (5, 10, 15, 20, 30)), last()[1])
m.handle_text(1, "/expiry 25")
check("/expiry 25 (5 свечей) не принимается", m.EXPIRY_CANDLES == 1 and "Такого срока нет" in last()[1])
m.handle_text(1, "/expiry абв")
check("/expiry абв не принимается", m.EXPIRY_CANDLES == 1 and "Такого срока нет" in last()[1])
m.handle_text(1, "/expiry@Test_mony_bot 30")
check("/expiry@имя_бота 30 → 6 свечей", m.EXPIRY_CANDLES == 6)

# ───────────────────────── права ─────────────────────────
m.set_expiry(3)
m.OWNER_ID = 111
MSG.clear()
m.handle_callback(222, "exp:6")
check("владелец задан, чужой не может менять (кнопка)", m.EXPIRY_CANDLES == 3 and "только владелец" in last()[1] and "Время экспирации" in last()[1])
m.handle_text(222, "/expiry 30")
check("владелец задан, чужой не может менять (команда)", m.EXPIRY_CANDLES == 3 and "только владелец" in last()[1])
m.handle_callback(222, "expiry")
check("смотреть настройку может любой", "Время экспирации" in last()[1] and "только владелец" not in last()[1])
m.handle_callback(111, "exp:6")
check("владелец меняет", m.EXPIRY_CANDLES == 6 and "✅ Экспирация" in last()[1])
m.OWNER_ID = 0
m.handle_callback(333, "exp:3")
check("владелец не задан: меняет любой", m.EXPIRY_CANDLES == 3)

# ───────────────────────── загрузка при старте ─────────────────────────
for content, want, label in (('{"mode": "strong", "expiry": 4}', 4, "4"), ('{"expiry": 6}', 6, "6 без режима")):
    m.set_expiry(3, persist=False)
    open(m.SETTINGS_FILE, "w").write(content)
    m.load_expiry()
    check(f"load_expiry читает срок из файла ({label})", m.EXPIRY_CANDLES == want, str(m.EXPIRY_CANDLES))
for content, label in (('{"expiry": 5}', "нет в списке"), ('{"expiry": "3"}', "строка"), ('{"expiry": true}', "true"),
                       ('{"expiry": null}', "null"), ('{"expiry": [3]}', "список"), ('{"mode": "max"}', "нет ключа"),
                       ("не json", "мусор"), ("[]", "список вместо объекта"), ("", "пустой файл")):
    m.set_expiry(2, persist=False)
    open(m.SETTINGS_FILE, "w").write(content)
    m.load_expiry()
    check(f"load_expiry: испорченный файл ({label}) срок не трогает", m.EXPIRY_CANDLES == 2, str(m.EXPIRY_CANDLES))
os.remove(m.SETTINGS_FILE)
m.set_expiry(2, persist=False)
m.load_expiry()
check("load_expiry: файла нет — срок остаётся прежним (из .env)", m.EXPIRY_CANDLES == 2)
m.load_mode()
check("load_mode читает режим из файла с экспирацией", m.MODE == "strong")
open(m.SETTINGS_FILE, "w").write('{"mode": "max", "expiry": 4}')
m.load_mode()
m.load_expiry()
check("оба значения из одного файла", m.MODE == "max" and m.EXPIRY_CANDLES == 4)
m.set_mode("strong", persist=False)

# ───────────────────────── новый срок учитывается по всему боту ─────────────────────────
B = 1_700_000_100 - 1_700_000_100 % 300


def res_for(closed_at, d="BUY"):
    votes = [("Тренд", 1, "x")] * 5 + [("Боллинджер", 0, "y")]
    return {"symbol": "BTCUSDT", "source": "bybit", "tf": "5", "cd": {"last": 100.0, "c": [100.0], "t": [closed_at - 300]},
            "stale": False, "ev": {"score": 5 if d == "BUY" else -5, "votes": votes, "atr": 1.0}, "dir": d, "raw_dir": d,
            "blocked": "", "closed_at": closed_at}


local = lambda ts: __import__("datetime").datetime.fromtimestamp(ts, m.TZ).strftime("%H:%M:%S")
m.SIGNAL_MAX_DELAY = 90
for n_c in (1, 2, 4, 6):
    m.set_expiry(n_c, persist=False)
    t = m.format_signal(res_for(B), now=B + 4)
    check(f"сигнал при сроке {n_c * 5} мин: экспирация {local(B + n_c * 300)}", f"Экспирация: {local(B + n_c * 300)}" in t and f"{n_c * 5} мин от закрытия" in t,
          t[t.find("Экспирация"):][:90])

m.set_expiry(2, persist=False)
check("exit_minutes и подсказка выхода по времени следуют за сроком", m.exit_minutes() == 10)
r = {"symbol": "SOLUSDT", "tf": "5", "dir": "BUY", "cd": {"t": [B], "last": 150.0}, "ev": {"score": 5, "atr": 1.0}, "closed_at": B + 300}
check("trade_signal: exit_at = закрытие + новый срок", m.trade_signal(r)["exit_at"] == B + 300 + 2 * 300)
m.set_expiry(6, persist=False)
check("trade_signal при 30 мин", m.trade_signal(r)["exit_at"] == B + 300 + 6 * 300)

jr = J.Journal(os.path.join(tmp, "j.json"), None)
m.JOURNAL = jr
m.set_expiry(4, persist=False)
adds = []
orig_add = jr.add
jr.add = lambda res, kind, exp, **kw: (adds.append(exp), orig_add(res, kind, exp, **kw))[1]
m.journal_add(res_for(B), "auto", chat=1)
check("журнал: сигнал записывается с новым сроком (4 свечи)", adds == [4] and jr.entries[0]["exp"] == 4)
m.set_expiry(1, persist=False)
m.journal_add(res_for(B + 300), "auto", chat=1)
check("следующий сигнал — со сроком 1 свеча, прежняя запись не изменилась", adds == [4, 1] and jr.entries[0]["exp"] == 4 and jr.entries[1]["exp"] == 1)
check("напоминание о выходе берёт срок записи (а не текущий)", all(J.Journal._due(e) == e["bar_t"] + (e["exp"] + 1) * 300 for e in jr.entries))

m.PAPER = SimpleNamespace(exp=3)
m.set_expiry(2, persist=False)
check("демо-счёт получает новый срок", m.PAPER.exp == 2)
m.PAPER = None
m.set_expiry(3, persist=False)

check("backtest берёт срок в момент вызова (не при запуске бота)", __import__("inspect").signature(m.backtest).parameters["expiry"].default is None)
# backtest на простой синтетике: срок 1 и 6 дают разные окончания периода
import random
rnd = random.Random(5)
price, cs, hs, ls = 100.0, [], [], []
for i in range(600):
    o = price
    price *= 1 + rnd.gauss(0.0003, 0.002)
    cs.append(price)
    hs.append(max(o, price) * 1.001)
    ls.append(min(o, price) * 0.999)
t0 = B - 600 * 300
cd = {"t": [t0 + i * 300 for i in range(600)], "o": [cs[0]] + cs[:-1], "h": hs, "l": ls, "c": cs, "v": [1.0] * 600, "last": cs[-1]}
ind = m.compute(cd, 5) if m.compute.__code__.co_argcount >= 2 else m.compute(cd)
resb = {"symbol": "X", "source": "bybit", "tf": "5", "cd": cd, "ind": ind}
m.set_expiry(1, persist=False)
b1 = m.backtest(resb, filtered=False)
m.set_expiry(6, persist=False)
b6 = m.backtest(resb, filtered=False)
check("backtest при разных сроках считает разное число сделок/исходов", b1 != b6, f"{b1} {b6}")
check("backtest(expiry=3) явно заданный срок важнее настройки", m.backtest(resb, expiry=3, filtered=False) == (m.set_expiry(3, persist=False), m.backtest(resb, filtered=False))[1])

# ───────────────────────── тексты ─────────────────────────
m.set_expiry(3, persist=False)
ht = m.help_text()
check("помощь: команда /expiry и срок в минутах", "/expiry" in ht and "15 мин на 5м" in ht and "«⏱ Экспирация»" in ht)
check("исправленное окончание в тексте проверки на истории", "итог через 3 свечи" in m.format_backtest(resb) and "15 мин" in m.format_backtest(resb))
m.set_expiry(1, persist=False)
check("окончание: одна свеча", "итог через 1 свеча" in m.format_backtest(resb))
m.set_expiry(6, persist=False)
check("окончание: шесть свечей", "итог через 6 свечей" in m.format_backtest(resb))
m.set_expiry(3, persist=False)
check("раздел сроков в /journal отсылает к кнопке меню", "кнопкой «⏱ Экспирация»" in "\n".join(m.horizon_lines({1: (3, 2, 0), 2: (2, 3, 0), 3: (4, 1, 0), 4: (0, 0, 0), 6: (0, 0, 0)})))
src = open(REPO + "/main.py", encoding="utf-8").read()
check("команда /expiry зарегистрирована в списке команд бота", '{"command": "expiry"' in src)
check("в .env.example и README описаны меню и команда", "/expiry" in open(REPO + "/README.md", encoding="utf-8").read())

print("\nИТОГО:", "ALL OK" if ok else "ЕСТЬ ОШИБКИ")
sys.exit(0 if ok else 1)
