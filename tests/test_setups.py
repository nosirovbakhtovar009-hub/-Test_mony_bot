"""Режим «Сетапы»: объём под риск 1%, команды, пустой результат и ошибки (без сети)."""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import main as m

bad = 0
def check(name, ok, info=""):
    global bad
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else f"  {info}"))
    bad += not ok

OUT = []
m.send = lambda c, t, k=None: OUT.append((t, k)) or {"ok": True}
m.typing = lambda c: None
res = lambda s, d, atr=2.0: {"symbol": s, "source": "bybit", "dir": d, "cd": {"last": 100.0},
                             "ev": {"atr": atr, "score": 5 if d == "BUY" else -5}}
m.scan = lambda tf, pairs=None: [res("BTCUSDT", "BUY"), res("ETHUSDT", "SELL"), res("SOLUSDT", "WAIT")]
m.handle_text(1, "/setups 1h 100")
t = OUT[-1][0]
check("вход, стоп, тейки", "Стоп: 97.000" in t and "Тейк 2: 106.000" in t and "SOLUSDT" not in t, t)
check("объём под риск 1%", "Объём: 33 $" in t and "−1.00 $" in t, t)
check("продажа: стоп выше", "Стоп: 103.000" in t, t)
t = m.setup_text(res("X", "BUY", 0.1), 100.0)
check("без плеча: не больше депозита", "Объём: 100 $" in t, t)
m.scan = lambda tf, pairs=None: [res("BTCUSDT", "WAIT")]
m.handle_callback(1, "stp:")
check("нет сетапов", "сетапов нет" in OUT[-1][0])
m.scan = lambda tf, pairs=None: [{"symbol": "BTCUSDT", "error": "нет связи"}]
m.handle_callback(1, "stp:15:250")
check("ошибка данных", "нет связи" in OUT[-1][0] and "250" in OUT[-1][0])
m.handle_text(1, "/setups 1h abc")
check("плохой депозит", "Пример" in OUT[-1][0])
check("кнопка в меню", "stp:" in str(m.main_menu()))
sys.exit(1 if bad else 0)
