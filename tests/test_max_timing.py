"""Режим «Максимум 6/6» и точное время сигналов: проверки без сети, на синтетических свечах и подменах."""
import importlib.util
import json
import math
import os
import random
import subprocess
import sys
import tempfile
import time as real_time
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
os.environ.setdefault("BOT_TOKEN", "test")


def load(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


m = load(REPO + "/main.py", "botmain")
tmp = tempfile.mkdtemp(prefix="mt_")
m.SETTINGS_FILE = os.path.join(tmp, "settings.json")
m.SUBSCRIBERS_FILE = os.path.join(tmp, "subscribers.json")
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


def cut(cd, n):
    """Первые n свечей как «закрытые»; last — цена закрытия следующей."""
    out = {k: cd[k][:n] for k in ("t", "o", "h", "l", "c")}
    out["last"] = cd["c"][n] if n < len(cd["c"]) else cd["c"][-1]
    return out


def local(ts):
    return datetime.fromtimestamp(ts, timezone(timedelta(hours=m.TZ_OFFSET))).strftime("%H:%M:%S")


# ───────────────────────── dmi ─────────────────────────
cd = make(1)
ind = m.compute(cd)
pdi, mdi = ind["pdi"], ind["mdi"]
check("dmi: длина как у свечей, до n=14 — None", len(pdi) == len(cd["c"]) and pdi[13] is None and pdi[14] is not None)
vals = [x for x in pdi[14:] + mdi[14:]]
check("dmi: значения в пределах 0..100", all(0 <= x <= 100 for x in vals))
up = {"h": [100 + i for i in range(60)], "l": [99 + i for i in range(60)], "c": [99.5 + i for i in range(60)]}
p_, q_ = m.dmi(up["h"], up["l"], up["c"])
check("dmi: в чистом росте +DI > −DI, −DI = 0", p_[-1] > 50 and q_[-1] == 0, f"{p_[-1]:.1f}/{q_[-1]:.1f}")
dn = {"h": [200 - i for i in range(60)], "l": [199 - i for i in range(60)], "c": [199.5 - i for i in range(60)]}
p_, q_ = m.dmi(dn["h"], dn["l"], dn["c"])
check("dmi: в чистом падении −DI > +DI", q_[-1] > 50 and p_[-1] == 0)
check("dmi: коротким рядом не падает", m.dmi([1, 2], [1, 2], [1, 2]) == ([None, None], [None, None]))

# ───────────────────────── evaluate: 6/6 ─────────────────────────
n_max6 = n_strong6 = n_max_first = 0
example = None
for seed in range(1, 9):
    cd = make(seed)
    ind = m.compute(cd)
    ind["htf"] = m.htf_trend(cd, "5")
    for i in range(120, len(cd["c"]) - 1):
        ev_s = m.evaluate(ind, i, "strong")
        ev_m = m.evaluate(ind, i, "max")
        if ev_s is None or ev_m is None:
            continue
        n_strong6 += abs(ev_s["score"]) == 6
        if abs(ev_m["score"]) == 6:
            n_max6 += 1
            if example is None:
                example = (cd, ind, i, ev_m, ev_s)
check("в режимах strong/normal 6/6 не бывает (Боллинджер против тренда)", n_strong6 == 0, f"{n_strong6}")
check("в режиме max 6/6 бывает", n_max6 > 0, f"{n_max6} свечей на 8 рядах")
cd, ind, i, ev_m, ev_s = example
names = [v[0] for v in ev_m["votes"]]
check("max: шесть голосов, шестой — ADX/DI, Боллинджера нет", len(names) == 6 and names[5] == "ADX/DI" and "Боллинджер" not in names, str(names))
check("max: все шесть голосов одного знака", len({v[1] for v in ev_m["votes"]}) == 1 and ev_m["votes"][0][1] != 0)
check("strong на той же свече: шестой голос — Боллинджер", [v[0] for v in ev_s["votes"]][5] == "Боллинджер")
check("evaluate без mode берёт глобальный режим",
      (m.set_mode("max", persist=False), m.evaluate(ind, i)["votes"][5][0])[1] == "ADX/DI"
      and (m.set_mode("strong", persist=False), m.evaluate(ind, i)["votes"][5][0])[1] == "Боллинджер")

# направление и пороги режима
check("mode_limits(max) = (6, ADX 25)", m.mode_limits("max") == (6, 25.0), str(m.mode_limits("max")))
m.set_mode("max", persist=False)
check("set_mode(max): MIN_SCORE 6, ADX_MIN 25", m.MIN_SCORE == 6 and m.ADX_MIN == 25.0 and m.MODE == "max")
check("direction: 5 из 6 в режиме max — ждать, 6 — сигнал", m.direction(5) == "WAIT" and m.direction(6) == "BUY" and m.direction(-6) == "SELL")

# фильтр «не входить за краем канала» только в режиме max
ext = None
for seed in range(1, 9):
    cd = make(seed)
    ind = m.compute(cd)
    ind["htf"] = [1] * len(cd["c"])        # старший таймфрейм «за», чтобы проверять только Боллинджер
    for i in range(120, len(cd["c"]) - 1):
        a, up_, lo_ = ind["adx"][i], ind["bb_up"][i], ind["bb_lo"][i]
        if a is not None and a >= 25 and up_ is not None and ind["c"][i] > up_:
            ext = (ind, i)
            break
    if ext:
        break
check("нашлась свеча за верхней полосой при ADX ≥ 25 (для проверки фильтра)", ext is not None)
if ext:
    ind, i = ext
    m.set_mode("max", persist=False)
    okf, why = m.check_filters(ind, i, "BUY", "5")
    check("max: BUY за верхней полосой отклонён с понятной причиной", (not okf) and "Боллинджера" in why, why)
    m.set_mode("strong", persist=False)
    okf2, _ = m.check_filters(ind, i, "BUY", "5")
    check("strong: тот же BUY этим фильтром не режется", okf2)
    m.set_mode("max", persist=False)
    ind["htf"] = [-1] * len(ind["c"])      # для SELL старший таймфрейм «за», иначе его отсечёт MTF, а не Боллинджер
    okf3, why3 = m.check_filters(ind, i, "SELL", "5")
    check("max: SELL у верхней полосы этим фильтром не режется", okf3, why3)

# ───────────────────────── регрессия: strong/normal не изменились ─────────────────────────
old_dir = tempfile.mkdtemp(prefix="old_")
old_src = subprocess.run(["git", "-C", REPO, "show", "HEAD:main.py"], capture_output=True, text=True, check=True).stdout
open(os.path.join(old_dir, "main.py"), "w", encoding="utf-8").write(old_src)
old = load(os.path.join(old_dir, "main.py"), "botold")
diffs = checked = 0
for mode in ("strong", "normal"):
    m.set_mode(mode, persist=False)
    old.set_mode(mode, persist=False)
    for seed in (1, 2, 3):
        cd = make(seed, n=3000)
        a, b = m.compute(cd), old.compute(cd)
        a["htf"], b["htf"] = m.htf_trend(cd, "5"), old.htf_trend(cd, "5")
        for i in range(100, len(cd["c"]) - 1, 3):
            e1, e2 = m.evaluate(a, i), old.evaluate(b, i)
            checked += 1
            if (e1 is None) != (e2 is None) or (e1 and (e1["score"] != e2["score"] or e1["votes"] != e2["votes"])):
                diffs += 1
                continue
            if e1:
                d1, d2 = m.direction(e1["score"]), old.direction(e2["score"])
                if d1 != d2 or m.check_filters(a, i, d1, "5") != old.check_filters(b, i, d2, "5"):
                    diffs += 1
check("regress: strong/normal — голоса, направление и фильтры совпадают со старым кодом", diffs == 0 and checked > 1500, f"{checked} свечей, расхождений {diffs}")
m.set_mode("strong", persist=False)

# ───────────────────────── /mode ─────────────────────────
outs = []
m.typing = lambda chat: None
m.send = lambda chat, text, kb=None: outs.append((text, kb)) or {"ok": True}
m.handle_text(5, "/mode 6/6")
check("/mode 6/6 включает максимум", m.MODE == "max" and outs[-1][0].startswith("✅ Режим переключён: <b>🔒 Максимум 6/6</b>"))
check("выбор сохранён в файл", json.load(open(m.SETTINGS_FILE))["mode"] == "max")
text = outs[-1][0]
check("текст режима описывает ADX/DI и канал Боллинджера", "ADX/DI" in text and "Боллинджер не даёт входить" in text and len(text) < 4096)
check("клавиатура: галочка у максимума", outs[-1][1]["inline_keyboard"][1][0]["text"].startswith("✅ 🔒"))
m.handle_text(5, "/mode максимум")
check("/mode максимум — повтор ничего не переключает", not outs[-1][0].startswith("✅ Режим переключён"))
m.load_mode()
check("после перезапуска (load_mode) режим max восстанавливается", m.MODE == "max" and m.MIN_SCORE == 6)
m.set_mode("strong")

# ───────────────────────── кэш свечей: граница свечи ─────────────────────────
real = m.time


class FakeTime:
    def __init__(self, now):
        self.now, self.sleeps = now, []

    def time(self):
        return self.now

    def sleep(self, s):
        self.sleeps.append(s)

    def __getattr__(self, name):
        return getattr(real_time, name)


B = 1_700_000_100                      # граница 5-минутной свечи
calls = []
m.fetch_bybit = lambda s, tf: calls.append(s) or {"t": [0], "c": [1], "marker": len(calls)}
ft = m.time = FakeTime(B + 2)
m._cache.clear()
m._cache[("AAA", "5")] = (B - 3, {"old": True})          # снято за 3 с до закрытия свечи — не старше 20 с, но до границы
d = m.get_candles("AAA", "bybit", "5")
check("кэш до границы свечи после неё не отдаётся", calls == ["AAA"] and "old" not in d)
m._cache[("BBB", "5")] = (B + 1, {"fresh": True})        # снято уже после границы
check("кэш после границы свечи отдаётся (≤ 20 с)", m.get_candles("BBB", "bybit", "5") == {"fresh": True} and calls == ["AAA"])
m._cache[("CCC", "5")] = (B + 2 - 25, {"stale": True})
check("кэш старше 20 с не отдаётся", "stale" not in m.get_candles("CCC", "bybit", "5") and calls[-1] == "CCC")
m._cache[("DDD", "5")] = (B + 1, {"fresh": True})
m.drop_cache("DDD", "5")
check("drop_cache: следующий запрос идёт на биржу", "fresh" not in m.get_candles("DDD", "bybit", "5") and calls[-1] == "DDD")
m.time = real

# ───────────────────────── fetch_bybit: закрытость по времени сервера ─────────────────────────
import importlib
m2 = load(REPO + "/main.py", "botmain2")        # свежая копия, чтобы вернуть настоящий fetch_bybit


def kline_rows(last_open, n=120, size=300):
    """Строки Bybit: от новых к старым; [startTime ms, open, high, low, close, volume, turnover]."""
    return [[str((last_open - k * size) * 1000), "10", "11", "9", str(10 + (n - k) * 0.01), "1", "1"] for k in range(n)]


class Resp:
    def __init__(self, rows, server_ms):
        self.status_code = 200
        self._rows, self._ms = rows, server_ms

    def json(self):
        body = {"retCode": 0, "result": {"list": self._rows}}
        if self._ms is not None:
            body["time"] = self._ms
        return body


now_real = real_time.time()
B2 = int(now_real // 300) * 300
m2.requests = SimpleNamespace(get=None, RequestException=Exception)

# 1. новая свеча B2 уже печатается: последняя закрытая — B2-300
m2.requests.get = lambda *a, **k: Resp(kline_rows(B2), int((B2 + 2) * 1000))
r1 = m2.fetch_bybit("BTCUSDT", "5")
check("bybit: новая свеча идёт — последняя закрытая B-300, closed_at = B", r1["t"][-1] == B2 - 300 and r1["t"][-1] + 300 == B2, str(r1["t"][-1] - B2))
# 2. новой свечи в ответе ещё нет (не было сделок): только что закрытая всё равно берётся
m2.requests.get = lambda *a, **k: Resp(kline_rows(B2 - 300), int((B2 + 2) * 1000))
r2 = m2.fetch_bybit("BTCUSDT", "5")
check("bybit: новой свечи ещё нет — закрывшаяся B-300 не теряется (раньше отбрасывалась)", r2["t"][-1] == B2 - 300, str(r2["t"][-1] - B2))
# 3. за секунду до закрытия: свеча B-300 ещё идёт, не берём
m2.requests.get = lambda *a, **k: Resp(kline_rows(B2 - 300), int((B2 - 1) * 1000))
r3 = m2.fetch_bybit("BTCUSDT", "5")
check("bybit: за 1 с до закрытия идущая свеча в анализ не попадает", r3["t"][-1] == B2 - 600, str(r3["t"][-1] - B2))
# 4. нет поля time — старое поведение (последняя строка отбрасывается)
m2.requests.get = lambda *a, **k: Resp(kline_rows(B2), None)
r4 = m2.fetch_bybit("BTCUSDT", "5")
check("bybit: без time в ответе последняя строка отбрасывается, как раньше", r4["t"][-1] == B2 - 300)
# 5. нелепое время сервера (больше часа от часов) — тоже старое поведение
m2.requests.get = lambda *a, **k: Resp(kline_rows(B2), int((B2 - 10 * 3600) * 1000))
r5 = m2.fetch_bybit("BTCUSDT", "5")
check("bybit: странное время сервера игнорируется", r5["t"][-1] == B2 - 300)
check("bybit: last — цена последней строки (текущая)", r1["last"] == float(kline_rows(B2)[0][4]))

# ───────────────────────── время: границы и проверка ─────────────────────────
m.AUTO_TF, m.AUTO_INTERVAL_MIN, m.AUTO_DELAY_SEC = "5", 5, 3
check("candle_boundary: внутри свечи — её начало", m.candle_boundary(B + 120) == B and m.candle_boundary(B) == B and m.candle_boundary(B - 1) == B - 300)
check("next_check_time: через 3 с после ближайшего закрытия", m.next_check_time(B + 120) == B + 300 + 3 and m.next_check_time(B + 1) == B + 303)
check("next_check_time: ровно на границе — следующая, не текущая", m.next_check_time(B) == B + 303)
m.AUTO_INTERVAL_MIN = 15
check("next_check_time: интервал 15 мин — кратно свече и интервалу", m.next_check_time(B + 10) % 900 == 3 and m.next_check_time(B + 10) > B + 10)
m.AUTO_INTERVAL_MIN = 5
check("fmt_age", [m.fmt_age(x) for x in (4, 59, 60, 130, 3600, 3900)] == ["4 с", "59 с", "1 мин", "2 мин 10 с", "1 ч", "1 ч 5 мин"],
      str([m.fmt_age(x) for x in (4, 59, 60, 130, 3600, 3900)]))


# ───────────────────────── сообщение сигнала: точное время ─────────────────────────
def res_for(closed_at, d="BUY"):
    votes = [("Тренд", 1, "x")] * 5 + [("Боллинджер", 0, "y")]
    return {"symbol": "BTCUSDT", "source": "bybit", "tf": "5", "cd": {"last": 100.0, "c": [100.0]}, "stale": False,
            "ev": {"score": 5 if d == "BUY" else -5, "votes": votes, "atr": 1.0}, "dir": d, "raw_dir": d,
            "blocked": "", "closed_at": closed_at}


m.EXPIRY_CANDLES, m.SIGNAL_MAX_DELAY = 3, 90
t_fresh = m.format_signal(res_for(B), now=B + 4)
check("сигнал: «Вход: сразу» и крайний срок закрытие+90 с", "Вход: сразу" in t_fresh and f"не позже {local(B + 90)}" in t_fresh, t_fresh.split("\n")[8:11].__str__())
check("сигнал: время закрытия свечи и сколько прошло", f"свеча закрылась в {local(B)}, прошло 4 с" in t_fresh)
check("сигнал: экспирация = закрытие + 3 свечи, с секундами", f"Экспирация: {local(B + 900)}" in t_fresh and "15 мин от закрытия" in t_fresh)
check("сигнал: у активного сигнала нет дублирующей строки «Свеча закрыта»", "Свеча закрыта" not in t_fresh)
t_late = m.format_signal(res_for(B), now=B + 200)
check("сигнал старше лимита: предупреждение и экспирация по плану", "Сигналу уже 3 мин 20 с" in t_late and f"Экспирация по плану: {local(B + 900)}" in t_late and "Вход: сразу" not in t_late)
t_dead = m.format_signal(res_for(B), now=B + 1000)
check("сигнал после экспирации: «устарел», входить не нужно", "Сигнал устарел" in t_dead and "Входить по нему не нужно" in t_dead)
t_wait = m.format_signal({**res_for(B), "dir": "WAIT", "ev": {"score": 1, "votes": [("Тренд", 1, "x")], "atr": 1.0}}, now=B + 30)
check("«ждать»: строка «Свеча закрыта» осталась, с возрастом", "Свеча закрыта" in t_wait and "30 с назад" in t_wait and "Вход:" not in t_wait)
m.SIGNAL_MAX_DELAY = 30
check("лимит задержки берётся из настройки SIGNAL_MAX_DELAY", f"не позже {local(B + 30)}" in m.format_signal(res_for(B), now=B + 4))
m.SIGNAL_MAX_DELAY = 90
check("сообщение сигнала помещается в подпись картинки (≤ 1024)", len(m.re.sub(r"<[^>]*>", "", t_fresh)) <= 1024, str(len(m.re.sub(r"<[^>]*>", "", t_fresh))))

# ───────────────────────── auto_cycle с контролем времени ─────────────────────────
# реальные результаты analyze() на синтетических свечах: берём свечу, где в режиме «обычный» есть свежий сигнал
m.set_mode("normal", persist=False)
found = None
base = make(3)
for n in range(200, 4000):
    cdn = cut(base, n)
    m.get_candles = lambda s, src, tf, _c=cdn: _c
    r = m.analyze("BTCUSDT", "bybit", "5")
    if r["dir"] != "WAIT" and m.is_fresh_signal(r):
        found = n
        break
check("нашёлся свежий сигнал на синтетических свечах", found is not None, f"свеча {found}")
cdn = cut(base, found)
CL = cdn["t"][-1] + 300                                  # закрытие последней свечи
m.get_candles = lambda s, src, tf, _c=cdn: _c
mk = lambda sym: {**m.analyze("BTCUSDT", "bybit", "5"), "symbol": sym}   # та же свеча под другим именем

sent, journal_calls, paper_calls = [], [], []
m.send_signal = lambda chat, r, kb, prefix="": sent.append((chat, r["symbol"])) or {"ok": True}
m.journal_add = lambda r, kind, chat=None: journal_calls.append((r["symbol"], kind, chat))
m.PAPER = SimpleNamespace(enabled=True)
m.run_paper = lambda results: paper_calls.append([r["symbol"] for r in results])
m.TRADER = None
m.AUTO_REQUIRE_EDGE = 0


def cycle(now, scans, boundary=CL, subs=(111,), state=None):
    """scans — список ответов scan: первый на полный скан, следующие — на повторы."""
    sent.clear(); journal_calls.clear(); paper_calls.clear()
    first, it = scans[0], iter(scans[1:])
    seen = []
    crypto = [(x, "bybit") for x in m.CRYPTO_PAIRS]
    forex = [(x, "yahoo") for x in m.FOREX_PAIRS]

    def fake_scan(tf, pairs=None):
        # первый проход идёт двумя группами (крипта, форекс): отдаём из первого ответа результаты нужного источника
        # и в seen записываем один None, как раньше; повторы по отстающим парам берут следующие ответы по порядку
        if pairs == crypto:
            seen.append(None)
            return [r for r in first if r["source"] == "bybit"]
        if pairs == forex:
            return [r for r in first if r["source"] == "yahoo"]
        seen.append(pairs)
        return first if pairs is None else next(it)
    m.scan = fake_scan
    m.time = FakeTime(now)
    st = m.auto_cycle(state if state is not None else {}, list(subs), boundary)
    sl = m.time.sleeps
    m.time = real
    return st, sl, seen


a = mk("AAAUSDT")
st, sl, seen = cycle(CL + 3, [[a]])
check("вовремя (3 с после закрытия): сигнал отправлен, записан в журнал", sent == [(111, "AAAUSDT")] and journal_calls == [("AAAUSDT", "auto", 111)] and st["sent"] == 1, str(st))
check("вовремя: задержка старта в статистике ≈ 3 с, повторов нет", st["lag"] == 3 and st["retries"] == 0 and st["late"] == 0 and sl == [])
check("вовремя: демо-счёт получил этот результат", paper_calls == [["AAAUSDT"]])

st, sl, seen = cycle(CL + 120, [[mk("AAAUSDT")]])
check("запоздал на 120 с (> 90): не отправлен и не записан в журнал", sent == [] and journal_calls == [] and st["late"] == 1 and st["sent"] == 0, str(st))
check("запоздавший не уходит демо-счёту/автоторговле", paper_calls == [])
st, sl, seen = cycle(CL + 90, [[mk("AAAUSDT")]])
check("ровно 90 с после закрытия ещё можно", st["sent"] == 1)
st, sl, seen = cycle(CL + 91, [[mk("AAAUSDT")]])
check("91 с — уже поздно", st["sent"] == 0 and st["late"] == 1)

# «тянется с прошлых свечей»: ищем свечу, где сигнал держится дольше одной свечи
held = None
for n in range(found + 1, found + 60):
    cn = cut(base, n)
    m.get_candles = lambda s, src, tf, _c=cn: _c
    r = m.analyze("BTCUSDT", "bybit", "5")
    if r["dir"] != "WAIT" and not m.is_fresh_signal(r):
        held = n
        break
if held:
    cn = cut(base, held)
    m.get_candles = lambda s, src, tf, _c=cn: _c
    CL2 = cn["t"][-1] + 300
    old_signal = {**m.analyze("BTCUSDT", "bybit", "5"), "symbol": "HELDUSDT"}
    state = {}
    st, sl, seen = cycle(CL2 + 3, [[old_signal]], boundary=CL2, state=state)
    check("сигнал тянется с прошлой свечи (после перезапуска): не отправляется заново", sent == [] and st["repeat"] == 1, str(st))
    check("…и запоминается, повторов не будет", state[111]["HELDUSDT"] == old_signal["dir"])
else:
    check("нашёлся затянувшийся сигнал для проверки", False)
m.get_candles = lambda s, src, tf, _c=cdn: _c

# источник отстаёт: первая выдача — предыдущая свеча, со второго повтора — текущая
behind = mk("EURUSD")
behind["source"] = "yahoo"
behind["closed_at"] = CL - 300
dropped = []
m.drop_cache = lambda s, tf: dropped.append(s)
ready = mk("EURUSD")
ready["source"] = "yahoo"
st, sl, seen = cycle(CL + 3, [[mk("AAAUSDT"), behind], [ready]])
check("отстающая пара: сначала шлётся готовая, потом повтор только по отстающей",
      seen[0] is None and seen[1] == [("EURUSD", "yahoo")], str(seen))
check("повтор: подождали первую паузу (5 с) и сбросили кэш пары", sl == [m.RETRY_WAITS[0]] and dropped == ["EURUSD"], f"{sl} {dropped}")
check("после повтора отправлены обе (готовая — сразу)", [s for _, s in sent] == ["AAAUSDT", "EURUSD"] and st["retries"] == 1 and st["behind"] == 0, str(st))
check("в первом проходе отстающая не отправлялась (там была прошлая свеча)", paper_calls[0] == ["AAAUSDT"] and paper_calls[1] == ["EURUSD"], str(paper_calls))

# источник так и не отдал свечу
st, sl, seen = cycle(CL + 3, [[mk("AAAUSDT"), dict(behind)]] + [[dict(behind)]] * len(m.RETRY_WAITS))
check("источник не отдал свечу: повторы по расписанию и итог behind=1", sl == list(m.RETRY_WAITS) and st["retries"] == len(m.RETRY_WAITS) and st["behind"] == 1, f"{sl} {st['behind']}")
check("…отстающая пара ничего не отправила, готовая отправила", [s for _, s in sent] == ["AAAUSDT"])
check("сумма ожидания повторов не превышает лимит задержки сигнала", sum(m.RETRY_WAITS) + m.AUTO_DELAY_SEC < m.SIGNAL_MAX_DELAY, f"{sum(m.RETRY_WAITS)} с")

# 403: заблокировавший чат пропускается в повторных проходах
blocked_calls = []
m.send_signal = lambda chat, r, kb, prefix="": blocked_calls.append((chat, r["symbol"])) or ({"ok": False, "error_code": 403} if chat == 222 else {"ok": True})
m.SUBS.clear(); m.SUBS.update({111, 222})
st, sl, seen = cycle(CL + 3, [[mk("AAAUSDT"), dict(behind)], [mk("EURUSD")]], subs=(222, 111))
check("чат с 403 не получает повторных попыток в следующих проходах", [c for c, _ in blocked_calls].count(222) == 1, str(blocked_calls))
m.SUBS.clear()
m.send_signal = lambda chat, r, kb, prefix="": sent.append((chat, r["symbol"])) or {"ok": True}

# совместимость: вызов без boundary работает как раньше (любой возраст, без повторов)
st, sl, seen = cycle(CL + 9999, [[mk("AAAUSDT")]], boundary=None)
check("без boundary: старое поведение — сигнал отправлен независимо от возраста", st["sent"] == 1 and st["lag"] is None and sl == [])

# ───────────────────────── /status и /auto ─────────────────────────
m.LAST_CYCLE.clear()
m.LAST_CYCLE.update({"time": real_time.time() - 10, "pairs": 18, "errors": 0, "closed": 0, "raw": 2, "live": 1, "sent": 1, "repeat": 0,
                     "skipped_edge": 0, "late": 2, "behind": 1, "retries": 3, "lag": 4.0, "error_text": ""})
s = m.format_status(111)
check("/status: следующая проверка со временем", bool(m.re.search(r"Следующая: \d\d:\d\d:\d\d", s)), s.split("\n")[3])
check("/status: задержка старта, повторы, запоздавшие, отставший источник",
      "стартовала через 4 с" in s and "повторных запросов к источнику: 3" in s and "не отправлено: 2" in s and "по 1 парам" in s)
m.LAST_CYCLE.clear()
m.LAST_CYCLE.update({"time": real_time.time() - 10, "pairs": 18, "errors": 0, "closed": 0, "raw": 0, "live": 0, "sent": 0, "repeat": 0, "skipped_edge": 0,
                     "error_text": ""})
check("/status: старый формат статистики (без новых полей) не ломается", "Последняя проверка" in m.format_status(111))
m.LAST_CYCLE.clear()
outs = []
m.send = lambda chat, text, kb=None: outs.append(text) or {"ok": True}
m.SUBS.clear()
m.do_auto(777)
check("/auto: сообщение про точное время и следующую проверку", "сразу после закрытия каждой свечи" in outs[-1] and "Следующая проверка:" in outs[-1] and "90 с" in outs[-1], outs[-1][:80])
m.SUBS.clear()


# ───────────────────────── скорость: крипта не ждёт форекс ─────────────────────────
import threading

fx_pairs = [(x, "yahoo") for x in m.FOREX_PAIRS]
order, release = [], threading.Event()
slow_crypto, slow_fx = mk("AAAUSDT"), mk("EURUSD")
slow_fx["source"] = "yahoo"


def slow_scan(tf, pairs=None):
    if pairs == fx_pairs:
        order.append("forex: запрос ушёл")
        got = release.wait(5)           # источник «завис», пока сигнал по крипте не отправлен
        order.append("forex: ответ" if got else "forex: ТАЙМАУТ")
        return [slow_fx]
    order.append("крипта: ответ")
    return [slow_crypto]


def slow_send(chat, r, kb, prefix=""):
    order.append("отправлен " + r["symbol"])
    if r["symbol"] == "AAAUSDT":
        release.set()
    return {"ok": True}


m.scan, m.send_signal = slow_scan, slow_send
m.time = FakeTime(CL + 3)
st = m.auto_cycle({}, [111], CL)
m.time = real
check("крипта отправлена, пока форекс ещё не ответил", "отправлен AAAUSDT" in order and order.index("отправлен AAAUSDT") < order.index("forex: ответ")
      and "forex: ТАЙМАУТ" not in order, str(order))
check("форекс после ответа тоже отправлен", "отправлен EURUSD" in order and order.index("forex: ответ") < order.index("отправлен EURUSD") and st["sent"] == 2, str(order))
check("в статистике доставки по каждому сигналу: секунды после закрытия свечи", st["delays"] == [3, 3], str(st["delays"]))
m.send_signal = lambda chat, r, kb, prefix="": sent.append((chat, r["symbol"])) or {"ok": True}

# ───────────────────────── /journal: скорость авто-сигналов отдельно от ручных ─────────────────────────
def entry(kind, delay, i=0, result="win"):
    return {"id": f"{kind}{i}", "symbol": "BTCUSDT", "source": "bybit", "tf": "5", "dir": "BUY", "score": 6, "entry": 1.0,
            "bar_t": 1_700_000_000 + i * 300, "exp": 3, "sent_at": 1_700_000_300 + i * 300, "delay": delay, "kind": kind,
            "result": result, "exit": 1.1, "chats": [], "notified": []}


old_auto = [entry("auto", 300, i) for i in range(30)]
new_auto = [entry("auto", 6, 100 + i) for i in range(20)]
manual = [entry("manual", 150, 200), entry("manual", 204, 201)]
paper = [entry("paper", 1, 300)]
txt = "\n".join(m.speed_lines(old_auto + new_auto + manual + paper))
check("скорость: только последние 20 авто-сигналов (старые медленные не тянут вниз)", "последние 20): в среднем 6 с" in txt and "самый поздний — 6 с" in txt, txt)
check("скорость: ручные проверки отдельно и не входят в среднее авто", "Ручные проверки" in txt and "2 мин 57 с" in txt and "Ручные проверки (кнопки «Сигнал» и «Скан») сюда не входят" in txt)
check("скорость: записи «демо» (paper) не учитываются", "1 с" not in txt.split("Ручные")[0])
txt_manual = "\n".join(m.speed_lines(manual + [{"id": "x", "kind": None, "delay": None}]))
check("нет авто-сигналов: честно сказано, что скорость не измерена (а не «2 мин 27 с»)", "Авто-сигналов в журнале пока нет" in txt_manual and "в среднем 2 мин 57 с" in txt_manual, txt_manual)
check("записи без kind/delay (старый журнал) не ломают раздел", m.speed_lines([{"id": "y"}]) is not None)
check("авто 2 мин 27 с форматируется минутами", "2 мин 27 с" in "\n".join(m.speed_lines([entry("auto", 147, 1)])))

real_journal = m.JOURNAL
m.JOURNAL = SimpleNamespace(snapshot=lambda: old_auto + new_auto + manual, horizon_stats=lambda: {})
full = m.format_journal()
m.JOURNAL = real_journal
check("format_journal: раздел скорости есть, прежней смешанной фразы нет",
      "Скорость авто-сигналов" in full and "Сигнал приходит в среднем" not in full and "Последние сигналы" in full, full[-400:])

# ───────────────────────── поздний ручной сигнал: когда закроется следующая свеча ─────────────────────────
t_late2 = m.format_signal(res_for(B), now=B + 200)
check("поздний сигнал: время закрытия следующей свечи и подсказка про авто-сигнал", f"Следующая свеча закроется в {local(B + 300)}" in t_late2 and "/auto" in t_late2)
t_dead2 = m.format_signal(res_for(B), now=B + 1000)
check("устаревший сигнал: следующая свеча считается после текущего момента", f"Следующая свеча закроется в {local(B + 1200)}" in t_dead2, t_dead2[-200:])
check("свежий сигнал: строки про следующую свечу нет", "Следующая свеча" not in m.format_signal(res_for(B), now=B + 4))

# ───────────────────────── /status: доставка сигналов ─────────────────────────
m.LAST_CYCLE.clear()
m.LAST_CYCLE.update({"time": real_time.time() - 10, "pairs": 17, "errors": 0, "closed": 0, "raw": 2, "live": 2, "sent": 2, "repeat": 0,
                     "skipped_edge": 0, "late": 0, "behind": 0, "retries": 0, "lag": 3.0, "delays": [4.0, 8.0], "error_text": ""})
s2 = m.format_status(111)
check("/status: средняя и максимальная доставка", "сигналы дошли через 6 с после закрытия свечи (самый поздний — 8 с)" in s2, s2)
m.LAST_CYCLE["delays"] = [5.0]
check("/status: один сигнал — без «самый поздний»", "сигналы дошли через 5 с после закрытия свечи" in m.format_status(111) and "самый поздний" not in m.format_status(111))
m.LAST_CYCLE["delays"] = []
check("/status: сигналов не было — строки про доставку нет", "сигналы дошли" not in m.format_status(111))
m.LAST_CYCLE.clear()

print("ИТОГО:", "ALL OK" if ok else "ЕСТЬ ОШИБКИ")
sys.exit(0 if ok else 1)
