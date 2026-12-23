"""Часовой и дневной анализ из меню (без сети)."""
import os, sys, tempfile, time, random
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import main as m

bad = 0
def check(name, ok, info=""):
    global bad
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else f"  {info}"))
    bad += not ok

tmp = tempfile.mkdtemp()
m.JOURNAL = m.journal.Journal(os.path.join(tmp, "j.json"), m.get_candles)
OUT = []
m.send = lambda c, t, k=None: OUT.append((t, k, None)) or {"ok": True}
m.tg_photo = lambda c, png, t, k=None: OUT.append((t, k, png)) or {"ok": True}
m.typing = lambda c: None

def candles(tf):
    size, n = int(tf) * 60, 600 if tf != "43200" else 90
    end = int(time.time()) // size * size
    rnd, p, rows = random.Random(1), 100.0, []
    for i in range(n):
        o, p = p, p + rnd.uniform(-1, 1.2)
        rows.append((end - (n - i) * size, o, max(o, p) + .3, min(o, p) - .3, p))
    d = {k: [r[i] for r in rows] for i, k in enumerate("tohlc")}
    d["last"] = p
    return d
m.get_candles = lambda s, src, tf: candles(tf)

datas = [b["callback_data"] for r in m.main_menu()["inline_keyboard"] for b in r]
check("обе кнопки в меню", "an:60" in datas and "an:1440" in datas, datas)
for tf, title in (("60", "Часовой анализ"), ("1440", "Дневной анализ")):
    OUT.clear()
    m.handle_callback(1, f"an:{tf}")
    check(f"{title}: выбор пары", f"an:{tf}:BTCUSDT" in str(OUT[-1][1]))
    for sym in ("BTCUSDT", "EURUSD"):
        OUT.clear()
        m.handle_callback(1, f"an:{tf}:{sym}")
        text = "\n".join(o[0] for o in OUT)
        check(f"{title} {sym}: разбор со временем", title in text and "Свеча" in text and ("Актуально до" in text or "закрыт" in text), text)
        check(f"{title} {sym}: график", OUT[0][2] is not None)
check("в журнал не пишется", not m.JOURNAL.entries)
OUT.clear(); m.handle_text(1, "/day btc")
check("/day btc", "Дневной анализ" in OUT[0][0])
OUT.clear(); m.handle_callback(1, "an:")
check("сетка всех интервалов", all(f"'an:{t}'" in str(OUT[-1][1]) for t in m.ANALYSIS_TFS))
for tf in m.ANALYSIS_TFS:
    for sym in ("BTCUSDT", "EURUSD"):
        OUT.clear(); m.handle_callback(1, f"an:{tf}:{sym}")
        check(f"интервал {m.TF_LABEL[tf]} {sym}", OUT and m.TF_LABEL[tf] in OUT[0][0] and OUT[0][2] is not None, OUT)
utc = lambda *a: int(m.datetime(*a, tzinfo=m.timezone.utc).timestamp())
check("конец месяца", m.candle_end(utc(2026, 12, 1), "43200") == utc(2027, 1, 1)
      and m.candle_end(utc(2026, 1, 31, 23), "43200") == utc(2026, 3, 1))
check("склейка в 4ч", m.merge_rows([(0, 1, 2, 0, 1), (3600, 1, 5, 1, 4), (14400, 4, 4, 3, 3)], 240) == [(0, 1, 5, 0, 4), (14400, 4, 4, 3, 3)])
monday = 1798416000   # понедельник 28.12.2026 00:00 UTC
cd = {k: [] for k in "tohlc"}
for i in range(-7, 14):
    cd["t"].append(monday + i * 86400 - (3600 if i % 2 else 0))
    for k in "ohlc":
        cd[k].append(float(i))
keys, rows = m.resample(cd, m.WEEK_MIN)
check("недельные свечи с понедельника", [(r[0], r[3]) for r in rows] == [(0.0, 6.0), (7.0, 13.0)], rows)
print("ALL OK" if not bad else "ЕСТЬ ОШИБКИ")
sys.exit(bool(bad))
