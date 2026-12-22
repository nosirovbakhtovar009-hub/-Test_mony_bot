import importlib.util
import os
import random
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
spec = importlib.util.spec_from_file_location("botmain", os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "main.py"))
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)
m.set_mode("normal", persist=False)   # старые тесты написаны под порог 4/6 и ADX 20
import journal as J

ok = True


def check(name, cond, extra=""):
    global ok
    print(("PASS" if cond else "FAIL"), name, extra)
    ok &= bool(cond)


TMP = tempfile.mkdtemp(prefix="jr_")
repo_file = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "journal.json")
check("тесты не пишут journal.json в репозиторий", not os.path.exists(repo_file))


def synth(n=1000, tf_min=5, seed=1, base=100.0, end_age_sec=200):
    rnd = random.Random(seed)
    step = tf_min * 60
    now = int(time.time())
    last_open = (now - end_age_sec) // step * step - step
    t0 = last_open - (n - 1) * step
    price, rows, left, drift = base, [], 0, 0.0
    for i in range(n):
        if left <= 0:
            left, drift = rnd.randint(40, 150), rnd.choice([1, -1, 0]) * 0.04 * base / 100
        left -= 1
        o = price
        c = o + drift + rnd.gauss(0, 0.12 * base / 100)
        hi = max(o, c) + abs(rnd.gauss(0, 0.05 * base / 100))
        lo = min(o, c) - abs(rnd.gauss(0, 0.05 * base / 100))
        rows.append((t0 + i * step, o, hi, lo, c))
        price = c
    return {"t": [r[0] for r in rows], "o": [r[1] for r in rows], "h": [r[2] for r in rows],
            "l": [r[3] for r in rows], "c": [r[4] for r in rows], "last": rows[-1][4]}


def cut(cd, k):
    return {key: (v[:k] if isinstance(v, list) else v) for key, v in cd.items()}


def candles(times, closes):
    return {"t": list(times), "o": list(closes), "h": list(closes), "l": list(closes), "c": list(closes), "last": closes[-1]}


def fake_res(symbol="BTCUSDT", d="BUY", score=4, tf="5", source="bybit", n=100, close_last=100.0, closed_age=150):
    now = int(time.time())
    step = int(tf) * 60
    last_open = (now - closed_age) // step * step - step
    ts = [last_open - (n - 1 - i) * step for i in range(n)]
    cd = candles(ts, [100.0] * (n - 1) + [close_last])
    return {"symbol": symbol, "source": source, "tf": tf, "dir": d, "ev": {"score": score if d == "BUY" else -score},
            "cd": cd, "closed_at": last_open + step, "stale": False}


# 1. add()
jf = os.path.join(TMP, "j1.json")
jr = J.Journal(jf, lambda s, src, tf: None)
now = int(time.time())
res = fake_res(d="SELL", score=5, close_last=123.45)
check("add: запись добавлена", jr.add(res, "auto", 3, now=now))
e = jr.snapshot()[0]
check("add: вход = закрытие сигнальной свечи", e["entry"] == 123.45 and e["bar_t"] == res["cd"]["t"][-1])
check("add: сила — модуль счёта (SELL −5 → 5)", e["score"] == 5 and e["dir"] == "SELL")
check("add: опоздание = now − закрытие свечи", e["delay"] == max(0, now - res["closed_at"]), str(e["delay"]))
check("add: тот же сигнал повторно не пишется", not jr.add(res, "manual", 3, now=now) and len(jr.snapshot()) == 1)
res2 = dict(res, dir="BUY", ev={"score": 4})
check("add: другое направление на той же свече — отдельная запись", jr.add(res2, "auto", 3, now=now))
jr2 = J.Journal(jf, lambda s, src, tf: None)
check("файл: после перезапуска записи на месте", len(jr2.snapshot()) == 2 and not os.path.exists(jf + ".tmp"))
open(os.path.join(TMP, "bad.json"), "w").write("{не json")
check("файл: битый журнал не роняет бота", J.Journal(os.path.join(TMP, "bad.json"), None).snapshot() == [])

# 2. settle(): результаты
EXP = 3
TF = "5"
STEP = 300


def settle_case(direction, entry, exit_px):
    """Сигнал на свече bar_t; свеча выхода bar_t+EXP*STEP закрылась по exit_px."""
    r = fake_res(d=direction, tf=TF, close_last=entry, closed_age=3600)
    bar_t = r["cd"]["t"][-1]
    times = [bar_t + k * STEP for k in range(0, EXP + 3)]
    closes = [entry, entry + 1, entry - 1, exit_px, exit_px, exit_px]
    j = J.Journal(os.path.join(TMP, f"s_{direction}_{exit_px}.json"), lambda s, src, tf: candles(times, closes))
    j.add(r, "auto", EXP)
    n = j.settle()
    return n, j.snapshot()[0]


for direction, exit_px, want in (("BUY", 105.0, "win"), ("BUY", 95.0, "loss"), ("SELL", 95.0, "win"),
                                 ("SELL", 105.0, "loss"), ("BUY", 100.0, "tie"), ("SELL", 100.0, "tie")):
    n, e = settle_case(direction, 100.0, exit_px)
    check(f"settle {direction}: вход 100 → выход {exit_px:g} = {want}", e["result"] == want and e["exit"] == exit_px and n == 1)

# выход считается по свече ровно через EXP свечей, не раньше и не позже
r = fake_res(d="BUY", tf=TF, close_last=100.0, closed_age=3600)
bar_t = r["cd"]["t"][-1]
times = [bar_t + k * STEP for k in range(0, 8)]
closes = [100, 200, 300, 90, 500, 600, 700, 800]          # свеча +3 = 90 → убыток для BUY (а +1, +2, +4 — «обманки»)
j = J.Journal(os.path.join(TMP, "exact.json"), lambda s, src, tf: candles(times, closes))
j.add(r, "auto", 3)
j.settle()
check("settle: берётся именно свеча +EXP (не соседние)", j.snapshot()[0]["result"] == "loss" and j.snapshot()[0]["exit"] == 90)

# ещё не время → не трогаем, данные не запрашиваем
calls = []
r = fake_res(d="BUY", tf=TF, closed_age=60)
j = J.Journal(os.path.join(TMP, "early.json"), lambda s, src, tf: calls.append(1))
j.add(r, "auto", 3)
check("settle: до экспирации ничего не делает и не ходит за данными", j.settle() == 0 and not calls and j.snapshot()[0]["result"] is None)

# момент ровно в срок, но данные ещё без выходной свечи → ждём
r = fake_res(d="BUY", tf=TF, closed_age=3600)
bar_t = r["cd"]["t"][-1]
lag = [bar_t, bar_t + STEP]                                 # данные отстают: свечи выхода ещё нет
j = J.Journal(os.path.join(TMP, "lag.json"), lambda s, src, tf: candles(lag, [100, 101]))
j.add(r, "auto", 3)
check("settle: данные отстали — запись ждёт", j.settle() == 0 and j.snapshot()[0]["result"] is None)
due = bar_t + 4 * STEP
check("settle: спустя сутки без свечи — «не проверена»", j.settle(now=due + J.GIVE_UP + 10) == 1 and j.snapshot()[0]["result"] == "void")

# дыра в данных (выходные): свечи после срока есть, а нужной нет → void сразу
gap = [bar_t, bar_t + STEP, bar_t + 10 * STEP]
j = J.Journal(os.path.join(TMP, "gap.json"), lambda s, src, tf: candles(gap, [100, 101, 102]))
j.add(r, "auto", 3)
check("settle: перерыв торгов (нужной свечи нет, есть более поздние) — void", j.settle() == 1 and j.snapshot()[0]["result"] == "void")

# сбой получения данных не роняет и не теряет запись
def boom(s, src, tf):
    raise ConnectionError("нет сети")
j = J.Journal(os.path.join(TMP, "boom.json"), boom)
j.add(r, "auto", 3)
check("settle: сбой сети — запись остаётся ждать", j.settle() == 0 and j.snapshot()[0]["result"] is None)

# запросы сгруппированы по паре/таймфрейму
calls = []
def counting(s, src, tf):
    calls.append((s, tf))
    return candles([bar_t + k * STEP for k in range(10)], [100.0] * 10)
j = J.Journal(os.path.join(TMP, "group.json"), counting)
for i in range(4):
    rr = fake_res(d="BUY", tf=TF, closed_age=3600 + i * 300)
    j.add(rr, "auto", 3)
j.settle()
check("settle: 4 записи одной пары — один запрос данных", len(calls) == 1, str(calls))

# 3. Согласованность с /backtest: вход c[i], выход c[i+EXP] — на настоящих расчётах бота
m.ADX_MIN, m.MTF_FILTER = 0, 0
full = synth(1000, 5, seed=3, base=97000.0)
agree, total, kinds = 0, 0, set()
for k in range(300, 900, 7):
    part = cut(full, k)
    m.get_candles = lambda s, src, t, _cd=part: _cd
    rr = m.analyze("BTCUSDT", "bybit", "5")
    if rr["dir"] == "WAIT":
        continue
    j = J.Journal(os.path.join(TMP, f"bt{k}.json"), lambda s, src, tf: full)
    j.add(rr, "auto", m.EXPIRY_CANDLES)
    j.settle()
    got = j.snapshot()[0]
    diff = full["c"][k - 1 + m.EXPIRY_CANDLES] - full["c"][k - 1]
    want = "tie" if diff == 0 else ("win" if (diff > 0) == (rr["dir"] == "BUY") else "loss")
    total += 1
    agree += got["result"] == want
    kinds.add(got["result"])
check("совпадает с определением бэктеста на реальных сигналах бота", total >= 5 and agree == total, f"{agree}/{total}, исходы {sorted(kinds)}")

# 4. Подключение в main.py
m.JOURNAL = J.Journal(os.path.join(TMP, "main.json"), lambda s, src, tf: None)
m.journal_add(fake_res(d="WAIT"), "auto")
check("journal_add: «ждать» не пишется", not m.JOURNAL.snapshot())
st = fake_res()
st["stale"] = True
m.journal_add(st, "auto")
check("journal_add: закрытый рынок не пишется", not m.JOURNAL.snapshot())

sent = []
m.typing = lambda chat_id: None
m.send = lambda chat, text, kb=None: sent.append((chat, text)) or {"ok": True}
m.analyze = lambda symbol, source, tf: fake_res(symbol=symbol, source=source, tf=tf)
m.send_signal = lambda chat, res, kb, prefix="": {"ok": True}
m.do_signal(1, "BTCUSDT", "bybit", "5")
check("do_signal: ручной сигнал записан как manual", [e["kind"] for e in m.JOURNAL.snapshot()] == ["manual"])
m.do_signal(1, "BTCUSDT", "bybit", "5")
check("do_signal: повторный запрос на той же свече не дублирует", len(m.JOURNAL.snapshot()) == 1)
m.send_signal = lambda chat, res, kb, prefix="": {"ok": False}
m.do_signal(1, "ETHUSDT", "bybit", "5")
check("do_signal: не доставлен — не записывается", len(m.JOURNAL.snapshot()) == 1)

m.JOURNAL = J.Journal(os.path.join(TMP, "auto.json"), lambda s, src, tf: None)
m.send_signal = lambda chat, res, kb, prefix="": {"ok": True}
rr = fake_res(symbol="SOLUSDT")
rr.update(raw_dir="BUY", blocked="", edge={"skip": False})
m.scan = lambda tf: [rr]
st = m.auto_cycle({}, [11, 22])           # два подписчика
check("auto_cycle: два подписчика — одна запись в журнале", st["sent"] == 2 and len(m.JOURNAL.snapshot()) == 1
      and m.JOURNAL.snapshot()[0]["kind"] == "auto")
m.send_signal = lambda chat, res, kb, prefix="": {"ok": False, "description": "сеть"}
m.JOURNAL = J.Journal(os.path.join(TMP, "auto2.json"), lambda s, src, tf: None)
m.auto_cycle({}, [11])
check("auto_cycle: сбой отправки — в журнал не пишем", not m.JOURNAL.snapshot())

# 5. Отчёт /journal
m.JOURNAL = None
check("format_journal без journal.py", "journal.py" in m.format_journal())
m.JOURNAL = J.Journal(os.path.join(TMP, "empty.json"), None)
txt = m.format_journal()
check("format_journal: пустой журнал", "Пока пуст" in txt)


def entry(i, source, score, result, d="BUY", delay=150, tf="5"):
    return {"id": f"x{i}", "symbol": "BTCUSDT" if source == "bybit" else "EURUSD", "source": source, "tf": tf,
            "dir": d, "score": score, "entry": 1.0, "bar_t": 1_000_000 + i * 300, "exp": 3,
            "sent_at": int(time.time()) - 10_000 + i * 60, "delay": delay, "kind": "auto", "result": result, "exit": 1.0}


rnd = random.Random(1)
items = []
for i in range(60):
    src = "bybit" if i % 2 == 0 else "yahoo"
    score = rnd.choice([4, 4, 5, 6])
    items.append(entry(i, src, score, rnd.choice(["win", "loss", "win", "loss", "tie"]), d=rnd.choice(["BUY", "SELL"]),
                       delay=rnd.randint(5, 290)))
items.append(entry(100, "bybit", 4, None))
items.append(entry(101, "yahoo", 5, "void"))
m.JOURNAL = J.Journal(os.path.join(TMP, "full.json"), None)
m.JOURNAL.entries = items
txt = m.format_journal()
print("\n--- /journal ---\n" + txt + "\n")
for needle in ("Итог:", "Вывод:", "По рынкам", "По силе сигнала", "⏱", "Последние сигналы", "ждут экспирации: 1", "не удалось проверить: 1"):
    check(f"отчёт содержит «{needle}»", needle in txt)
check("отчёт короче лимита Telegram (4096)", len(txt) < 4096, str(len(txt)))
w = sum(1 for e in items if e["result"] == "win")
l = sum(1 for e in items if e["result"] == "loss")
check("процент побед в отчёте верный", f"{w / (w + l) * 100:.1f}% побед из {w + l} сделок" in txt)

# мало сделок → честный вывод, а не «работает»
m.JOURNAL.entries = [entry(i, "bybit", 4, "win") for i in range(5)]
txt = m.format_journal()
check("5 побед подряд — всё равно «мало сделок»", "мало сделок" in txt and "выше безубытка" not in txt.split("Вывод:")[1][:60])
m.JOURNAL.entries = [entry(i, "bybit", 4, "tie") for i in range(3)]
check("только ничьи — отчёт строится", "только ничьи" in m.format_journal())

# команда /journal
sent.clear()
m.handle_text(7, "/journal")
check("команда /journal отвечает", len(sent) == 1 and "Журнал сигналов" in sent[0][1])
check("/journal в справке", "/journal" in m.help_text())

print("\nALL OK" if ok else "\nSOME FAILED")
sys.exit(0 if ok else 1)
