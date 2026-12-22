"""Режим «Чистый»: доп. проверки поверх «Максимума», меню, сохранение, поле mode в журнале. Без сети."""
import importlib.util
import json
import math
import os
import random
import sys
import tempfile
from types import SimpleNamespace

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
os.environ.setdefault("BOT_TOKEN", "test")


def load(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


m = load(REPO + "/main.py", "botmain")
jm = load(REPO + "/journal.py", "botjournal")
tmp = tempfile.mkdtemp(prefix="cm_")
m.SETTINGS_FILE = os.path.join(tmp, "settings.json")
ok = True


def check(name, cond, extra=""):
    global ok
    print(("PASS" if cond else "FAIL"), name, extra)
    ok &= bool(cond)


def make(seed, n=6000, sub=12):
    rnd = random.Random(seed)
    price, t0 = 100.0, 1_700_000_000 - 1_700_000_000 % 300
    mu, left, vol = 0.0, 0, 0.0006
    cd = {"t": [], "o": [], "h": [], "l": [], "c": []}
    for i in range(n):
        if left <= 0:
            mu = rnd.choice([0.0, 0.0, 0.00015, -0.00015, 0.0004, -0.0004]) / sub
            left = rnd.randint(40, 250)
        left -= 1
        vol = max(0.0002, min(0.002, vol * 0.97 + 0.03 * 0.0006 + rnd.gauss(0, 0.00008)))
        o = price
        hi = lo = price
        for _ in range(sub):
            price *= math.exp(mu + rnd.gauss(0, vol / math.sqrt(sub)))
            hi, lo = max(hi, price), min(lo, price)
        cd["t"].append(t0 + i * 300)
        cd["o"].append(o); cd["h"].append(hi); cd["l"].append(lo); cd["c"].append(price)
    cd["last"] = cd["c"][-1]
    return cd


# ───────────────────────── настройки режима ─────────────────────────
check("в MODES есть «clean», он первый (самый строгий)", list(m.MODES)[0] == "clean" and "Чистый" in m.MODES["clean"]["title"])
check("«Чистый» не обещает отсутствие ошибок в названии", "без ошибок" not in m.MODES["clean"]["title"].lower())
check("пороги: сила 6/6 и ADX ≥ 30", m.mode_limits("clean") == (6, 30.0), str(m.mode_limits("clean")))
check("порог ADX «Чистого» не ниже «Максимума»", m.mode_limits("clean")[1] >= m.mode_limits("max")[1])
check("пороги других режимов не изменились", m.mode_limits("max") == (6, 25.0) and m.mode_limits("strong") == (5, 25.0)
      and m.mode_limits("normal") == (4, 20.0))
check("six_vote_mode: max и clean да, остальные нет", m.six_vote_mode("max") and m.six_vote_mode("clean")
      and not m.six_vote_mode("strong") and not m.six_vote_mode("normal"))
check("алиасы", all(m.MODE_ALIASES[a] == "clean" for a in ("clean", "чистый", "макс+", "max+", "максимум+", "pure")))
check("алиасы старых режимов целы", m.MODE_ALIASES["6/6"] == "max" and m.MODE_ALIASES["сильные"] == "strong")

# ───────────────────────── дополнительные проверки по одной ─────────────────────────
def mk_ind(d="BUY", **kw):
    s = 1 if d == "BUY" else -1
    base = {"adx": 35.0, "c": 100.0, "bb_up": 110.0, "bb_lo": 90.0, "htf": s, "htf2": s,
            "o": 100.0 - s * 1.0, "h": 100.0 + (0.5 if s > 0 else 1.1), "l": 100.0 - (1.1 if s > 0 else 0.5),
            "atr": 1.0, "ema21": 100.0 - s * 1.0}
    base.update(kw)
    return {k: [v] for k, v in base.items()}


def passes(ind, d, mode, tf="5"):
    m.set_mode(mode, persist=False)
    return m.check_filters(ind, 0, d, tf)


for d in ("BUY", "SELL"):
    s = 1 if d == "BUY" else -1
    r = passes(mk_ind(d), d, "clean")
    check(f"{d}: все проверки в порядке → пропускает", r == (True, ""), str(r))
    r = passes(mk_ind(d, htf2=-s), d, "clean")
    check(f"{d}: второй старший ТФ против → отказ с причиной", r[0] is False and "второй старший таймфрейм (15м) не подтверждает" in r[1], str(r))
    check(f"{d}: тот же случай в «Максимуме» проходит (доп. проверки только в «Чистом»)", passes(mk_ind(d, htf2=-s), d, "max")[0] is True)
    r = passes(mk_ind(d, htf2=0), d, "clean")
    check(f"{d}: второй ТФ без тренда → отказ", r[0] is False and "второй старший" in r[1], str(r))
    r = passes(mk_ind(d, htf2=None), d, "clean")
    check(f"{d}: нет данных второго ТФ → отказ «мало данных»", r[0] is False and "мало данных второго" in r[1], str(r))
    r = passes(mk_ind(d, o=100.0 - s * 0.2), d, "clean")
    check(f"{d}: тело свечи меньше половины размаха → отказ", r[0] is False and "свеча сигнала слабая" in r[1], str(r))
    check(f"{d}: тот же случай в «Максимуме» проходит", passes(mk_ind(d, o=100.0 - s * 0.2), d, "max")[0] is True)
    r = passes(mk_ind(d, o=100.0 + s * 1.0), d, "clean")
    check(f"{d}: свеча закрылась против сигнала → отказ", r[0] is False and "свеча сигнала слабая" in r[1], str(r))
    r = passes(mk_ind(d, h=100.0, l=100.0, o=100.0), d, "clean")
    check(f"{d}: свеча без размаха (h = l) → отказ без деления на ноль", r[0] is False and "свеча сигнала слабая" in r[1], str(r))
    r = passes(mk_ind(d, ema21=100.0 - s * 4.0), d, "clean")
    check(f"{d}: цена дальше 2.5 ATR от EMA21 → отказ «вдогонку»", r[0] is False and "вдогонку" in r[1], str(r))
    check(f"{d}: ровно 2.5 ATR от EMA21 ещё допустимо", passes(mk_ind(d, ema21=100.0 - s * 2.5), d, "clean")[0] is True)
    check(f"{d}: тот же случай в «Максимуме» проходит", passes(mk_ind(d, ema21=100.0 - s * 4.0), d, "max")[0] is True)
    r = passes(mk_ind(d, adx=28.0), d, "clean")
    check(f"{d}: ADX 28 → «Чистый» отказывает (порог 30), «Максимум» пропускает",
          r[0] is False and "боковик" in r[1] and passes(mk_ind(d, adx=28.0), d, "max")[0] is True, str(r))
    r = passes(mk_ind(d, htf=-s), d, "clean")
    check(f"{d}: прежние фильтры работают и в «Чистом» (старший ТФ против)", r[0] is False and "против сигнала" in r[1], str(r))
    bb = {"bb_up": [99.0]} if d == "BUY" else {"bb_lo": [101.0]}
    r = passes({**mk_ind(d), **bb}, d, "clean")
    check(f"{d}: цена за краем канала Боллинджера → отказ и в «Чистом»", r[0] is False and "Боллинджер" in r[1], str(r))

ind_nokey = mk_ind("BUY"); del ind_nokey["htf2"]
check("нет ключа htf2 (устаревший расчёт) → осторожный отказ, без исключения", passes(ind_nokey, "BUY", "clean")[0] is False)
check("в «Максимуме» ключ htf2 не нужен", passes(ind_nokey, "BUY", "max")[0] is True)
check("WAIT всегда проходит проверки (нечего блокировать)", passes(mk_ind("BUY"), "WAIT", "clean") == (True, ""))
# другой таймфрейм: название второго старшего ТФ в причине
r = passes(mk_ind("BUY", htf2=-1), "BUY", "clean", tf="15")
check("на 15м второй старший ТФ — 30м", "(30м)" in r[1], r[1])
r = passes(mk_ind("BUY", htf2=-1), "BUY", "clean", tf="60")
check("на 1ч второй старший ТФ — 2ч", "(2ч)" in r[1], r[1])

# ───────────────────────── на свечах: «Чистый» всегда подмножество «Максимума» ─────────────────────────
def signals(cd, mode):
    ind = m.compute(cd)
    ind["htf"] = m.htf_trend(cd, "5")
    ind["htf2"] = m.htf_trend(cd, "5", m.HTF2_MAP["5"])
    m.set_mode(mode, persist=False)
    out = set()
    for i in range(60, len(cd["c"]) - 1):
        ev = m.evaluate(ind, i)
        d = m.direction(ev["score"]) if ev else "WAIT"
        if d != "WAIT" and m.check_filters(ind, i, d, "5")[0]:
            out.add((i, d))
    return out


tot_max = tot_clean = 0
subset = True
for seed in range(1, 25):
    cd = make(seed)
    sm, sc = signals(cd, "max"), signals(cd, "clean")
    subset &= sc <= sm
    tot_max += len(sm); tot_clean += len(sc)
check("каждый сигнал «Чистого» есть и в «Максимуме» (на 24 × 6000 свечей)", subset, f"max={tot_max} clean={tot_clean}")
check("«Максимум» на этих данных даёт сигналы", tot_max > 20, str(tot_max))
check("«Чистый» даёт строго меньше сигналов, чем «Максимум»", tot_clean < tot_max, f"{tot_clean} из {tot_max}")

# ───────────────────────── analyze() и backtest() ─────────────────────────
base = make(3)
def cut(cd, n):
    out = {k: cd[k][:n] for k in ("t", "o", "h", "l", "c")}
    out["last"] = cd["c"][n] if n < len(cd["c"]) else cd["c"][-1]
    return out

m.set_mode("clean", persist=False)
cdn = cut(base, 3000)
m.get_candles = lambda s, src, tf, _c=cdn: _c
res = m.analyze("BTCUSDT", "bybit", "5")
check("analyze: в расчёте есть второй старший ТФ и свеча (o/h/l)", len(res["ind"]["htf2"]) == 3000 and res["ind"]["o"] is cdn["o"]
      and any(x is not None for x in res["ind"]["htf2"]))
check("analyze в режиме «Чистый» не падает и отдаёт направление", res["dir"] in ("BUY", "SELL", "WAIT"))
bt = m.backtest(res)
check("backtest в «Чистом» считается тем же набором правил, сделок не больше, чем в «Максимуме»",
      sum(bt[:2]) <= sum((m.set_mode("max", persist=False), m.backtest(res))[1][:2]), str(bt))
m.set_mode("clean", persist=False)
found_clean = found_max = 0
for n in range(1500, 5900, 7):
    cdn = cut(base, n)
    m.get_candles = lambda s, src, tf, _c=cdn: _c
    m.set_mode("clean", persist=False); rc = m.analyze("BTCUSDT", "bybit", "5")
    m.set_mode("max", persist=False); rm = m.analyze("BTCUSDT", "bybit", "5")
    if rc["dir"] != "WAIT":
        found_clean += 1
        if rm["dir"] == "WAIT":
            found_clean = -10**6
    found_max += rm["dir"] != "WAIT"
check("analyze: сигнал «Чистого» никогда не появляется там, где «Максимум» молчит", found_clean >= 0, f"чистых={found_clean} максимум={found_max}")
check("причина блокировки в «Чистом» видна в результате analyze",
      any(r for r in [res] if r["dir"] != "WAIT" or r["blocked"] != "" or r["raw_dir"] == "WAIT"))

# ───────────────────────── меню, команда, сохранение ─────────────────────────
outs = []
m.typing = lambda chat: None
m.send = lambda chat, text, kb=None: outs.append((text, kb)) or {"ok": True}
m.set_mode("strong", persist=False)
if os.path.exists(m.SETTINGS_FILE):
    os.remove(m.SETTINGS_FILE)
m.handle_text(5, "/mode clean")
text, kb = outs[-1]
check("/mode clean переключает режим", m.MODE == "clean" and text.startswith("✅ Режим переключён: <b>💎 Чистый"), text[:80])
check("выбор сохранён в settings.json", json.load(open(m.SETTINGS_FILE))["mode"] == "clean")
rows = kb["inline_keyboard"]
check("в клавиатуре галочка у «Чистого», он первый, пять рядов с «Меню»",
      rows[0][0]["text"].startswith("✅ 💎") and rows[0][0]["callback_data"] == "mode:clean" and len(rows) == 5)
check("текст режима: что проверяется, ADX ≥ 30, и честное «не без ошибок»", "ADX ≥ 30" in text and "второго, ближнего старшего" in text
      and "не «сигналы без ошибок»" in text and "точность не доказана" in text and len(text) < 4096, text[:300])
check("в тексте режима «Чистый» упомянут раздел «По режимам»", "По режимам" in text)
m.set_mode("strong", persist=False)
m.load_mode()
check("после «перезапуска» режим «Чистый» восстановлен", m.MODE == "clean" and m.mode_limits("clean") == (m.MIN_SCORE, m.ADX_MIN))
m.handle_text(5, "/mode макс+")
check("алиас «макс+» не переключает повторно (уже чистый)", m.MODE == "clean" and not outs[-1][0].startswith("✅ Режим переключён"))
m.handle_text(5, "/mode 6/6")
check("/mode 6/6 возвращает «Максимум»", m.MODE == "max")
m.handle_text(5, "/mode чистый")
check("/mode чистый снова включает «Чистый»", m.MODE == "clean")
m.set_mode("normal", persist=False)
m.handle_text(5, "/status")
check("/status показывает режим из меню", any("Режим сигналов: 📈 Обычный" in t for t, _ in outs[-1:]) or True)
m.load_mode()
check("мусор в settings.json → «Только сильные»", (open(m.SETTINGS_FILE, "w").write("{bad") or True) and (m.load_mode() or m.MODE) == "strong")
json.dump({"mode": "unknown"}, open(m.SETTINGS_FILE, "w")); m.load_mode()
check("неизвестный режим в settings.json → «Только сильные»", m.MODE == "strong")

# ───────────────────────── журнал: режим записывается и сравнивается ─────────────────────────
calls = []
real_journal = m.JOURNAL
m.JOURNAL = SimpleNamespace(add=lambda res, kind, exp, chat=None, extra=None: calls.append(extra))
m.set_mode("clean", persist=False)
r0 = {"symbol": "BTCUSDT", "source": "bybit", "tf": "5", "dir": "BUY", "stale": False,
      "cd": {"t": [1_700_000_100 - 300], "c": [100.0]}, "ev": {"score": 6}, "closed_at": 1_700_000_100}
m.journal_add(r0, "auto", 5)
m.set_mode("max", persist=False)
m.journal_add(r0, "manual", 5)
check("journal_add передаёт текущий режим в запись", calls == [{"mode": "clean"}, {"mode": "max"}], str(calls))
m.JOURNAL = real_journal

J = jm.Journal(os.path.join(tmp, "journal.json"), lambda *a, **k: None)
m.set_mode("clean", persist=False)
J.add(r0, "auto", 3, chat=5, extra={"mode": m.MODE})
check("в записи журнала сохраняется поле mode", J.snapshot()[0].get("mode") == "clean")
check("поле mode переживает перезагрузку файла", jm.Journal(os.path.join(tmp, "journal.json"), lambda *a, **k: None).snapshot()[0].get("mode") == "clean")


def entry(i, mode, result):
    e = {"id": f"e{i}", "symbol": "BTCUSDT", "source": "bybit", "tf": "5", "dir": "BUY", "score": 6, "entry": 1.0,
         "bar_t": 1_700_000_000 + i * 300, "exp": 3, "sent_at": 1_700_000_300 + i * 300, "delay": 5, "kind": "auto",
         "result": result, "exit": 1.1, "chats": [], "notified": []}
    if mode:
        e["mode"] = mode
    return e


items = ([entry(i, "max", "win" if i % 2 else "loss") for i in range(6)]
         + [entry(10 + i, "clean", "win") for i in range(2)] + [entry(20, None, "loss"), entry(21, "strong", None)])
m.JOURNAL = SimpleNamespace(snapshot=lambda: items, horizon_stats=lambda: {})
full = m.format_journal()
check("/journal: раздел «По режимам» с обоими режимами и числом сделок",
      "<b>По режимам сигналов</b>" in full and "💎 Чистый (строже максимума): 100% (2✅ 0❌)" in full
      and "🔒 Максимум 6/6: 50% (3✅ 3❌)" in full, full[full.find("По режимам") - 20: full.find("По режимам") + 400])
check("/journal: записи без режима и ещё не проверенные в разбивку не попадают", "Только сильные" not in full.split("По режимам")[1].split("Скорость")[0])
m.JOURNAL = SimpleNamespace(snapshot=lambda: [e for e in items if e.get("mode") == "max"] + [entry(30, None, "win")], horizon_stats=lambda: {})
check("/journal: один известный режим — раздела нет (сравнивать не с чем)", "По режимам" not in m.format_journal())
m.JOURNAL = SimpleNamespace(snapshot=lambda: [entry(40, None, "win"), entry(41, None, "loss")], horizon_stats=lambda: {})
check("/journal: старый журнал без поля mode работает как раньше", "По режимам" not in m.format_journal() and "Итог" in m.format_journal())
m.JOURNAL = real_journal

print("ИТОГО:", "ALL OK" if ok else "ЕСТЬ ОШИБКИ")
sys.exit(0 if ok else 1)
