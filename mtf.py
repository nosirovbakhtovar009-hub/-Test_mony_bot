"""Картинка «все таймфреймы сразу»: по строке на таймфрейм. Только стандартная библиотека (холст из chart.py)."""
import chart

TFS = ("1", "5", "15", "30", "60", "240", "1440")
NAMES = {"1": "1M", "5": "5M", "15": "15M", "30": "30M", "60": "1H", "240": "4H", "1440": "1D"}
W, HEAD, ROW, FOOT = 800, 96, 78, 44
GRAY = (126, 133, 150)


def _color(v):
    return chart.UP if v > 0 else chart.DOWN if v < 0 else GRAY


def render(symbol, results):
    """results — {tf: результат analyze() или None, если по таймфрейму нет данных}. Возвращает PNG."""
    cv = chart.Canvas(W, HEAD + ROW * len(TFS) + FOOT, chart.BG)
    cv.text(16, 16, symbol, chart.TEXT, 4)
    for x, title in ((16, "TF"), (100, "SIGNAL"), (262, "VOTES"), (440, "ADX"), (520, "RSI"), (600, "PRICE 40 BARS")):
        cv.text(x, 66, title, chart.DIM, 2)
    for n, tf in enumerate(TFS):
        y = HEAD + n * ROW
        cv.rect(8, y, W - 8, y + 1, chart.GRID)
        cv.text(16, y + 28, NAMES[tf], chart.TEXT, 3)
        res = results.get(tf)
        if res is None:
            cv.text(100, y + 28, "NO DATA", GRAY, 3)
            continue
        word, side = {"BUY": ("BUY", 1), "SELL": ("SELL", -1)}.get(res["dir"], ("WAIT", 0))
        cv.rect(100, y + 16, 232, y + 58, _color(side) if side else chart.GRID)
        cv.text(166 - chart.text_width(word, 3) // 2, y + 27, word, (255, 255, 255), 3)
        for i, vote in enumerate(res["ev"]["votes"][:6]):        # шесть квадратов — шесть индикаторов
            cv.rect(262 + i * 26, y + 27, 262 + i * 26 + 20, y + 47, _color(vote[1]))
        for x, key in ((440, "adx"), (520, "rsi")):
            value = res["ind"][key][-1]
            cv.text(x, y + 28, "-" if value is None else f"{value:.0f}", chart.TEXT, 3)
        closes = res["cd"]["c"][-40:]
        lo, hi = min(closes), max(closes)
        pts = [(600 + i * 180 // max(len(closes) - 1, 1),
                y + 62 - int((c - lo) / ((hi - lo) or 1) * 48)) for i, c in enumerate(closes)]
        for a, b in zip(pts, pts[1:]):
            cv.line(*a, *b, _color(closes[-1] - closes[0]), (0, 0, W, cv.h), 2)
    y = HEAD + ROW * len(TFS)
    cv.rect(8, y, W - 8, y + 1, chart.GRID)
    cv.text(16, y + 14, "SQUARES: GREEN UP  RED DOWN  GRAY NEUTRAL", chart.DIM, 2)
    return cv.to_png()
