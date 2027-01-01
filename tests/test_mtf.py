"""Все таймфреймы одной картинкой (без сети)."""
import os, random, sys, time
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import main as m

bad = 0
def check(name, ok, info=""):
    global bad
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else f"  {info}"))
    bad += not ok

OUT = []
m.send = lambda c, t, k=None: OUT.append((t, k, None)) or {"ok": True}
m.typing = lambda c: None
m.tg_photo = lambda c, png, t, k=None: OUT.append((t, k, png)) or {"ok": True}

def candles(symbol, source, tf):
    if tf == "1440":
        raise m.DataError("мало свечей")
    size = int(tf) * 60
    end = int(time.time()) // size * size
    rnd, p, rows = random.Random(int(tf)), 100.0, []
    for i in range(600):
        o, p = p, p + rnd.uniform(-1, 1.1)
        rows.append((end - (600 - i) * size, o, max(o, p) + .3, min(o, p) - .3, p))
    d = {k: [r[i] for r in rows] for i, k in enumerate("tohlc")}
    d["last"] = p
    return d
m.get_candles = candles

m.handle_text(1, "/mtf btc")
text, keyboard, png = OUT[-1]
check("картинка с подписью", png is not None and png.startswith(b"\x89PNG") and "BTCUSDT" in text, text)
check("подпись помещается", len(text) < 1000, len(text))
check("таймфрейм без данных не мешает", "из 6" in text, text)
check("кнопка обновить", "mtf:BTCUSDT" in str(keyboard))
if os.getenv("SAVE_PNG"):
    open(os.getenv("SAVE_PNG"), "wb").write(png)
m.handle_callback(1, "mtf:")
check("выбор пары", "выберите пару" in OUT[-1][0])
check("кнопка в меню", "mtf:" in str(m.main_menu()))
sys.exit(1 if bad else 0)
