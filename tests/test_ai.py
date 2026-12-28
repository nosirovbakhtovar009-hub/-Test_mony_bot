"""ИИ-разбор: доступ, запрос, кэш, лимит, ошибки (без сети)."""
import os, sys, tempfile, time, random
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import main as m

bad = 0
def check(name, ok, info=""):
    global bad
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else f"  {info}"))
    bad += not ok

OUT, CALLS = [], []
m.send = lambda c, t, k=None: OUT.append((t, k)) or {"ok": True}
m.typing = lambda c: None
m.start_ai = lambda f, *a: f(*a)

def candles(s, src, tf):
    size = int(tf) * 60
    end = int(time.time()) // size * size
    rnd, p, rows = random.Random(1), 100.0, []
    for i in range(600):
        o, p = p, p + rnd.uniform(-1, 1.2)
        rows.append((end - (600 - i) * size, o, max(o, p) + .3, min(o, p) - .3, p))
    d = {k: [r[i] for r in rows] for i, k in enumerate("tohlc")}
    d["last"] = p
    return d
m.get_candles = candles

class Reply:
    status_code = 200
    def json(self):
        return {"choices": [{"message": {"content": "Мнение: лучше ждать <тест>"}}]}

def post(url, json=None, headers=None, timeout=None):
    CALLS.append((url, json, headers))
    return Reply()
m.ai.requests.post = post

m.AI, m.OWNER_ID = m.ai.Advisor(""), 1
m.handle_text(1, "/ai btc 5")
check("без ключа — инструкция, без запроса", "не подключён" in OUT[-1][0] and not CALLS)
check("без ключа нет кнопки под сигналом", "Мнение ИИ" not in str(m.signal_keyboard("BTCUSDT", "5")))
m.AI = m.ai.Advisor("sk-test", daily_limit=2)
m.handle_text(2, "/ai btc 5")
check("чужому нельзя", "только владельцу" in OUT[-1][0] and not CALLS)
check("кнопка под сигналом", "ai:BTCUSDT:5" in str(m.signal_keyboard("BTCUSDT", "5")))
m.handle_callback(1, "ai:BTCUSDT:5")
check("ответ ИИ, HTML экранирован", "&lt;тест&gt;" in OUT[-1][0], OUT[-1][0])
url, body, head = CALLS[0]
check("запрос", url.endswith("/chat/completions") and body["model"] == "gpt-6-luna"
      and "BTCUSDT" in body["messages"][1]["content"] and head["Authorization"] == "Bearer sk-test")
m.handle_callback(1, "ai:BTCUSDT:5")
check("та же свеча — из памяти", len(CALLS) == 1)
m.handle_callback(1, "ai:ETHUSDT:5")
m.handle_callback(1, "ai:SOLUSDT:5")
check("дневной лимит", len(CALLS) == 2 and "лимит" in OUT[-1][0], OUT[-1][0])
m.AI = m.ai.Advisor("sk-test")
Reply.status_code = 429
m.handle_callback(1, "ai:BTCUSDT:5")
check("ошибка без ключа в тексте", "429" in OUT[-1][0] and "sk-test" not in OUT[-1][0])
Reply.status_code = 200
CALLS.clear()
os.environ.update(GEMINI_API_KEY="g-test", OPENAI_API_KEY="sk-test")
m.AI = m.ai.Advisor.from_env()
m.handle_callback(1, "ai:BTCUSDT:5")
url, body, head = CALLS[0]
check("Gemini в приоритете", "googleapis.com" in url and body["model"] == "gemini-3.5-flash-lite"
      and "max_completion_tokens" not in body and head["Authorization"] == "Bearer g-test", (url, body["model"]))
m.handle_callback(1, "ai:")
check("выбор пары", "ai:BTCUSDT:" in str(OUT[-1][1]))
sys.exit(1 if bad else 0)
