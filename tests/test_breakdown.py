"""Разбивка журнала по парам и часам (без сети)."""
import os, sys, tempfile
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import main as m

bad = 0
def check(name, ok, info=""):
    global bad
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else f"  {info}"))
    bad += not ok

m.JOURNAL = m.journal.Journal(os.path.join(tempfile.mkdtemp(), "j.json"), m.get_candles)
check("пусто", "пока нет" in m.format_breakdown())
def add(sym, res, hour, kind="auto"):
    bar = 1798675200 + (hour - m.TZ_OFFSET) * 3600   # 31.12.2026 00:00 UTC
    m.JOURNAL.entries.append({"id": str(len(m.JOURNAL.entries)), "symbol": sym, "tf": "5", "bar_t": bar,
                              "result": res, "kind": kind,
                              "source": "bybit", "score": 5, "dir": "BUY", "sent_at": bar, "exp": 3, "delay": 3})
for i in range(30):
    add("BTCUSDT", "win" if i < 15 else "loss", 9)
add("EURUSD", "win", 14)
add("EURUSD", "tie", 14)
add("EURUSD", "loss", 14, "paper")
t = m.format_breakdown()
check("пара без пометки при 30 сделках", "• BTCUSDT: 50% из 30\n" in t, t)
check("мало сделок помечено, демо и ничьи не считаются", "• EURUSD: 100% из 1 ⚠️" in t, t)
check("часы по местному времени", "09:00–09:59: 50% из 30" in t and "14:00–14:59" in t, t)
for s in m.CRYPTO_PAIRS + m.FOREX_PAIRS:
    for h in range(24):
        add(s, "win", h)
check("влезает в одно сообщение Telegram", len(m.format_breakdown()) < 4096, len(m.format_breakdown()))
sent = []
m.send = lambda c, t, k=None: sent.append((t, k)) or {"ok": True}
m.handle_text(1, "/journal")
check("кнопка под журналом", "'stats'" in str(sent[-1][1]))
m.handle_callback(1, "stats")
check("кнопка открывает разбивку", "По парам и часам" in sent[-1][0])
print("ALL OK" if not bad else "ЕСТЬ ОШИБКИ")
sys.exit(bool(bad))
