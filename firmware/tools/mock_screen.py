"""Pixel-accurate PC mock-ups of every WEBNOTE screen.

Usage:  python mock_screen.py [out_dir]          (default: ../art/screens)

It reproduces what the firmware draws, not an approximation:
- the same fonts, read from the Adafruit GFX library's font files (FreeSans9pt7b,
  FreeSansBold9pt7b, FreeSansBold18pt7b and the built-in 6x8 font in glcdfont.c);
- the same line, circle, triangle and text routines as Adafruit_GFX (ported below);
- each screen ported line by line from src/main.cpp (drawScreen, drawWeek, drawHabits,
  drawClock, drawNight, drawSleepScreen). Keep them in step when the firmware changes.

Sample data is made up. Where the owner's own pictures go (free-day and sleep screens), a
placeholder box is drawn; the pictures themselves are never rendered here.

Output: one PNG per screen at 2x (with a grey border), plus all_screens.png, a labelled sheet.
"""
import calendar
import math
import os
import re
import sys
from datetime import datetime, timedelta

from PIL import Image, ImageDraw

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(HERE, "..", "src")
BAR_H = 26
BLACK, WHITE = 0, 1
NIGHT_END_H = 7


# ---------------------------------------------------------------- fonts
def _gfx_dir():
    for base in (os.environ.get("GFX_LIB", ""),
                 os.path.expanduser(r"~\OneDrive\Documents\Arduino\libraries\Adafruit_GFX_Library\src"),
                 os.path.expanduser(r"~\Documents\Arduino\libraries\Adafruit_GFX_Library\src")):
        if base and os.path.exists(os.path.join(base, "glcdfont.c")):
            return base
    sys.exit("Adafruit GFX library not found; set GFX_LIB to its src folder")


def _numbers(text):
    return [int(v, 0) for v in re.findall(r"0x[0-9A-Fa-f]+|-?\d+", text)]


class GfxFont:
    def __init__(self, name):
        text = open(os.path.join(_gfx_dir(), "Fonts", name + ".h"), encoding="utf-8").read()
        text = re.sub(r"//[^\n]*", "", text)  # comments hold sample digits
        self.bitmap = _numbers(re.search(r"Bitmaps\[\]\s*PROGMEM\s*=\s*\{(.*?)\};", text, re.S).group(1))
        g = _numbers(re.search(r"Glyphs\[\]\s*PROGMEM\s*=\s*\{(.*?)\};", text, re.S).group(1))
        self.glyphs = [g[i:i + 6] for i in range(0, len(g), 6)]  # offset, w, h, xAdvance, xOffset, yOffset
        tail = re.search(r"GFXfont\s+\w+\s+PROGMEM\s*=\s*\{(.*?)\};", text, re.S).group(1)
        self.first, self.last, self.y_advance = _numbers(tail.split(",", 2)[2])[-3:]


def _classic_font():
    text = open(os.path.join(_gfx_dir(), "glcdfont.c"), encoding="utf-8").read()
    text = re.sub(r"//[^\n]*|/\*.*?\*/", "", text, flags=re.S)
    return _numbers(re.search(r"font\[\]\s*PROGMEM\s*=\s*\{(.*?)\};", text, re.S).group(1))


SANS9, SANS_B9, SANS_B18 = GfxFont("FreeSans9pt7b"), GfxFont("FreeSansBold9pt7b"), GfxFont("FreeSansBold18pt7b")
CLASSIC = _classic_font()


# ---------------------------------------------------------------- Adafruit_GFX, ported
class Gfx:
    W = H = 200

    def __init__(self):
        self.px = [[WHITE] * 200 for _ in range(200)]
        self.font = None
        self.color = BLACK
        self.cx = self.cy = 0

    def pixel(self, x, y, c):
        if 0 <= x < 200 and 0 <= y < 200:
            self.px[y][x] = c

    def hline(self, x, y, w, c):
        for i in range(w):
            self.pixel(x + i, y, c)

    def vline(self, x, y, h, c):
        for i in range(h):
            self.pixel(x, y + i, c)

    def fill_rect(self, x, y, w, h, c):
        for j in range(h):
            self.hline(x, y + j, w, c)

    def fill_screen(self, c):
        self.fill_rect(0, 0, 200, 200, c)

    def rect(self, x, y, w, h, c):
        self.hline(x, y, w, c)
        self.hline(x, y + h - 1, w, c)
        self.vline(x, y, h, c)
        self.vline(x + w - 1, y, h, c)

    def line(self, x0, y0, x1, y1, c):
        if x0 == x1:
            y0, y1 = min(y0, y1), max(y0, y1)
            return self.vline(x0, y0, y1 - y0 + 1, c)
        if y0 == y1:
            x0, x1 = min(x0, x1), max(x0, x1)
            return self.hline(x0, y0, x1 - x0 + 1, c)
        steep = abs(y1 - y0) > abs(x1 - x0)
        if steep:
            x0, y0, x1, y1 = y0, x0, y1, x1
        if x0 > x1:
            x0, x1, y0, y1 = x1, x0, y1, y0
        dx, dy = x1 - x0, abs(y1 - y0)
        err = dx // 2
        ystep = 1 if y0 < y1 else -1
        while x0 <= x1:
            self.pixel(y0, x0, c) if steep else self.pixel(x0, y0, c)
            err -= dy
            if err < 0:
                y0 += ystep
                err += dx
            x0 += 1

    def fill_circle(self, x0, y0, r, c):
        self.vline(x0, y0 - r, 2 * r + 1, c)
        f, ddx, ddy, x, y = 1 - r, 1, -2 * r, 0, r
        px, py = x, y
        while x < y:
            if f >= 0:
                y -= 1
                ddy += 2
                f += ddy
            x += 1
            ddx += 2
            f += ddx
            if x < y + 1:
                self.vline(x0 + x, y0 - y, 2 * y + 1, c)
                self.vline(x0 - x, y0 - y, 2 * y + 1, c)
            if y != py:
                self.vline(x0 + py, y0 - px, 2 * px + 1, c)
                self.vline(x0 - py, y0 - px, 2 * px + 1, c)
                py = y
            px = x

    def fill_triangle(self, x0, y0, x1, y1, x2, y2, c):
        if y0 > y1:
            x0, y0, x1, y1 = x1, y1, x0, y0
        if y1 > y2:
            x1, y1, x2, y2 = x2, y2, x1, y1
        if y0 > y1:
            x0, y0, x1, y1 = x1, y1, x0, y0
        if y0 == y2:
            a, b = min(x0, x1, x2), max(x0, x1, x2)
            return self.hline(a, y0, b - a + 1, c)
        div = lambda n, d: int(n / d)  # C integer division truncates toward zero
        dx01, dy01, dx02, dy02, dx12, dy12 = x1 - x0, y1 - y0, x2 - x0, y2 - y0, x2 - x1, y2 - y1
        sa = sb = 0
        last = y1 if y1 == y2 else y1 - 1
        y = y0
        while y <= last:
            a, b = x0 + div(sa, dy01), x0 + div(sb, dy02)
            sa += dx01
            sb += dx02
            a, b = min(a, b), max(a, b)
            self.hline(a, y, b - a + 1, c)
            y += 1
        sa, sb = dx12 * (y - y1), dx02 * (y - y0)
        while y <= y2:
            a, b = x1 + div(sa, dy12), x0 + div(sb, dy02)
            sa += dx12
            sb += dx02
            a, b = min(a, b), max(a, b)
            self.hline(a, y, b - a + 1, c)
            y += 1

    def bitmap(self, x, y, data, w, h, c):
        bw = (w + 7) // 8
        for j in range(h):
            for i in range(w):
                if data[j * bw + i // 8] & (0x80 >> (i & 7)):
                    self.pixel(x + i, y + j, c)

    # --- text
    def set_font(self, font):
        self.font = font

    def set_cursor(self, x, y):
        self.cx, self.cy = x, y

    def _char_classic(self, x, y, ch):
        code = ord(ch)
        if code >= 176:
            code += 1
        for i in range(5):
            bits = CLASSIC[code * 5 + i]
            for j in range(8):
                if bits & (1 << j):
                    self.pixel(x + i, y + j, self.color)

    def _char_gfx(self, x, y, ch):
        f = self.font
        off, w, h, _, xo, yo = f.glyphs[ord(ch) - f.first]
        bit = bits = 0
        for yy in range(h):
            for xx in range(w):
                if not bit & 7:
                    bits = f.bitmap[off]
                    off += 1
                if bits & 0x80:
                    self.pixel(x + xo + xx, y + yo + yy, self.color)
                bits = (bits << 1) & 0xFF
                bit += 1

    def print(self, text):
        for ch in str(text):
            c = ord(ch)
            if self.font is None:
                if self.cx + 6 > self.W:  # wrap
                    self.cx, self.cy = 0, self.cy + 8
                self._char_classic(self.cx, self.cy, ch)
                self.cx += 6
            elif self.font.first <= c <= self.font.last:
                _, w, h, xa, xo, _ = self.font.glyphs[c - self.font.first]
                if w and h:
                    if self.cx + xo + w > self.W:
                        self.cx, self.cy = 0, self.cy + self.font.y_advance
                    self._char_gfx(self.cx, self.cy, ch)
                self.cx += xa

    def text_bounds(self, text, x, y):
        minx = miny = 0x7FFF
        maxx = maxy = -1
        for ch in str(text):
            c = ord(ch)
            if self.font is None:
                if x + 6 > self.W:
                    x, y = 0, y + 8
                minx, miny, maxx, maxy = min(minx, x), min(miny, y), max(maxx, x + 5), max(maxy, y + 7)
                x += 6
            elif self.font.first <= c <= self.font.last:
                _, w, h, xa, xo, yo = self.font.glyphs[c - self.font.first]
                if x + xo + w > self.W:
                    x, y = 0, y + self.font.y_advance
                x1, y1 = x + xo, y + yo
                minx, miny, maxx, maxy = min(minx, x1), min(miny, y1), max(maxx, x1 + w - 1), max(maxy, y1 + h - 1)
                x += xa
        bx, by, bw, bh = x, y, 0, 0
        if maxx >= minx:
            bx, bw = minx, maxx - minx + 1
        if maxy >= miny:
            by, bh = miny, maxy - miny + 1
        return bx, by, bw, bh


# ---------------------------------------------------------------- main.cpp, ported
class Screen(Gfx):
    def __init__(self):
        super().__init__()
        self.web_bar = BAR_H
        self.strike = False
        self.measure = False

    # helpers from main.cpp
    def print_line(self, line, x, y):
        if self.measure:
            return
        self.set_cursor(x, y)
        self.print(line)
        if self.strike:
            _, _, bw, _ = self.text_bounds(line, x, y)
            self.hline(x, y - 4, bw + 2, BLACK)

    def draw_wrapped(self, text, x, y, max_w, line_h, max_lines):
        line, lines, start, line_start = "", 0, 0, 0
        while start <= len(text) and lines < max_lines and y < 200:
            if lines == max_lines - 1:  # last line allowed: the rest, cut with "..." if too long
                rest = text[line_start:].strip()
                _, _, bw, _ = self.text_bounds(rest, 0, 0)
                if bw > max_w:
                    _, _, ew, _ = self.text_bounds("...", 0, 0)
                    rest = self.fit_text(rest, max_w - ew).strip() + "..."
                if rest:
                    self.print_line(rest, x, y)
                    y += line_h
                return y
            space = text.find(" ", start)
            if space < 0:
                space = len(text)
            word = text[start:space]
            trial = line + " " + word if line else word
            _, _, bw, _ = self.text_bounds(trial, 0, 0)
            if bw > max_w and line:
                self.print_line(line, x, y)
                y += line_h
                lines += 1
                line = word
                line_start = start
            else:
                line = trial
            start = space + 1
        if line and lines < max_lines and y < 200:
            self.print_line(line, x, y)
            y += line_h
        return y

    def web_line(self, x0, y0, x1, y1):
        dx, dy = abs(x1 - x0), -abs(y1 - y0)
        sx, sy = (1 if x0 < x1 else -1), (1 if y0 < y1 else -1)
        err = dx + dy
        while True:
            if 0 <= x0 < 200 and 0 <= y0 < 200:
                self.px[y0][x0] = WHITE if y0 < self.web_bar else BLACK
            if x0 == x1 and y0 == y1:
                break
            e2 = 2 * err
            if e2 >= dy:
                err += dy
                x0 += sx
            if e2 <= dx:
                err += dx
                y0 += sy

    def draw_web(self, cx, cy, r, a0, a1, spokes, rings):
        def pt(rad, a):
            # lroundf of float maths, as on the device
            return (int(math.floor(cx + rad * math.cos(math.radians(a)) + 0.5)),
                    int(math.floor(cy + rad * math.sin(math.radians(a)) + 0.5)))
        step = (a1 - a0) / (spokes - 1)
        for i in range(spokes):
            self.web_line(cx, cy, *pt(r, a0 + step * i))
        for k in range(1, rings + 1):
            rk = r * k / rings
            for i in range(spokes - 1):
                a = a0 + step * i
                mx, my = pt(rk * 0.92, a + step / 2)
                self.web_line(*pt(rk, a), mx, my)
                self.web_line(mx, my, *pt(rk, a + step))

    LEGS = [(5, -4, 7, -8), (6, -1, 9, -3), (6, 2, 9, 5), (5, 5, 6, 9)]

    def draw_spider(self, x, y, s, c):
        for l0, l1, l2, l3 in self.LEGS:
            for side in (-1, 1):
                self.line(x, y, x + side * l0 * s, y + l1 * s, c)
                self.line(x + side * l0 * s, y + l1 * s, x + side * l2 * s, y + l3 * s, c)
        self.fill_circle(x, y - s, 3 * s, c)
        self.fill_circle(x, y + 3 * s, 2 * s, c)

    def fit_text(self, s, max_w):
        while True:
            _, _, bw, _ = self.text_bounds(s, 0, 0)
            if bw <= max_w or len(s) < 2:
                return s
            s = s[:-1]

    def print_at(self, text, cx, right, y):
        bx, _, bw, _ = self.text_bounds(text, 0, 0)
        self.set_cursor((right - bw if right >= 0 else cx - bw // 2) - bx, y)
        self.print(text)

    def print_centred(self, text, y):
        bx, _, bw, _ = self.text_bounds(text, 0, 0)
        self.set_cursor((200 - bw) // 2 - bx, y)
        self.print(text)

    # screens
    def page_todos(self, body, items):
        """Port of pageTodos: the index of each page's first item, then len(items)."""
        self.set_font(SANS9)
        self.measure = True
        top = 50
        if body:
            top = self.draw_wrapped(body, 6, top, 172, 19, 2) + 4
        starts, y = [], 197
        for n, item in enumerate(items):
            lines = (self.draw_wrapped(item, 18, 0, 178, 19, 4) + 18) // 19
            if y + (lines - 1) * 19 > 196:
                starts.append(n)
                y = top
            y += lines * 19 + 3
        self.measure = False
        return (starts or [0]) + [len(items)]

    def draw_todos(self, items, page, battery=-1, done=(), sel=-1):
        """The to-do screen as drawCached draws it: one page, "n/m" in the title."""
        starts = self.page_todos("", items)
        pages = len(starts) - 1
        if sel >= 0:
            page = max(p for p in range(pages) if starts[p] <= sel)
        title = "To-dos" + (f" {page + 1}/{pages}" if pages > 1 else "")
        self.draw_screen(title, "", items, battery, done, sel, first=starts[page], end=starts[page + 1], item_lines=4)

    def draw_screen(self, title, body, items, battery=-1, done=(), sel=-1, first=0, end=1000, item_lines=2):
        self.fill_screen(WHITE)
        self.fill_rect(0, 0, 200, BAR_H, BLACK)
        self.draw_spider(13, 12, 1, WHITE)
        self.set_font(SANS_B9)
        self.color = WHITE
        self.set_cursor(28, 18)
        self.print(title)
        if battery >= 0:
            b = f"{battery}%"
            self.set_font(None)
            self.set_cursor(152 - 6 * len(b), 9)
            self.print(b)
        self.draw_web(199, 0, 44, 90, 180, 5, 4)
        self.color = BLACK
        self.set_font(SANS9)
        y = 50
        if body:
            y = self.draw_wrapped(body, 6, y, 172, 19, 2 if items else 8) + 4
        for idx, item in enumerate(items):
            if idx < first:
                continue
            if idx >= end or y > 196:
                break
            is_done, selected = idx in done, idx == sel
            y0 = y
            if selected:
                self.fill_triangle(3, y - 12, 3, y, 13, y - 6, BLACK)
            elif is_done:
                for k in range(2):
                    self.line(3, y - 6 + k, 6, y - 3 + k, BLACK)
                    self.line(6, y - 3 + k, 13, y - 11 + k, BLACK)
            else:
                self.fill_triangle(4, y - 6, 8, y - 10, 12, y - 6, BLACK)
                self.fill_triangle(4, y - 6, 8, y - 2, 12, y - 6, BLACK)
            self.strike = is_done
            y = self.draw_wrapped(item, 18, y, 178, 19, item_lines)
            self.strike = False
            if selected:
                self.rect(0, y0 - 15, 200, y - y0 + 1, BLACK)
            y += 3
        if not items and y < 100:
            self.draw_web(0, 199, 96, 270, 360, 6, 5)
            self.line(150, BAR_H, 150, 108, BLACK)
            self.draw_spider(150, 114, 2, BLACK)

    def title_bar(self, title, note):
        self.fill_rect(0, 0, 200, BAR_H, BLACK)
        self.draw_spider(13, 12, 1, WHITE)
        self.set_font(SANS_B9)
        self.color = WHITE
        self.set_cursor(28, 18)
        self.print(title)
        self.set_font(None)
        self.set_cursor(166 - 6 * len(note), 9)
        self.print(note)
        self.draw_web(199, 0, 26, 90, 180, 4, 3)

    def draw_habits(self, doc, page, battery):
        h = doc["habits"][page]
        first, dim, today = doc["first"], doc["dim"], doc["today"]
        done = {d for d in h["d"] if 1 <= d <= 31}
        name, month = h["n"], doc["month"]
        self.set_font(SANS_B9)
        own_line = 28 + self.text_bounds(f"{name}  {month}", 0, 0)[2] > 140
        top = 20 if own_line else 0
        rows = (first + dim + 6) // 7
        pitch = min(23, (180 - 41 - top - 20) // max(1, rows - 1))
        sq = min(20, pitch - 3)
        self.fill_screen(WHITE)
        self.title_bar(month if own_line else f"{name}  {month}", f"{battery}%")
        self.color = BLACK
        if own_line:
            self.set_font(SANS9)
            bx, _, bw, _ = self.text_bounds(name, 0, 0)
            self.set_cursor(max(2, (200 - bw) // 2 - bx), 44)
            self.print(name)
        self.set_font(None)
        for k in range(7):
            self.set_cursor(9 + 26 * k + 7, 30 + top)
            self.print("MTWTFSS"[k])
        for d in range(1, dim + 1):
            cell = first + d - 1
            x, y = 9 + 26 * (cell % 7) + (20 - sq) // 2, 41 + top + pitch * (cell // 7)
            if d in done:
                self.fill_rect(x, y, sq, sq, BLACK)
            elif d <= today:
                self.rect(x, y, sq, sq, BLACK)
            else:
                self.fill_rect(x + sq // 2 - 1, y + sq // 2 - 1, 2, 2, BLACK)
            if d == today:
                self.rect(x - 3, y - 3, sq + 6, sq + 6, BLACK)
                self.rect(x - 2, y - 2, sq + 4, sq + 4, BLACK)
                if d in done:
                    self.rect(x - 1, y - 1, sq + 2, sq + 2, WHITE)
        self.set_cursor(4, 189)
        self.print(f"{len(done)} of {today} days")
        self.set_cursor(102, 189)
        self.print(f"streak {h['s']}d")
        n = min(4, len(doc["habits"]))
        if n > 1:
            self.set_cursor(178, 189)
            self.print(f"{page + 1}/{n}")

    def draw_week(self, doc):
        self.fill_screen(WHITE)
        self.title_bar(doc.get("title", "This week"), doc.get("range", ""))
        for k, d in enumerate(doc["days"][:7]):
            top = 28 + 24 * k
            ink = WHITE if k == 0 else BLACK
            if k == 0:
                self.fill_rect(0, top, 200, 24, BLACK)
            elif k > 1:
                self.hline(4, top, 192, BLACK)
            self.color = ink
            extra = f"+{d['n']}" if d["n"] > 0 else ""
            self.set_font(None)
            self.set_cursor(197 - 6 * len(extra), top + 9)
            self.print(extra)
            self.set_font(SANS_B9)
            self.set_cursor(4, top + 17)
            self.print(d["d"])
            self.set_font(SANS9)
            self.set_cursor(44, top + 17)
            self.print(self.fit_text(d["s"], 150 - 6 * len(extra)))

    def draw_clock(self, now, events, battery, free_day_image=None, hotspot=False):
        """events: list of (start, end, title) datetimes, like nextEv[]."""
        h12 = now.hour % 12 or 12
        hm = f"{h12}:{now.minute:02d}"
        day = now.strftime("%a %b ") + str(now.day)
        date = f"{day}  {battery}%" + (" H" if hotspot else "")
        f = next((i for i, e in enumerate(events) if e[0] <= now < e[1]), None)
        if f is None:
            f = next((i for i, e in enumerate(events) if e[0] > now), None)
        running = f is not None and events[f][0] <= now
        free_day = not running and (f is None or events[f][0].date() != now.date())

        def clock(t):
            return f"{t.hour % 12 or 12}:{t.minute:02d}"

        def span(ev):
            if ev[0].date() != now.date():
                return f"{ev[0].strftime('%a')} {clock(ev[0])}"
            return f"{clock(ev[0])} - {clock(ev[1])}"

        def mins(m):
            return f"{m} min" if m < 60 else f"{m // 60}h {m % 60:02d}m"

        head = sp = ""
        if f is not None:
            target = events[f][1] if running else events[f][0]
            d = mins(int(((target - now).total_seconds() + 59) // 60))
            head = f"Now - {d} left" if running else f"Next - in {d}"
            sp = span(events[f])
        spider_y = 16 + now.minute * 18 // 59
        self.fill_screen(WHITE)
        if free_day and free_day_image is not None:
            img, w, h = free_day_image
            self.web_bar = 0
            self.draw_web(199, 0, 62, 90, 180, 6, 5)
            self.web_bar = BAR_H
            if img is None:  # placeholder where the owner's picture goes
                x0 = 200 - w
                for k in range(-h, w, 8):
                    self.line(x0 + max(k, 0), max(-k, 0), x0 + min(k + h, w - 1), min(h - 1, w - 1 - k), BLACK)
                self.fill_rect(x0 + 18, 88, w - 30, 24, WHITE)
                self.rect(x0 + 18, 88, w - 30, 24, BLACK)
                self.set_font(None)
                self.color = BLACK
                self.set_cursor(x0 + 24, 92)
                self.print("your picture")
                self.set_cursor(x0 + 24, 102)
                self.print(f"{w} x {h}")
            else:
                self.bitmap(200 - w, 0, img, w, h, BLACK)
            self.color = BLACK
            self.set_font(SANS_B18)
            bx, by, bw, bh = self.text_bounds(hm, 0, 0)
            self.set_cursor(2 - bx, 34)
            self.print(hm)
            self.set_font(None)
            self.set_cursor(2 + bw + 4, 12)
            self.print("AM" if now.hour < 12 else "PM")
            self.set_cursor(3, 62)
            self.print(f"{battery}%" + (" H" if hotspot else ""))
            self.set_font(SANS9)
            self.set_cursor(2, 54)
            self.print(day)
            self.set_font(SANS_B9)
            self.set_cursor(2, 150)
            self.print("Free day")
            if f is not None:
                self.set_font(SANS9)
                self.set_cursor(2, 172)
                self.print(sp)
                self.set_cursor(2, 191)
                self.print(self.fit_text(events[f][2], 100))
            return
        self.web_bar = 0
        self.draw_web(0, 0, 40, 0, 90, 5, 4)
        self.web_bar = BAR_H
        self.line(180, 0, 180, spider_y - 4, BLACK)
        self.draw_spider(180, spider_y, 2, BLACK)
        self.color = BLACK
        self.set_font(SANS_B18)
        bx, by, bw, bh = self.text_bounds(hm, 0, 0)
        time_x = 92 - bw // 2 - bx
        self.set_cursor(time_x, 36)
        self.print(hm)
        self.set_font(None)
        self.set_cursor(time_x + bx + bw + 4, 12)
        self.print("AM" if now.hour < 12 else "PM")
        self.set_font(SANS9)
        self.print_at(date, 92, -1, 56)
        self.rect(4, 62, 192, 70, BLACK)
        self.rect(5, 63, 190, 68, BLACK)
        if f is None:
            self.print_at("Nothing scheduled", 100, -1, 102)
        else:
            self.set_cursor(12, 79)
            self.print(head)
            self.set_font(SANS_B9)
            self.set_cursor(12, 97)
            self.print(self.fit_text(events[f][2], 176))
            self.set_font(SANS9)
            self.set_cursor(12, 114)
            self.print(sp)
            if running:
                length = (events[f][1] - events[f][0]).total_seconds()
                done = int((now - events[f][0]).total_seconds() * 174 // length) if length > 0 else 0
                self.rect(12, 120, 176, 6, BLACK)
                self.fill_rect(13, 121, max(0, min(done, 174)), 4, BLACK)
        row = 0
        for i, ev in enumerate(events):
            if f is None or row >= 3:
                break
            if i == f or ev[1] <= now or ev[0] < events[f][0]:
                continue
            y = 149 + row * 21
            when = span(ev)
            self.set_font(SANS9)
            _, _, bw, _ = self.text_bounds(when, 0, 0)
            self.print_at(when, 0, 196, y)
            self.set_font(SANS_B9)
            self.set_cursor(4, y)
            self.print(self.fit_text(ev[2], 196 - bw - 4 - 8))
            if row:
                self.hline(4, y - 15, 192, BLACK)
            row += 1

    def draw_night(self, now):
        date = now.strftime("%a %b ") + str(now.day)
        back = f"Clock is back at {NIGHT_END_H % 12 or 12} {'AM' if NIGHT_END_H % 24 < 12 else 'PM'}"
        self.fill_screen(WHITE)
        self.web_bar = 0
        self.draw_web(199, 0, 64, 90, 180, 6, 5)
        self.web_bar = BAR_H
        self.line(48, 0, 48, 66, BLACK)
        self.draw_spider(48, 70, 2, BLACK)
        self.color = BLACK
        self.set_font(SANS_B9)
        for ch, x, y in (("z", 74, 66), ("Z", 84, 50), ("Z", 96, 32)):
            self.set_cursor(x, y)
            self.print(ch)
        self.print_centred("Night mode", 118)
        self.set_font(SANS9)
        self.print_centred(back, 140)
        self.print_centred("BOOT shows the time", 160)
        self.fill_rect(0, 170, 200, 30, BLACK)
        self.color = WHITE
        self.set_font(SANS_B9)
        self.print_centred(date, 190)

    def draw_sleep(self, sleep_image=None):
        self.fill_screen(WHITE)
        if sleep_image is not None:
            self.bitmap(0, 0, sleep_image, 200, 200, BLACK)
            return
        self.web_bar = 0
        self.draw_web(0, 0, 150, 0, 90, 6, 6)
        self.web_bar = BAR_H
        self.fill_rect(131, 0, 3, 78, WHITE)
        self.line(132, 0, 132, 78, BLACK)
        self.draw_spider(132, 88, 3, BLACK)
        self.color = BLACK
        self.set_font(SANS_B9)
        for ch, x, y in (("z", 162, 62), ("Z", 172, 46), ("Z", 184, 28)):
            self.set_cursor(x, y)
            self.print(ch)

    def image(self):
        im = Image.new("L", (200, 200))
        im.putdata([255 if v else 0 for row in self.px for v in row])
        return im


# ---------------------------------------------------------------- sample screens
def _header_bitmap(name):
    path = os.path.join(SRC, name)
    if not os.path.exists(path):
        return None
    text = re.sub(r"//[^\n]*", "", open(path, encoding="utf-8").read())
    return _numbers(re.search(r"PROGMEM\s*=\s*\{(.*?)\};", text, re.S).group(1))


def screens():
    now = datetime(2026, 12, 4, 10, 32)  # a Friday morning
    at = lambda d, h, m: datetime(2026, 12, 4, h, m) + timedelta(days=d)
    busy = [(at(0, 10, 0), at(0, 11, 0), "Design review"), (at(0, 12, 30), at(0, 13, 15), "Lunch with Sam"),
            (at(0, 15, 0), at(0, 16, 0), "Club board meeting"), (at(1, 9, 0), at(1, 10, 0), "Gym")]
    out = []

    def add(name, label, draw, personal=False):
        s = Screen()
        draw(s)
        out.append((name, label, s.image(), personal))

    add("home_now", "Home: event on now", lambda s: s.draw_clock(now, busy, 82))
    add("home_next", "Home: next event", lambda s: s.draw_clock(now, busy[1:], 82))
    free = [(at(1, 9, 0), at(1, 10, 0), "Gym")]
    add("home_free_day", "Home: free day (picture placeholder)",
        lambda s: s.draw_clock(now, free, 82, free_day_image=(None, 122, 200)))
    add("home_no_picture", "Home: free day, no picture built in", lambda s: s.draw_clock(now, [], 82))

    todos = ["* Settle advisor role w/ board (Fri)", "Call the dentist (Mon)", "* Pick Day 1 icebreaker for the welcome session",
             "Return library books", "Plan weekend trip w/ Sam and Alex", "* Prep MC speaking parts (Sat)",
             "Email Prof. Lee re: lab report", "Buy birthday card"]
    done = {7}
    add("todos", "To-dos: page 1 (BOOT: next page)", lambda s: s.draw_todos(todos, 0, battery=82, done=done))
    add("todos_page2", "To-dos: page 2", lambda s: s.draw_todos(todos, 1, battery=82, done=done))
    add("todos_cursor", "To-dos: cursor (hold BOOT)", lambda s: s.draw_todos(todos, 0, battery=82, done=done, sel=1))

    days = [{"d": "Fri", "s": "10:00 Design review", "n": 2}, {"d": "Sat", "s": "9:00 Gym", "n": 0},
            {"d": "Sun", "s": "-", "n": 0}, {"d": "Mon", "s": "8:30 Dentist", "n": 1},
            {"d": "Tue", "s": "Team offsite", "n": 0}, {"d": "Wed", "s": "6:00 Book club", "n": 0},
            {"d": "Thu", "s": "-", "n": 0}]
    add("calendar_week", "Calendar: next seven days", lambda s: s.draw_week({"title": "This week", "range": "Dec 4-10", "days": days}))

    first, dim = calendar.monthrange(2026, 12)
    habit_doc = {"month": "Dec", "first": first, "dim": dim, "today": 4,
                 "habits": [{"n": "Gym", "s": 2, "d": [1, 3, 4]}, {"n": "Reading/Creative Outlet", "s": 0, "d": [1, 2]}]}
    add("habit_gym", "Habit page (1 of 2)", lambda s: s.draw_habits(habit_doc, 0, 82))
    add("habit_read", "Habit page (2 of 2)", lambda s: s.draw_habits(habit_doc, 1, 82))

    add("voice_recording", "Voice: recording (BOOT held)", lambda s: s.draw_screen("Recording", "Speak now. Let go of the button to send.", []))
    add("voice_sending", "Voice: sending", lambda s: s.draw_screen("Sending", "2.4 s recorded. Working on it...", []))
    add("voice_reply_list", "Voice: reply with a list", lambda s: s.draw_screen("Today", "3 events left", ["10:00a Design review", "12:30p Lunch with Sam", "3:00p Club board meeting"]))
    add("voice_reply_text", "Voice: reply as text", lambda s: s.draw_screen("Note saved", "Idea for the club newsletter. Added 1 to-do: draft it by Friday.", []))
    add("error_no_server", "Error: server unreachable", lambda s: s.draw_screen("No server", "Cannot reach http://192.168.1.227:8000. Is it running? Firewall?", []))
    add("night", "Night mode (battery, 00:00-07:00)", lambda s: s.draw_night(datetime(2026, 12, 5, 0, 40)))
    add("sleep", "Sleep (no picture built in)", lambda s: s.draw_sleep())
    return out


def framed(im, scale=2, pad=6):
    big = im.resize((200 * scale, 200 * scale), Image.NEAREST)
    f = Image.new("L", (big.width + 2 * pad, big.height + 2 * pad), 150)
    f.paste(big, (pad, pad))
    return f


def main():
    out_dir = sys.argv[1] if len(sys.argv) > 1 else os.path.join(HERE, "..", "art", "screens")
    os.makedirs(out_dir, exist_ok=True)
    items = screens()
    for name, _, im, _ in items:
        framed(im).save(os.path.join(out_dir, name + ".png"))
    cols, cell_w, cell_h = 4, 412 + 20, 412 + 40
    rows = (len(items) + cols - 1) // cols
    sheet = Image.new("L", (cols * cell_w + 20, rows * cell_h + 20), 255)
    d = ImageDraw.Draw(sheet)
    for i, (_, label, im, _) in enumerate(items):
        x, y = 20 + (i % cols) * cell_w, 20 + (i // cols) * cell_h
        sheet.paste(framed(im), (x, y + 24))
        d.text((x, y + 4), label, fill=0)
    sheet.save(os.path.join(out_dir, "all_screens.png"))
    print(f"{len(items)} screens written to {os.path.abspath(out_dir)}")


if __name__ == "__main__":
    main()
