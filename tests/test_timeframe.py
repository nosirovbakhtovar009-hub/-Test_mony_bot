"""Режим таймфрейма авто-сигналов (без сети)."""
import os, sys, tempfile, json
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import main as m

bad = 0
def check(name, ok, info=""):
    global bad
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else f"  {info}"))
    bad += not ok

m.SETTINGS_FILE = os.path.join(tempfile.mkdtemp(), "s.json")
m.OWNER_ID = 1
m.set_auto_tf("5", persist=False)
sent = []
m.send = lambda c, t, k=None: sent.append((t, k)) or {"ok": True}
check("кнопка в меню", "'tf:'" in str(m.main_menu()))
m.handle_callback(1, "tf:")
check("экран: пять кнопок, галочка на 5м", all(f"'tf:{t}'" in str(sent[-1][1]) for t in m.SIGNAL_TFS) and "✅ 5м" in str(sent[-1][1]))
m.handle_callback(2, "tf:15")
check("чужой не меняет", m.AUTO_TF == "5")
m.handle_callback(1, "tf:15")
check("владелец меняет и сохраняется", m.AUTO_TF == "15" and json.load(open(m.SETTINGS_FILE))["tf"] == "15")
check("проверка по свечам 15м", m.next_check_time(1000) == 1800 + m.AUTO_DELAY_SEC)
m.AUTO_TF = "5"; m.load_auto_tf()
check("загружается после перезапуска", m.AUTO_TF == "15")
m.handle_text(1, "/tf 1m")
check("1м: проверка каждую минуту", m.AUTO_TF == "1" and m.next_check_time(1000) == 1020 + m.AUTO_DELAY_SEC)
m.handle_callback(1, "tf:1440")
check("дневной для сигналов не принимается", m.AUTO_TF == "1")
print("ALL OK" if not bad else "ЕСТЬ ОШИБКИ")
sys.exit(bool(bad))
