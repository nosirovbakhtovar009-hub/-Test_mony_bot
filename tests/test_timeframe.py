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
check("добавился второй", m.AUTO_TFS == ("5", "15"))
m.handle_callback(1, "tf:5")
check("владелец меняет и сохраняется", m.AUTO_TF == "15" and json.load(open(m.SETTINGS_FILE))["tf"] == "15")
check("проверка по свечам 15м", m.next_check_time(1000) == 1800 + m.AUTO_DELAY_SEC)
m.AUTO_TF = "5"; m.load_auto_tf()
check("загружается после перезапуска", m.AUTO_TF == "15")
m.handle_text(1, "/tf 1m")
check("1м: проверка каждую минуту", m.AUTO_TF == "1" and m.next_check_time(1000) == 1020 + m.AUTO_DELAY_SEC)
m.handle_callback(1, "tf:1440")
check("дневной для сигналов не принимается", m.AUTO_TF == "1")
m.handle_callback(1, "tf:1")
check("последний выключить нельзя", m.AUTO_TFS == ("1",))
m.handle_text(1, "/tf 5 15 1h")
check("три сразу", m.AUTO_TFS == ("5", "15", "60") and m.tfs_label() == "5м, 15м, 1ч")
m.handle_callback(1, "tf:30")
check("четвёртый не добавляется", len(m.AUTO_TFS) == 3 and "от 1 до 3" in sent[-1][0])
m.AUTO_TFS = ("1",); m.load_auto_tf()
check("набор загружается", m.AUTO_TFS == ("5", "15", "60"))
check("ближайшая проверка — по самому короткому", m.next_check_time(1000) == 1200 + m.AUTO_DELAY_SEC)
m.set_auto_tfs(("5", "15"), persist=False)
seen = []
def cycle(state, subs, boundary=None, tf=None):
    seen.append(tf)
    return dict.fromkeys(("pairs", "errors", "closed", "raw", "live", "sent", "repeat", "late", "skipped_edge", "lag",
                          "retries", "behind"), 0) | {"delays": []}
class Stop(BaseException):
    pass
def wait(t):
    raise Stop
m.auto_cycle, m.SUBS, m._wake.wait = cycle, {1}, wait
try:
    m.auto_loop()
except Stop:
    pass
check("цикл проверяет оба таймфрейма", sorted(seen) == ["15", "5"], seen)
print("ALL OK" if not bad else "ЕСТЬ ОШИБКИ")
sys.exit(bool(bad))
