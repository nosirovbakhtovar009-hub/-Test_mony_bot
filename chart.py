"""График сигнала в виде PNG — без внешних библиотек (только стандартная библиотека Python).

Рисует последние свечи, EMA 9/21/50, полосы Боллинджера, цену входа, стоп и тейки (для крипты)
и момент экспирации (для Pocket Option). Подписи на картинке — латиницей и цифрами:
используется встроенный шрифт 5x7, поэтому ничего устанавливать не нужно.
"""

import struct
import zlib
from datetime import datetime, timedelta, timezone

W, H = 800, 520
PAD_L, PAD_T, PAD_B, PAD_R = 12, 46, 36, 186
PAD_T_PO, H_PO = 118, 560     # у картинки для Pocket Option сверху место под баннер ВВЕРХ/ВНИЗ
BARS = 60          # сколько последних свечей показывать

BG, GRID = (19, 23, 34), (36, 42, 56)
TEXT, DIM = (214, 217, 226), (126, 133, 150)
UP, DOWN = (38, 166, 154), (239, 83, 80)
ENTRY_COLOR = (230, 233, 240)
BAND = (84, 92, 112)
EMAS = (("ema9", "EMA9", (245, 197, 66)), ("ema21", "EMA21", (64, 196, 255)), ("ema50", "EMA50", (213, 106, 255)))

# Шрифт 5x7: символ, затем 7 строк по 5 точек ('#' — закрашено).
_GLYPHS = """
A .###. #...# #...# ##### #...# #...# #...#
B ####. #...# #...# ####. #...# #...# ####.
C .###. #...# #.... #.... #.... #...# .###.
D ####. #...# #...# #...# #...# #...# ####.
E ##### #.... #.... ####. #.... #.... #####
F ##### #.... #.... ####. #.... #.... #....
G .###. #...# #.... #.### #...# #...# .###.
H #...# #...# #...# ##### #...# #...# #...#
I .###. ..#.. ..#.. ..#.. ..#.. ..#.. .###.
J ..### ...#. ...#. ...#. ...#. #..#. .##..
K #...# #..#. #.#.. ##... #.#.. #..#. #...#
L #.... #.... #.... #.... #.... #.... #####
M #...# ##.## #.#.# #.#.# #...# #...# #...#
N #...# ##..# #.#.# #..## #...# #...# #...#
O .###. #...# #...# #...# #...# #...# .###.
P ####. #...# #...# ####. #.... #.... #....
Q .###. #...# #...# #...# #.#.# #..#. .##.#
R ####. #...# #...# ####. #.#.. #..#. #...#
S .#### #.... #.... .###. ....# ....# ####.
T ##### ..#.. ..#.. ..#.. ..#.. ..#.. ..#..
U #...# #...# #...# #...# #...# #...# .###.
V #...# #...# #...# #...# #...# .#.#. ..#..
W #...# #...# #...# #.#.# #.#.# ##.## #...#
X #...# #...# .#.#. ..#.. .#.#. #...# #...#
Y #...# #...# .#.#. ..#.. ..#.. ..#.. ..#..
Z ##### ....# ...#. ..#.. .#... #.... #####
0 .###. #...# #..## #.#.# ##..# #...# .###.
1 ..#.. .##.. ..#.. ..#.. ..#.. ..#.. .###.
2 .###. #...# ....# ...#. ..#.. .#... #####
3 .###. #...# ....# ..##. ....# #...# .###.
4 ...#. ..##. .#.#. #..#. ##### ...#. ...#.
5 ##### #.... ####. ....# ....# #...# .###.
6 ..##. .#... #.... ####. #...# #...# .###.
7 ##### ....# ...#. ..#.. .#... .#... .#...
8 .###. #...# #...# .###. #...# #...# .###.
9 .###. #...# #...# .#### ....# ...#. .##..
. ..... ..... ..... ..... ..... .##.. .##..
: ..... .##.. .##.. ..... .##.. .##.. .....
/ ....# ....# ...#. ..#.. .#... #.... #....
- ..... ..... ..... ##### ..... ..... .....
( ..#.. .#... #.... #.... #.... .#... ..#..
) ..#.. ...#. ....# ....# ....# ...#. ..#..
"""
FONT = {}
for _line in _GLYPHS.strip().splitlines():
    _ch, *_rows = _line.split()
    FONT[_ch] = _rows
FONT[" "] = ["....."] * 7


def text_width(s, scale):
    return max(0, len(s) * 6 * scale - scale)


class Canvas:
    """Картинка в памяти: строки пикселей RGB."""

    def __init__(self, w, h, bg):
        self.w, self.h = w, h
        self.rows = [bytearray(bytes(bg) * w) for _ in range(h)]

    def rect(self, x0, y0, x1, y1, c):
        """Заливка прямоугольника [x0, x1) × [y0, y1) с обрезкой по краям картинки."""
        x0, x1, y0, y1 = max(0, x0), min(self.w, x1), max(0, y0), min(self.h, y1)
        if x1 <= x0 or y1 <= y0:
            return
        seg = bytes(c) * (x1 - x0)
        for y in range(y0, y1):
            self.rows[y][x0 * 3:x1 * 3] = seg

    def line(self, x0, y0, x1, y1, c, clip, width=1):
        """Линия (Брезенхем) с толщиной по вертикали; рисуется только внутри clip = (x0, y0, x1, y1)."""
        cx0, cy0, cx1, cy1 = clip
        dx, dy = abs(x1 - x0), -abs(y1 - y0)
        sx, sy = (1 if x0 < x1 else -1), (1 if y0 < y1 else -1)
        err = dx + dy
        pix = bytes(c)
        while True:
            if cx0 <= x0 < cx1:
                for k in range(width):
                    y = y0 + k
                    if cy0 <= y < cy1:
                        self.rows[y][x0 * 3:x0 * 3 + 3] = pix
            if x0 == x1 and y0 == y1:
                break
            e2 = 2 * err
            if e2 >= dy:
                err += dy
                x0 += sx
            if e2 <= dx:
                err += dx
                y0 += sy

    def hdash(self, x0, x1, y, c, thick=2, on=9, off=6):
        x = x0
        while x < x1:
            self.rect(x, y, min(x + on, x1), y + thick, c)
            x += on + off

    def vdash(self, x, y0, y1, c, thick=2, on=9, off=6):
        y = y0
        while y < y1:
            self.rect(x, y, x + thick, min(y + on, y1), c)
            y += on + off

    def text(self, x, y, s, c, scale=3):
        """Выводит строку шрифтом 5x7; возвращает x после последнего символа."""
        for ch in s.upper():
            glyph = FONT.get(ch, FONT[" "])
            for ry, row in enumerate(glyph):
                rx = 0
                while rx < 5:
                    if row[rx] == "#":
                        end = rx
                        while end < 5 and row[end] == "#":
                            end += 1
                        self.rect(x + rx * scale, y + ry * scale, x + end * scale, y + (ry + 1) * scale, c)
                        rx = end
                    else:
                        rx += 1
            x += 6 * scale
        return x - scale

    def triangle(self, xc, y_top, size, up, c):
        for r in range(size):
            half = r if up else size - 1 - r
            self.rect(xc - half, y_top + r, xc + half + 1, y_top + r + 1, c)

    def to_png(self):
        raw = b"".join(b"\x00" + bytes(r) for r in self.rows)

        def chunk(kind, data):
            body = kind + data
            return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body) & 0xFFFFFFFF)

        return (b"\x89PNG\r\n\x1a\n"
                + chunk(b"IHDR", struct.pack(">IIBBBBB", self.w, self.h, 8, 2, 0, 0, 0))
                + chunk(b"IDAT", zlib.compress(raw, 6))
                + chunk(b"IEND", b""))


def _blend(c, a):
    return tuple(int(BG[i] * (1 - a) + c[i] * a) for i in range(3))


def render(res, fmt_price, tz_offset=5, expiry=3, levels=None, bars=BARS, mode="default"):
    """PNG-график для результата analyze().

    res      — словарь из analyze(): свечи cd, индикаторы ind, направление dir, оценка ev;
    fmt_price — функция форматирования цены;
    expiry   — экспирация Pocket Option в свечах (рисуется вертикальной линией при сигнале);
    levels   — {"sl", "tp1", "tp2"} для крипты или None;
    mode     — "default": график с уровнями Bybit; "po": график для Pocket Option — баннер ВВЕРХ/ВНИЗ,
               вход, окно сделки до экспирации и время закрытия, без стопа и тейков.
    """
    cd, ind = res["cd"], res["ind"]
    n = len(cd["c"])
    first = max(0, n - bars)
    m = n - first
    opens, highs, lows, closes = (cd[k][first:] for k in ("o", "h", "l", "c"))
    price = cd["last"]
    d = res["dir"]
    po = mode == "po" and d != "WAIT"
    if po:
        levels = None
    img_h = H_PO if po else H
    zone = timezone(timedelta(hours=tz_offset))
    extra = max(8, expiry + 2) if d != "WAIT" else 8
    slots = m + extra

    x0, x1, y0, y1 = PAD_L, W - PAD_R, (PAD_T_PO if po else PAD_T), img_h - PAD_B
    clip = (x0, y0, x1, y1)
    sw = (x1 - x0) / slots

    def cx(j):                       # центр свечи j
        return int(x0 + sw * (j + 0.5))

    values = highs + lows + [price] + ([levels["sl"], levels["tp2"]] if levels else [])
    lo, hi = min(values), max(values)
    if hi - lo < 1e-12:
        lo, hi = lo * 0.999, hi * 1.001 + 1e-9
    pad = (hi - lo) * 0.07
    lo, hi = lo - pad, hi + pad

    def Y(p):
        return int(round(y0 + (hi - p) / (hi - lo) * (y1 - y0)))

    def price_str(p):
        return fmt_price(p).replace(" ", "")

    tags = [("ENTRY" if d != "WAIT" else "NOW", price, ENTRY_COLOR)]
    if levels:
        tags += [("SL", levels["sl"], DOWN), ("TP1", levels["tp1"], UP), ("TP2", levels["tp2"], UP)]

    cv = Canvas(W, img_h, BG)

    # Зоны прибыли и убытка (как «позиция» в торговых терминалах)
    if levels:
        zx = int(x0 + sw * (m - 1))
        e = Y(price)
        cv.rect(zx, min(e, Y(levels["tp2"])), x1, max(e, Y(levels["tp2"])), _blend(UP, 0.16))
        cv.rect(zx, min(e, Y(levels["sl"])), x1, max(e, Y(levels["sl"])), _blend(DOWN, 0.16))

    # Окно сделки Pocket Option: от входа до экспирации, подкрашено в цвет направления
    if po:
        wx0, wx1 = int(x0 + sw * m), int(x0 + sw * (m + expiry))
        cv.rect(wx0, y0, wx1, y1, _blend(UP if d == "BUY" else DOWN, 0.13))

    # Сетка и подписи цен справа (те, что не мешают меткам уровней)
    tag_ys = [Y(p) for _, p, _ in tags]
    for k in range(1, 6):
        p = lo + (hi - lo) * k / 6
        y = Y(p)
        cv.rect(x0, y, x1, y + 1, GRID)
        if all(abs(y - ty) > 30 for ty in tag_ys):
            cv.text(x1 + 12, y - 10, price_str(p), DIM)

    # Подписи времени внизу: на «круглых» отметках (час, 15 минут и т.п.), не чаще раза в ~100 пикселей
    tf_min = int(res["tf"])
    step = next((s for s in (5, 10, 15, 30, 60, 120, 240, 720, 1440)
                 if s % tf_min == 0 and s // tf_min * sw >= 100), 1440)
    for j in range(m):
        ts = cd["t"][first + j]
        if (ts + tz_offset * 3600) // 60 % step:
            continue
        label = datetime.fromtimestamp(ts, zone).strftime("%H:%M")
        lx = cx(j) - text_width(label, 3) // 2
        if lx >= 0 and lx + text_width(label, 3) <= W:
            cv.rect(cx(j), y1, cx(j) + 1, y1 + 5, GRID)
            cv.text(lx, y1 + 9, label, DIM)

    def series(vals, color, width):
        pts = [(cx(i), Y(v)) for i, v in enumerate(vals[first:]) if v is not None]
        for a, b in zip(pts, pts[1:]):
            cv.line(a[0], a[1], b[0], b[1], color, clip, width)

    series(ind["bb_up"], BAND, 1)
    series(ind["bb_lo"], BAND, 1)

    # Свечи
    bw = max(3, int(sw * 0.7))
    for i in range(m):
        o, hh, ll, c = opens[i], highs[i], lows[i], closes[i]
        col = UP if c >= o else DOWN
        xc = cx(i)
        top, bot = Y(max(o, c)), Y(min(o, c))
        if bot - top < 2:
            bot = top + 2
        cv.rect(xc, Y(hh), xc + 1, Y(ll) + 1, col)
        left = xc - bw // 2
        cv.rect(left, top, left + bw, bot, col)

    for key, _, color in EMAS:
        series(ind[key], color, 2)

    # Уровни: вход, стоп, тейки
    for label, p, color in tags:
        y = Y(p)
        cv.hdash(x0, x1, y, color)
        cv.text(x1 - text_width(label, 2) - 6, y - 17, label, color, 2)

    # Экспирация Pocket Option
    if d != "WAIT":
        ex = int(x0 + sw * (m + expiry))
        if ex < x1:
            cv.vdash(ex, y0, y1, DIM)
            cv.text(ex - text_width("EXP", 2) - 6, y0 + 4, "EXP", DIM, 2)

    # Стрелка сигнала на последней свече
    if d != "WAIT" and not po:
        xc = cx(m - 1)
        if d == "BUY":
            cv.triangle(xc, Y(lows[-1]) + 8, 9, True, UP)
        else:
            cv.triangle(xc, Y(highs[-1]) - 17, 9, False, DOWN)

    # Метки цен справа
    for label, p, color in tags:
        y = Y(p)
        cv.rect(x1 + 6, y - 15, W - 6, y + 15, color)
        cv.text(x1 + 12, y - 10, price_str(p), BG)

    # Заголовок
    tf = res["tf"]
    title = f"{res['symbol']} {'1H' if tf == '60' else tf + 'M'}"
    x = cv.text(PAD_L, 12, title, TEXT) + 24
    if d == "WAIT":
        cv.text(x, 12, "WAIT", DIM)
    else:
        word = ("UP" if d == "BUY" else "DOWN") if po else d
        cv.text(x, 12, f"{word} {abs(res['ev']['score'])}/6", UP if d == "BUY" else DOWN)
    legend_w = sum(text_width(name, 3) for _, name, _ in EMAS) + 18 * (len(EMAS) - 1)
    lx = W - PAD_L - legend_w
    for _, name, color in EMAS:
        lx = cv.text(lx, 12, name, color) + 18

    if po:
        up = d == "BUY"
        col = UP if up else DOWN

        # Стрелка внутри окна сделки: от цены входа в сторону сигнала
        xm, y_start = (wx0 + wx1) // 2, Y(price)
        room = (y_start - y0 - 24) if up else (y1 - 24 - y_start)
        length = min(90, room)
        if length >= 30:
            if up:
                cv.rect(xm - 3, y_start - length + 14, xm + 4, y_start, col)
                cv.triangle(xm, y_start - length, 14, True, col)
            else:
                cv.rect(xm - 3, y_start, xm + 4, y_start + length - 14, col)
                cv.triangle(xm, y_start + length - 14, 14, False, col)

        # Баннер вверху: направление, вход и время закрытия сделки
        cv.rect(PAD_L, 50, PAD_L + 232, 108, col)
        ax, ay = PAD_L + 34, 64
        if up:
            cv.triangle(ax, ay, 16, True, BG)
            cv.rect(ax - 5, ay + 16, ax + 6, ay + 30, BG)
        else:
            cv.rect(ax - 5, ay, ax + 6, ay + 14, BG)
            cv.triangle(ax, ay + 14, 16, False, BG)
        cv.text(PAD_L + 66, 57, "UP" if up else "DOWN", BG, 6)
        closed = res.get("closed_at") or cd["t"][-1] + int(res["tf"]) * 60
        minutes = int(res["tf"]) * expiry
        clock = datetime.fromtimestamp(closed + minutes * 60, zone).strftime("%H:%M")
        cv.text(PAD_L + 252, 52, f"ENTRY {price_str(price)}", TEXT)
        cv.text(PAD_L + 252, 82, f"EXPIRY {clock} ({minutes} MIN)", TEXT)

    return cv.to_png()
