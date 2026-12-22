import os
import importlib.util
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


# --- edge(): skip только при доказанном минусе ---------------------------------
m.PAYOUT = 85
e_noise = m.edge((11, 12, 0))        # 23 сделки, 48% — шум
check("23 сделки, 48% -> НЕ skip", not e_noise["skip"] and e_noise["verdict"] == "few", str(e_noise["verdict"]))
e_mid = m.edge((20, 28, 0))          # 48 сделок, 42% — интервал захватывает безубыток?
print("   48 сделок 42%:", e_mid["verdict"], f"{e_mid['lo']:.0f}-{e_mid['hi']:.0f}")
e_bad = m.edge((60, 140, 0))         # 200 сделок, 30% — явный минус
check("200 сделок, 30% -> skip", e_bad["skip"] and e_bad["verdict"] == "bad")
e_good = m.edge((140, 60, 0))
check("200 сделок, 70% -> не skip", not e_good["skip"] and e_good["verdict"] == "good")


# --- auto_cycle с подменой scan/send -------------------------------------------
def fake(symbol, raw, d, skip=False, stale=False, blocked=""):
    return {"symbol": symbol, "raw_dir": raw, "dir": d, "stale": stale, "blocked": blocked,
            "edge": {"skip": skip}, "source": "bybit", "tf": "5",
            "ev": {"score": 4 if d == "BUY" else (-4 if d == "SELL" else 0), "votes": [], "atr": 1.0},
            "cd": {"last": 100.0}, "closed_at": time.time() - 30}


scan_result = [
    fake("BTCUSDT", "BUY", "BUY"),                       # отправить
    fake("ETHUSDT", "SELL", "SELL", skip=True),           # отсеять по истории
    fake("SOLUSDT", "BUY", "WAIT", blocked="боковик"),    # отсеяно фильтром
    fake("EURUSD", "WAIT", "WAIT"),
    fake("GBPUSD", "BUY", "BUY", stale=True),             # рынок закрыт — не считаем
    {"symbol": "XRPUSDT", "error": "Нет связи с Bybit"},   # ошибка данных
]
sent = []
m.scan = lambda tf: scan_result
m.send = lambda chat, text, kb=None: sent.append((chat, text)) or {"ok": True}
m.format_signal = lambda r: f"SIGNAL {r['symbol']}"

state = {}
st = m.auto_cycle(state, [111])
check("цикл 1: отправлен 1 сигнал", st["sent"] == 1 and len(sent) == 1 and "BTCUSDT" in sent[0][1], str(st))
check("цикл 1: до фильтров 3, после 2", st["raw"] == 3 + 0 and st["live"] == 2, f"raw={st['raw']} live={st['live']}")
check("цикл 1: отсеяно по истории 1", st["skipped_edge"] == 1)
check("цикл 1: ошибок 1, форекс закрыт 1", st["errors"] == 1 and st["closed"] == 1 and "Bybit" in st["error_text"])

st = m.auto_cycle(state, [111])
check("цикл 2: тот же сигнал не повторяется", st["sent"] == 0 and st["repeat"] == 1 and len(sent) == 1, str(st))
check("цикл 2: отсеянная по истории пара снова в «отсеяно», а не в «уже были»", st["skipped_edge"] == 1)

# сбой отправки (не 403) — сигнал не теряется, уйдёт в следующем цикле
real_send = m.send
m.send = lambda chat, text, kb=None: {"ok": False, "description": "нет связи с Telegram"}
fail_state = {}
st_f = m.auto_cycle(fail_state, [333])
check("сбой сети: не считается отправленным", st_f["sent"] == 0 and fail_state[333].get("BTCUSDT") is None, str(fail_state))
m.send = real_send
st_f = m.auto_cycle(fail_state, [333])
check("сбой сети: в след. цикле сигнал уходит", st_f["sent"] == 1)
sent.pop()  # убираем лишнюю запись, чтобы счётчики ниже остались прежними

# сигнал исчез (WAIT), затем вернулся — должен прийти снова
scan_result[0] = fake("BTCUSDT", "WAIT", "WAIT")
m.auto_cycle(state, [111])
scan_result[0] = fake("BTCUSDT", "BUY", "BUY")
st = m.auto_cycle(state, [111])
check("после паузы сигнал приходит снова", st["sent"] == 1 and len(sent) == 2, str(st))

# смена направления — новый сигнал
scan_result[0] = fake("BTCUSDT", "SELL", "SELL")
st = m.auto_cycle(state, [111])
check("смена направления -> новый сигнал", st["sent"] == 1 and len(sent) == 3)

# блокировка бота пользователем (403) — подписчик удаляется, цикл не падает
m.SUBS.add(222)
m.save_subs = lambda: None
m.send = lambda chat, text, kb=None: {"ok": False, "error_code": 403}
scan_result[0] = fake("BTCUSDT", "BUY", "BUY")
st = m.auto_cycle({}, [222])
check("403: подписчик удалён, ошибок нет", 222 not in m.SUBS and st["sent"] == 0)

# --- /status -------------------------------------------------------------------
m.SUBS.clear()
m.SUBS.add(111)
m.LAST_CYCLE.clear()
txt = m.format_status(111)
check("status до первой проверки", "ещё не было" in txt, txt.splitlines()[-1])
m.LAST_CYCLE.update(st)
m.LAST_CYCLE.update({"raw": 5, "live": 0, "errors": 2, "pairs": 18, "closed": 0, "sent": 0, "repeat": 0,
                     "skipped_edge": 0, "error_text": "Нет связи <b>", "time": time.time() - 125})
txt = m.format_status(111)
check("status: фильтры отсекают", "фильтры" in txt and "2 мин" in txt and "&lt;b&gt;" in txt)
print("\n--- /status ---\n" + txt)
m.LAST_CYCLE.update({"raw": 0, "live": 0, "errors": 0})
check("status: нет сигналов", "рынок без чёткого направления" in m.format_status(111))
check("status: авто выключено", "выключены" in m.format_status(999))

print("\nALL OK" if ok else "\nSOME FAILED")
sys.exit(0 if ok else 1)
