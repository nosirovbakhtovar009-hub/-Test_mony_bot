import importlib.util, os, sys, tempfile, time
os.environ.setdefault("BOT_TOKEN", "test")
spec = importlib.util.spec_from_file_location("botmain", os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "main.py"))
m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
m.SUBSCRIBERS_FILE = os.path.join(tempfile.mkdtemp(), "s.json")

class Stop(BaseException): pass
waits = []
def fake_wait(t):
    waits.append(t); raise Stop
m._wake.wait = fake_wait
m.SUBS.add(5)
seen = {}
m.scan = lambda tf, pairs=None: seen.setdefault("n", 0) or [] 
try:
    m.auto_loop()
except Stop:
    pass
w = waits[0]
nxt = m.next_check_time()
print("ожидание до следующей проверки: %.1f с" % w, "| следующая проверка через %.1f с" % (nxt - time.time()))
ok = 1.0 <= w <= 303.5 and abs((time.time() + w) - nxt) < 2 and (nxt % 300) == m.AUTO_DELAY_SEC
print("LAST_CYCLE.lag =", m.LAST_CYCLE.get("lag"), "boundary =", m.LAST_CYCLE.get("boundary"), "| граница кратна 300:", m.LAST_CYCLE.get("boundary") % 300 == 0)
print("ИТОГО:", "ALL OK" if ok and m.LAST_CYCLE.get("lag") is not None else "ОШИБКА")
