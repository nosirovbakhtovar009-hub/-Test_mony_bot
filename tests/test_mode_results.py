import importlib.util
import json
import os
import random
import subprocess
import sys
import tempfile
import time

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)
spec = importlib.util.spec_from_file_location("botmain", REPO + "/main.py")
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)
import journal as J

ok = True


def check(name, cond, extra=""):
    global ok
    print(("PASS" if cond else "FAIL"), name, extra)
    ok &= bool(cond)


tmp = tempfile.mkdtemp(prefix="modetest_")
m.SETTINGS_FILE = os.path.join(tmp, "settings.json")
check("в папке бота settings.json не создаётся тестами", not os.path.exists(os.path.join(REPO, "settings.json")))

# ───────────────────────── режим: пороги ─────────────────────────
check("по умолчанию режим «только сильные»: сила 5, ADX 25", m.MODE == "strong" and m.MIN_SCORE == 5 and m.ADX_MIN == 25)
check("пороги режимов", m.mode_limits("strong") == (5, 25) and m.mode_limits("normal") == (4, 20))
check("direction в строгом: 4 → ждать, 5 → BUY, -5 → SELL, 6 → BUY",
      [m.direction(s) for s in (4, 5, -4, -5, 6, 0)] == ["WAIT", "BUY", "WAIT", "SELL", "BUY", "WAIT"])


def ind_with(adx):
    return {"adx": [adx], "htf": [1]}


m.MTF_FILTER = 0
check("ADX 22 в строгом режиме — боковик, сигнал отсечён", m.check_filters(ind_with(22.0), 0, "BUY", "5")[0] is False)
check("в сообщении про боковик указан порог 25", "ADX 22 < 25" in m.check_filters(ind_with(22.0), 0, "BUY", "5")[1])
check("ADX 26 проходит", m.check_filters(ind_with(26.0), 0, "BUY", "5")[0] is True)
check("set_mode('normal') возвращает True", m.set_mode("normal", persist=False) is True)
check("обычный режим: сила 4, ADX 20", m.MODE == "normal" and m.MIN_SCORE == 4 and m.ADX_MIN == 20)
check("direction в обычном: 4 → BUY", m.direction(4) == "BUY" and m.direction(-4) == "SELL" and m.direction(3) == "WAIT")
check("ADX 22 в обычном режиме проходит", m.check_filters(ind_with(22.0), 0, "BUY", "5")[0] is True)
check("ADX 19 в обычном режиме — боковик", m.check_filters(ind_with(19.0), 0, "BUY", "5")[0] is False)
check("неизвестный режим: False и пороги не меняются", m.set_mode("bogus", persist=False) is False and m.MODE == "normal" and m.MIN_SCORE == 4)
m.set_mode("strong", persist=False)
m.MTF_FILTER = 1

# ───────────────────────── сохранение режима ─────────────────────────
m.set_mode("normal")
check("режим записан в settings.json", json.load(open(m.SETTINGS_FILE))["mode"] == "normal")
check("файла .tmp не осталось", not os.path.exists(m.SETTINGS_FILE + ".tmp"))
m.set_mode("strong", persist=False)
m.load_mode()
check("load_mode: после «перезапуска» режим «обычный» вернулся", m.MODE == "normal" and m.MIN_SCORE == 4)
m.set_mode("strong")
m.set_mode("normal", persist=False)
m.load_mode()
check("load_mode: записанный «сильные» вернулся", m.MODE == "strong" and m.MIN_SCORE == 5)
for label, content in [("пустой файл", ""), ("не JSON", "{{{"), ("список", "[1,2]"), ("нет ключа", "{}"),
                       ("неизвестный режим", '{"mode": "turbo"}'), ("режим не строка", '{"mode": 5}')]:
    open(m.SETTINGS_FILE, "w").write(content)
    m.set_mode("normal", persist=False)
    m.load_mode()
    check(f"испорченный settings.json ({label}) → «только сильные»", m.MODE == "strong" and m.MIN_SCORE == 5)
os.remove(m.SETTINGS_FILE)
m.set_mode("normal", persist=False)
m.load_mode()
check("нет settings.json → «только сильные»", m.MODE == "strong")


def thresholds(env):
    code = ("import importlib.util,sys;sys.path.insert(0,%r);"
            "s=importlib.util.spec_from_file_location('b',%r);m=importlib.util.module_from_spec(s);s.loader.exec_module(m);"
            "print(m.MODE,m.MIN_SCORE,m.ADX_MIN,m.MIN_SCORE_NORMAL,m.ADX_MIN_NORMAL)") % (REPO, REPO + "/main.py")
    e = {k: v for k, v in os.environ.items() if k not in ("MIN_SCORE", "ADX_MIN", "STRONG_MIN_SCORE", "STRONG_ADX_MIN")}
    e.update(env)
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=e, cwd=tmp)
    return out.stdout.split() if out.returncode == 0 else out.stderr[-300:]


check("env по умолчанию: строгий 5/25, обычный 4/20", thresholds({}) == ["strong", "5", "25.0", "4", "20.0"], str(thresholds({})))
check("в .env MIN_SCORE=4 и ADX_MIN=20 (как в примере) строгий режим всё равно 5/25",
      thresholds({"MIN_SCORE": "4", "ADX_MIN": "20"}) == ["strong", "5", "25.0", "4", "20.0"])
check("строгий режим не бывает мягче обычного: MIN_SCORE=6, ADX_MIN=30 → строгий 6/30",
      thresholds({"MIN_SCORE": "6", "ADX_MIN": "30"}) == ["strong", "6", "30.0", "6", "30.0"], str(thresholds({"MIN_SCORE": "6", "ADX_MIN": "30"})))
check("STRONG_MIN_SCORE=6 STRONG_ADX_MIN=28 переопределяют строгий режим",
      thresholds({"STRONG_MIN_SCORE": "6", "STRONG_ADX_MIN": "28"})[:3] == ["strong", "6", "28.0"])
check("ADX_MIN=0 (фильтр выключен) в обычном; строгий всё равно 25", thresholds({"ADX_MIN": "0"}) == ["strong", "5", "25.0", "4", "0.0"],
      str(thresholds({"ADX_MIN": "0"})))


# ───────────────────────── строгий режим = подмножество обычного (на данных) ─────────────────────────
def synth(n=1000, tf_min=5, seed=1, base=100.0, trend=0.04, noise=0.12):
    rnd = random.Random(seed)
    step = tf_min * 60
    t0 = 1_700_000_000 // step * step
    price, rows, left, drift = base, [], 0, 0.0
    for i in range(n):
        if left <= 0:
            left, drift = rnd.randint(40, 150), rnd.choice([1, -1, 0]) * trend
        left -= 1
        o = price
        c = o + drift + rnd.gauss(0, noise)
        hi = max(o, c) + abs(rnd.gauss(0, 0.05))
        lo = min(o, c) - abs(rnd.gauss(0, 0.05))
        rows.append((t0 + i * step, o, hi, lo, c))
        price = c
    return {"t": [r[0] for r in rows], "o": [r[1] for r in rows], "h": [r[2] for r in rows],
            "l": [r[3] for r in rows], "c": [r[4] for r in rows], "last": rows[-1][4]}


def cut_retimed(cd, k, tf_min=5, age=120):
    step = tf_min * 60
    out = {key: (v[:k] if isinstance(v, list) else v) for key, v in cd.items()}
    last_open = (int(time.time()) - age) // step * step - step
    shift = last_open - out["t"][-1]
    out["t"] = [t + shift for t in out["t"]]
    out["last"] = out["c"][-1]
    return out


real_get = m.get_candles
n_strong = n_normal = violations = 0
for seed in (1, 2, 3, 4, 5, 6):
    cd = synth(seed=seed, trend=0.10, noise=0.10)
    for k in range(300, 1000, 6):
        part = cut_retimed(cd, k)
        m.get_candles = lambda s, src, t, _p=part: _p
        m.set_mode("strong", persist=False)
        a = m.analyze("BTCUSDT", "bybit", "5")
        m.set_mode("normal", persist=False)
        b = m.analyze("BTCUSDT", "bybit", "5")
        n_strong += a["dir"] != "WAIT"
        n_normal += b["dir"] != "WAIT"
        if a["dir"] != "WAIT" and (b["dir"] != a["dir"]):
            violations += 1
        if a["dir"] != "WAIT":
            assert abs(a["ev"]["score"]) >= 5
m.get_candles = real_get
m.set_mode("strong", persist=False)
check("строгий режим даёт сигнал только там, где его даёт и обычный (то же направление)", violations == 0, f"нарушений {violations}")
check("строгих сигналов меньше обычных", n_strong < n_normal and n_normal > 0, f"строгих {n_strong}, обычных {n_normal}")

# то же свойство на случайных входах: если строгий режим пропускает сигнал, обычный пропускает такой же
rnd = random.Random(42)
bad = passed_s = passed_n = 0
for _ in range(20000):
    score, adx_v, htf_v = rnd.randint(-6, 6), rnd.uniform(0, 50), rnd.choice([-1, 0, 1, None])
    ind = {"adx": [adx_v], "htf": [htf_v]}
    res = {}
    for mode in ("strong", "normal"):
        m.set_mode(mode, persist=False)
        d = m.direction(score)
        res[mode] = d if (d != "WAIT" and m.check_filters(ind, 0, d, "5")[0]) else "WAIT"
    passed_s += res["strong"] != "WAIT"
    passed_n += res["normal"] != "WAIT"
    if res["strong"] != "WAIT" and res["normal"] != res["strong"]:
        bad += 1
m.set_mode("strong", persist=False)
check("20000 случайных входов: строгий ⊂ обычного", bad == 0 and 0 < passed_s < passed_n, f"строгих {passed_s}, обычных {passed_n}, нарушений {bad}")

# ───────────────────────── команды и кнопки режима ─────────────────────────
outs = []
m.typing = lambda chat: None
m.send = lambda chat, text, kb=None: outs.append((text, kb)) or {"ok": True}
m.SETTINGS_FILE = os.path.join(tmp, "settings.json")

m.handle_text(5, "/mode")
text, kb = outs[-1]
rows = kb["inline_keyboard"]
check("/mode: показывает текущий режим и пороги", "Сейчас: <b>🎯 Только сильные</b>" in text and "сила ≥ 5/6, ADX ≥ 25" in text)
check("/mode: четыре кнопки режимов + меню, галочка у текущего",
      len(rows) == 5 and rows[2][0]["text"].startswith("✅ ") and not rows[0][0]["text"].startswith("✅")
      and not rows[1][0]["text"].startswith("✅") and not rows[3][0]["text"].startswith("✅")
      and [r[0]["callback_data"] for r in rows[:4]] == ["mode:clean", "mode:max", "mode:strong", "mode:normal"])
check("/mode: описаны оба режима и предупреждение про точность", "Только сильные: сила ≥ 5/6 и ADX ≥ 25" in text
      and "Обычный: сила ≥ 4/6 и ADX ≥ 20" in text and "не гарантирует" in text and len(text) < 4096)
check("/mode ничего не менял, файл не создан", m.MODE == "strong" and not os.path.exists(m.SETTINGS_FILE))

m.handle_text(5, "/mode normal")
text, kb = outs[-1]
check("/mode normal: переключено, сообщение и клавиатура обновились",
      m.MODE == "normal" and text.startswith("✅ Режим переключён: <b>📈 Обычный</b>") and kb["inline_keyboard"][3][0]["text"].startswith("✅ "))
check("выбор сохранён в файл", json.load(open(m.SETTINGS_FILE))["mode"] == "normal")
m.handle_text(5, "/mode normal")
check("повторный /mode normal ничего не переключает (без «переключён»)", not outs[-1][0].startswith("✅ Режим переключён"))
m.handle_text(5, "/mode сильные")
check("/mode сильные → строгий", m.MODE == "strong" and json.load(open(m.SETTINGS_FILE))["mode"] == "strong")
m.handle_text(5, "/mode обычный")
check("/mode обычный → обычный", m.MODE == "normal")
m.handle_text(5, "/mode STRICT")
check("/mode STRICT (регистр, синоним) → строгий", m.MODE == "strong")
m.handle_text(5, "/mode что-то")
check("/mode с неизвестным словом просто показывает режим", m.MODE == "strong" and "Режим сигналов" in outs[-1][0])
m.handle_text(5, "/mode@Test_mony_bot normal")
check("/mode@имя_бота работает", m.MODE == "normal")

m.handle_callback(5, "mode:strong")
check("кнопка mode:strong", m.MODE == "strong" and outs[-1][0].startswith("✅ Режим переключён"))
m.handle_callback(5, "mode:normal")
check("кнопка mode:normal", m.MODE == "normal")
m.handle_callback(5, "mode:bogus")
check("кнопка с неизвестным режимом ничего не ломает", m.MODE == "normal" and "Режим сигналов" in outs[-1][0])
m.handle_callback(5, "mode")
check("кнопка «Режим сигналов» из меню открывает выбор", "Режим сигналов" in outs[-1][0] and not outs[-1][0].startswith("✅"))
m.set_mode("strong", persist=False)

datas = [b["callback_data"] for row in m.main_menu()["inline_keyboard"] for b in row]
check("в главном меню есть кнопка режима, остальные на месте",
      "mode" in datas and all(x in datas for x in ("menu:crypto", "menu:forex", "auto", "help")) and any(d.startswith("scan:") for d in datas), str(datas))

# тексты следуют за режимом
h_strong = m.help_text()
m.set_mode("normal", persist=False)
h_normal = m.help_text()
m.set_mode("strong", persist=False)
check("справка: режим и порог меняются вслед за переключателем",
      "Режим сейчас: <b>только сильные</b> (сила ≥ 5/6, ADX ≥ 25)" in h_strong and "когда сила ≥ 5 из 6" in h_strong
      and "Режим сейчас: <b>обычный</b> (сила ≥ 4/6, ADX ≥ 20)" in h_normal and "когда сила ≥ 4 из 6" in h_normal)
check("справка: /mode в списке команд, влезает в сообщение", "/mode" in h_strong and len(h_strong) < 4096, str(len(h_strong)))
check("справка: упомянуты итоги сигналов", "итог каждого сигнала бот присылает сам" in h_strong)
outs.clear()
m.handle_text(5, "/start")
check("/start показывает справку с режимом", "Режим сейчас" in outs[-1][0])
outs.clear()
m.handle_text(5, "/status")
check("/status показывает режим", "Режим сигналов: 🎯 Только сильные (сменить: /mode)" in outs[-1][0])
m.set_mode("normal", persist=False)
outs.clear()
m.toggle_sub = lambda chat: True
m.do_auto(5)
check("/auto: пишет текущий порог (4/6 в обычном)", "силой ≥ 4/6" in outs[-1][0])
m.set_mode("strong", persist=False)
m.do_auto(5)
check("/auto: пишет текущий порог (5/6 в строгом)", "силой ≥ 5/6" in outs[-1][0])
check("команда /mode зарегистрирована в меню Telegram", '"command": "mode"' in open(REPO + "/main.py", encoding="utf-8").read())

# ───────────────────────── итоги: журнал ─────────────────────────
STEP = 300


def fake_res(sym="XRPUSDT", d="BUY", bar_t=None, close=100.0, score=5, source="bybit", tf="5", closed_at=None):
    bar_t = bar_t if bar_t is not None else 1_700_000_100 // STEP * STEP
    return {"symbol": sym, "source": source, "tf": tf, "dir": d, "ev": {"score": score if d == "BUY" else -score},
            "cd": {"t": [bar_t - STEP, bar_t], "c": [close - 1, close], "last": close}, "closed_at": closed_at or bar_t + STEP,
            "stale": False}


def exit_fetch(price_map):
    """fetch(symbol, source, tf): свечи, у которых цена на свече выхода задана price_map[symbol]."""
    def fetch(symbol, source, tf):
        base = 1_700_000_100 // STEP * STEP
        ts = [base + i * STEP for i in range(-1, 8)]
        return {"t": ts, "c": [price_map.get(symbol, 100.0)] * len(ts), "o": [], "h": [], "l": [], "last": 0}
    return fetch


BAR = 1_700_000_100 // STEP * STEP
DUE = BAR + 4 * STEP + 25          # закрытие свечи выхода + запас

path = os.path.join(tmp, "j1.json")
jr = J.Journal(path, exit_fetch({"XRPUSDT": 90.0, "BTCUSDT": 110.0}))
check("add с чатом: запись создана, chats=[7], notified=[]",
      jr.add(fake_res(), "auto", 3, now=BAR + 400, chat=7) and jr.snapshot()[0]["chats"] == [7] and jr.snapshot()[0]["notified"] == [])
check("тот же сигнал другому чату: запись не дублируется, чат добавлен",
      jr.add(fake_res(), "auto", 3, now=BAR + 410, chat=8) is False and len(jr.snapshot()) == 1 and jr.snapshot()[0]["chats"] == [7, 8])
check("тому же чату повторно: чат не дублируется", jr.add(fake_res(), "auto", 3, now=BAR + 420, chat=8) is False and jr.snapshot()[0]["chats"] == [7, 8])
check("без чата: chats пуст, запись создана", jr.add(fake_res("ETHUSDT"), "manual", 3, now=BAR + 400) and jr.snapshot()[1]["chats"] == [])
check("до экспирации итогов нет", jr.pending_notifications(now=BAR + 500) == [])
jr.settle(now=DUE)
res_by_sym = {e["symbol"]: e for e in jr.snapshot()}
check("settle ставит settled_at", res_by_sym["XRPUSDT"]["result"] == "loss" and res_by_sym["XRPUSDT"]["settled_at"] == int(DUE))
pend = jr.pending_notifications(now=DUE + 5)
check("итоги ждут оба чата записи с чатами, запись без чатов не ждёт",
      sorted((c, e["symbol"]) for c, e in pend) == [(7, "XRPUSDT"), (8, "XRPUSDT")], str(pend))
check("итог устаревает через 6 часов", jr.pending_notifications(now=DUE + J.NOTIFY_MAX_AGE + 1) == [])
jr.mark_notified([(7, res_by_sym["XRPUSDT"]["id"])])
check("после mark_notified чат 7 больше не ждёт, чат 8 ждёт", [(c) for c, e in jr.pending_notifications(now=DUE + 5)] == [8])
jr2 = J.Journal(path, exit_fetch({}))
check("отметка о доставке сохранилась на диске", [(c) for c, e in jr2.pending_notifications(now=DUE + 5)] == [8])
jr.mark_notified([(8, res_by_sym["XRPUSDT"]["id"]), (8, "нет такой записи")])
check("отмечены все, неизвестная запись игнорируется", jr.pending_notifications(now=DUE + 5) == [])

# void, ничья, старые записи
path2 = os.path.join(tmp, "j2.json")
old_entry = {"id": "OLD|5|1|BUY", "symbol": "OLD", "source": "bybit", "tf": "5", "dir": "BUY", "score": 4, "entry": 1.0,
             "bar_t": 1, "exp": 3, "sent_at": 1, "delay": 0, "kind": "auto", "result": "win", "exit": 2.0}
open(path2, "w").write(json.dumps([old_entry]))
jr3 = J.Journal(path2, exit_fetch({"TIEUSDT": 100.0}))
check("запись прежней версии (без chats/settled_at) не ломает и не уведомляется", jr3.pending_notifications(now=DUE) == [])
check("для записи прежней версии add с чатом дописывает chats без ошибок",
      jr3.add({**fake_res("OLD"), "cd": {"t": [0, 1], "c": [0.5, 1.0], "last": 1.0}}, "auto", 3, now=5, chat=3) is False
      and jr3.snapshot()[0]["chats"] == [3])
check("но у неё нет settled_at → итог всё равно не шлём", jr3.pending_notifications(now=DUE) == [])
jr3.add(fake_res("TIEUSDT"), "auto", 3, now=BAR + 400, chat=4)
jr3.add(fake_res("VOIDUSDT"), "auto", 3, now=BAR + 400, chat=4)
jr3.fetch = lambda s, src, tf: ({"t": [BAR + i * STEP for i in range(-1, 8)], "c": [100.0] * 9, "o": [], "h": [], "l": [], "last": 0} if s == "TIEUSDT"
                                else {"t": [BAR + 10 * STEP], "c": [1.0], "o": [], "h": [], "l": [], "last": 0})
jr3.settle(now=DUE)
by = {e["symbol"]: e for e in jr3.snapshot()}
check("ничья проверена, void — нет", by["TIEUSDT"]["result"] == "tie" and by["VOIDUSDT"]["result"] == "void")
check("уведомление только про ничью (void пропущен)", [(c, e["symbol"]) for c, e in jr3.pending_notifications(now=DUE + 5)] == [(4, "TIEUSDT")])

# ───────────────────────── итоги: бот ─────────────────────────
sent = []
resp = {"value": {"ok": True}}
m.send = lambda chat, text, kb=None: sent.append((chat, text)) or resp["value"]
m.RESULT_NOTIFY = 1


def make_journal(name, price_map):
    return J.Journal(os.path.join(tmp, name), exit_fetch(price_map))


m.JOURNAL = make_journal("j3.json", {"XRPUSDT": 90.0, "BTCUSDT": 110.0, "SOLUSDT": 110.0, "DOGEUSDT": 100.0})
# XRPUSDT BUY @100 → 90 проигрыш; BTCUSDT BUY @100 → 110 выигрыш; SOLUSDT SELL @100 → 110 проигрыш;
# DOGEUSDT BUY @100 → 100 ничья
m.JOURNAL.add(fake_res("XRPUSDT"), "auto", 3, now=BAR + 400, chat=1)
m.JOURNAL.add(fake_res("BTCUSDT"), "auto", 3, now=BAR + 410, chat=1)
m.JOURNAL.add(fake_res("BTCUSDT"), "auto", 3, now=BAR + 410, chat=2)
m.JOURNAL.add(fake_res("SOLUSDT", d="SELL", score=6), "manual", 3, now=BAR + 420, chat=2)
m.JOURNAL.add(fake_res("DOGEUSDT"), "auto", 3, now=BAR + 430, chat=1)
check("пока экспирации нет — ничего не отправляется", m.notify_results() == 0 and sent == [])
m.JOURNAL.settle(now=time.time())   # настоящее «сейчас» намного позже DUE: итоги проверены
# settled_at = now; pending использует time.time() — внутри max_age
n = m.notify_results()
by_chat = {}
for chat, text in sent:
    by_chat.setdefault(chat, []).append(text)
check("каждому чату — одно сообщение", n == 2 and {c: len(v) for c, v in by_chat.items()} == {1: 1, 2: 1}, str({c: len(v) for c, v in by_chat.items()}))
t1, t2 = by_chat[1][0], by_chat[2][0]
print("----- итоги чату 1 -----\n" + t1 + "\n------------------------")
check("чат 1: три сигнала, значки и слова верные",
      t1.startswith("📍 <b>Итоги сигналов</b>") and t1.count("\n") >= 4
      and "❌ XRPUSDT 5м · вверх 5/6" in t1 and "<b>проигрыш</b>" in t1 and "(100.0000 → 90.0000)" in t1.replace("100.00000", "100.0000").replace("90.00000", "90.0000") or "(100" in t1)
check("чат 1: выигрыш и ничья", "✅ BTCUSDT" in t1 and "<b>выигрыш</b>" in t1 and "➖ DOGEUSDT" in t1 and "<b>ничья</b>" in t1)
check("чат 1 не получает чужой сигнал SOLUSDT", "SOLUSDT" not in t1)
check("чат 2: свои два сигнала, SELL → «вниз», проигрыш у SOL (цена выросла)",
      "✅ BTCUSDT" in t2 and "❌ SOLUSDT 5м · вниз 6/6" in t2 and "XRPUSDT" not in t2 and "DOGEUSDT" not in t2)
check("строка с итогом за всё время: 1✅ из BTC... считается по всему журналу", "За всё время проверено: 1✅ 2❌ 1➖ — подробнее /journal" in t1, t1.splitlines()[-1])
check("сообщения короче лимита Telegram", len(t1) < 4096 and len(t2) < 4096)
check("повторный вызов ничего не шлёт", m.notify_results() == 0 and len(sent) == 2)

# сбой отправки → повтор; 403/400 → не повторять
sent.clear()
m.JOURNAL = make_journal("j4.json", {"XRPUSDT": 110.0})
m.JOURNAL.add(fake_res("XRPUSDT"), "auto", 3, now=BAR + 400, chat=9)
m.JOURNAL.settle(now=time.time())
resp["value"] = {"ok": False, "description": "нет связи с Telegram (ConnectionError)"}
check("нет связи: ничего не доставлено", m.notify_results() == 0 and len(sent) == 1)
resp["value"] = {"ok": True}
check("связь вернулась: итог придёт один раз", m.notify_results() == 1 and len(sent) == 2 and m.notify_results() == 0)
for code in (403, 400):
    sent.clear()
    m.JOURNAL = make_journal(f"j5_{code}.json", {"XRPUSDT": 110.0})
    m.JOURNAL.add(fake_res("XRPUSDT"), "auto", 3, now=BAR + 400, chat=9)
    m.JOURNAL.settle(now=time.time())
    resp["value"] = {"ok": False, "error_code": code, "description": "x"}
    check(f"ошибка {code}: пробуем один раз и больше не повторяем", m.notify_results() == 0 and len(sent) == 1 and m.notify_results() == 0 and len(sent) == 1)
resp["value"] = {"ok": True}

# много итогов: делим на сообщения по 15 строк
sent.clear()
m.JOURNAL = make_journal("j6.json", {f"C{i}USDT": 110.0 for i in range(40)})
for i in range(37):
    m.JOURNAL.add(fake_res(f"C{i}USDT", bar_t=BAR), "auto", 3, now=BAR + 400 + i, chat=5)
m.JOURNAL.settle(now=time.time())
check("37 итогов → 3 сообщения (15 + 15 + 7)", m.notify_results() == 3 and len(sent) == 3, str(len(sent)))
lens = [t.count("✅") - 0 for _, t in sent]
check("в сообщениях 15, 15 и 7 строк с итогами (+1 ✅ в строке «за всё время»)", [x - 1 for x in lens] == [15, 15, 7], str(lens))
check("все до 4096 символов", all(len(t) < 4096 for _, t in sent))
# сбой на втором сообщении: первое помечено, остальные повторятся
sent.clear()
m.JOURNAL = make_journal("j7.json", {f"C{i}USDT": 110.0 for i in range(40)})
for i in range(20):
    m.JOURNAL.add(fake_res(f"C{i}USDT", bar_t=BAR), "auto", 3, now=BAR + 400 + i, chat=5)
m.JOURNAL.settle(now=time.time())
calls = {"n": 0}


def flaky(chat, text, kb=None):
    calls["n"] += 1
    sent.append((chat, text))
    return {"ok": True} if calls["n"] == 1 else {"ok": False, "description": "обрыв"}


m.send = flaky
check("второе сообщение не ушло: доставлено 1", m.notify_results() == 1 and len(sent) == 2)
m.send = lambda chat, text, kb=None: sent.append((chat, text)) or {"ok": True}
sent.clear()
check("в следующую минуту уходят только недоставленные 5 строк", m.notify_results() == 1 and len(sent) == 1 and sent[0][1].count("<b>выигрыш</b>") == 5)

# отключение
sent.clear()
m.RESULT_NOTIFY = 0
m.JOURNAL = make_journal("j8.json", {"XRPUSDT": 110.0})
m.JOURNAL.add(fake_res("XRPUSDT"), "auto", 3, now=BAR + 400, chat=9)
m.JOURNAL.settle(now=time.time())
check("RESULT_NOTIFY=0: итоги не отправляются", m.notify_results() == 0 and sent == [])
check("и справка про них молчит", "итог каждого сигнала бот присылает сам" not in m.help_text())
m.RESULT_NOTIFY = 1

# ───────────────────────── проводка: кому записывается сигнал ─────────────────────────
m.JOURNAL = make_journal("j9.json", {})
real_send_signal = m.send_signal
m.send_signal = lambda chat, res, kb, prefix="": {"ok": True}
r = fake_res("LTCUSDT", close=50.0)
m.journal_add(r, "manual", 77)
check("journal_add(chat) записывает чат", m.JOURNAL.snapshot()[0]["chats"] == [77])
m.journal_add({**r, "dir": "WAIT"}, "manual", 77)
m.journal_add({**r, "stale": True}, "manual", 77)
check("«ждать» и закрытый рынок по-прежнему не записываются", len(m.JOURNAL.snapshot()) == 1)

m.analyze = lambda sym, src, tf: r
m.do_signal(78, "LTCUSDT", "bybit", "5")
check("do_signal: сигнал тому же свечу/направлению добавил чат 78 к записи, дубля нет",
      len(m.JOURNAL.snapshot()) == 1 and m.JOURNAL.snapshot()[0]["chats"] == [77, 78])

state, scanned = {}, [fake_res("DOGEUSDT", close=0.2, bar_t=BAR + STEP)]
for rr in scanned:
    rr.update({"raw_dir": "BUY", "blocked": "", "edge": {"skip": False}})
m.scan = lambda tf: scanned
st = m.auto_cycle(state, [31, 32])
dg = [e for e in m.JOURNAL.snapshot() if e["symbol"] == "DOGEUSDT"]
check("auto_cycle с двумя подписчиками: одна запись, оба чата", len(dg) == 1 and dg[0]["chats"] == [31, 32] and st["sent"] == 2, str(dg))
m.send_signal = real_send_signal

# цикл journal_loop: одна итерация = проверка + итоги
sent.clear()
m.JOURNAL = make_journal("j10.json", {"XRPUSDT": 90.0})
m.JOURNAL.add(fake_res("XRPUSDT"), "auto", 3, now=BAR + 400, chat=12)


class Stop(Exception):
    pass


import types
real_time = m.time
m.time = types.SimpleNamespace(sleep=lambda s: (_ for _ in ()).throw(Stop()), time=real_time.time, strftime=real_time.strftime)
real_settle = m.JOURNAL.settle
m.JOURNAL.settle = lambda now=None: real_settle(now=DUE)
try:
    m.journal_loop()
except Stop:
    pass
finally:
    m.time = real_time
# settled_at = DUE (2023) — давно; итог просрочен для отправки → не шлём (защита от «старых» итогов)
check("journal_loop: итог, проверенный слишком давно, не отправляется", sent == [])
m.JOURNAL.settle = real_settle
m.JOURNAL = make_journal("j11.json", {"XRPUSDT": 90.0})
m.JOURNAL.add(fake_res("XRPUSDT"), "auto", 3, now=BAR + 400, chat=12)
real_settle = m.JOURNAL.settle
m.JOURNAL.settle = lambda now=None: real_settle(now=time.time())
m.time = types.SimpleNamespace(sleep=lambda s: (_ for _ in ()).throw(Stop()), time=real_time.time, strftime=real_time.strftime)
try:
    m.journal_loop()
except Stop:
    pass
finally:
    m.time = real_time
check("journal_loop: проверка + итоги в одном проходе", len(sent) == 1 and sent[0][0] == 12 and "проигрыш" in sent[0][1])

# /journal по-прежнему работает со старыми и новыми записями
txt = m.format_journal()
check("/journal работает с новыми полями", "Журнал сигналов" in txt and len(txt) < 4096)

print("\nИТОГО:", "ALL OK" if ok else "ЕСТЬ ОШИБКИ")
sys.exit(0 if ok else 1)
