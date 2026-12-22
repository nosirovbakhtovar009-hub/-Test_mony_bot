import os
import importlib.util
import json
import sys
import time

BOT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "main.py")
spec = importlib.util.spec_from_file_location("botmain", BOT)
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)
m.set_mode("normal", persist=False)   # старые тесты написаны под порог 4/6 и ADX 20

ok = True


def check(name, cond, extra=""):
    global ok
    print(("PASS" if cond else "FAIL"), name, extra)
    ok &= bool(cond)


class Resp:
    def __init__(self, payload, code=200):
        self.payload, self.status_code = payload, code

    def json(self):
        return self.payload


def yahoo_payload(tf_min, now, trailing):
    """Как у Yahoo: свечи до текущей (незакрытой) включительно + опциональная лишняя строка с «живой» ценой."""
    size = tf_min * 60
    cur_open = now // size * size              # открытие текущей, ещё не закрытой свечи
    ts = [cur_open - size * k for k in range(300, -1, -1)]   # ... , предыдущая, текущая
    price = 1.42
    o = [price + i * 1e-5 for i in range(len(ts))]
    if trailing == "live_row":                 # лишняя строка с неровным временем
        ts.append(now - 3)
        o.append(o[-1])
    elif trailing == "null_row":               # пустая строка (все None) — отфильтруется
        ts.append(cur_open + size)
        o.append(None)
    vals = lambda d: [None if x is None else x + d for x in o]
    return {"chart": {"error": None, "result": [{
        "meta": {"regularMarketPrice": 1.4299},
        "timestamp": ts,
        "indicators": {"quote": [{"open": vals(0), "high": vals(2e-4), "low": vals(-2e-4), "close": vals(1e-5)}]},
    }]}}


for tf in ("1", "5", "15", "60"):
    for trailing in ("none", "live_row", "null_row"):
        now = int(time.time())
        payload = yahoo_payload(int(tf), now, trailing)
        m.requests.get = lambda *a, _p=payload, **k: Resp(_p)
        cd = m.fetch_yahoo("EURUSD", tf)
        last_close = cd["t"][-1] + int(tf) * 60
        check(f"yahoo tf={tf} {trailing}: последняя свеча закрыта",
              last_close <= time.time() and len(cd["c"]) >= 80,
              f"(закрыта {int(time.time()) - last_close} с назад, свечей {len(cd['c'])})")
        check(f"yahoo tf={tf} {trailing}: цена 'last' берётся из meta", abs(cd["last"] - 1.4299) < 1e-9)

# analyze не должен показывать время закрытия в будущем
now = int(time.time())
payload = yahoo_payload(5, now, "live_row")
m.requests.get = lambda *a, _p=payload, **k: Resp(_p)
m._cache.clear()
r = m.analyze("EURUSD", "yahoo", "5")
check("analyze: closed_at <= now", r["closed_at"] <= time.time(), f"{r['closed_at'] - time.time():+.0f} с")

# Bybit без изменений: последняя (текущая) свеча отбрасывается
now = int(time.time())
size = 300
cur_open = now // size * size
rows = [[str((cur_open - size * k) * 1000), "100", "101", "99", "100.5", "1", "1"] for k in range(0, 300)]
bybit = {"retCode": 0, "result": {"list": rows}}   # Bybit отдаёт от новых к старым
m.requests.get = lambda *a, **k: Resp(bybit)
cd = m.fetch_bybit("BTCUSDT", "5")
check("bybit: последняя свеча закрыта", cd["t"][-1] + 300 <= time.time(), f"{cd['t'][-1] + 300 - time.time():+.0f} с")

print("\nALL OK" if ok else "\nSOME FAILED")
sys.exit(0 if ok else 1)
