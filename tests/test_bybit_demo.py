"""Демо-счёт Bybit: адреса запросов и защита при смене счёта (без сети)."""
import os, sys, tempfile
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import trader as T

bad = 0
def check(name, ok, info=""):
    global bad
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else f"  {info}"))
    bad += not ok

class R:
    status_code = 200
    def json(self):
        return {"retCode": 0, "result": {"list": [{"totalEquity": "100", "totalAvailableBalance": "90",
                "coin": [{"coin": "USDT", "equity": "100", "walletBalance": "100"}]}], "timeSecond": "1"}}
class S:
    urls = []
    def request(self, method, url, **kw):
        self.urls.append(url)
        return R()

path = os.path.join(tempfile.mkdtemp(), "t.json")
real = T.Trader(path, "k", "s", session=S())
real.set("enabled", True)
check("реальный счёт: после перезапуска включён", T.Trader(path, "k", "s").enabled)
demo = T.Trader(path, "k", "s", session=S(), demo=True)
check("переход на демо выключает автоторговлю", not demo.enabled)
demo.set("enabled", True)
check("демо: после перезапуска включён", T.Trader(path, "k", "s", demo=True).enabled)
check("переход с демо на реальный выключает", not T.Trader(path, "k", "s").enabled)
S.urls.clear()
out = demo.check_connection()
check("проверка: без query-api и без ошибки", "error" not in out and not any("query-api" in u for u in S.urls), (out, S.urls))
check("приватные запросы идут на демо", any(u.startswith(T.DEMO_URL + "/v5/account") for u in S.urls), S.urls)
check("публичные — на основную биржу", all(u.startswith(T.LIVE_URL) for u in S.urls if "/v5/market/" in u), S.urls)
print("ALL OK" if not bad else "ЕСТЬ ОШИБКИ")
sys.exit(bool(bad))
