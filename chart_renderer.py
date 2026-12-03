"""Pure-Python PNG candlestick chart renderer with entry arrows (zero external deps)."""
import os
import struct
import zlib

# Minimal 5x7 bitmap font for digits, signs, and uppercase letters
FONT_5X7 = {
    "0": ["01110", "10001", "10011", "10101", "11001", "10001", "01110"],
    "1": ["00100", "01100", "00100", "00100", "00100", "00100", "01110"],
    "2": ["01110", "10001", "00001", "00110", "01000", "10000", "11111"],
    "3": ["11110", "00001", "00001", "01110", "00001", "00001", "11110"],
    "4": ["00010", "00110", "01010", "10010", "11111", "00010", "00010"],
    "5": ["11111", "10000", "11110", "00001", "00001", "10001", "01110"],
    "6": ["00110", "01000", "10000", "11110", "10001", "10001", "01110"],
    "7": ["11111", "00001", "00010", "00100", "01000", "01000", "01000"],
    "8": ["01110", "10001", "10001", "01110", "10001", "10001", "01110"],
    "9": ["01110", "10001", "10001", "01111", "00001", "00010", "01100"],
    ".": ["00000", "00000", "00000", "00000", "00000", "01100", "01100"],
    ",": ["00000", "00000", "00000", "00000", "00000", "00100", "01000"],
    ":": ["00000", "01100", "01100", "00000", "01100", "01100", "00000"],
    "-": ["00000", "00000", "00000", "11111", "00000", "00000", "00000"],
    "+": ["00000", "00100", "00100", "11111", "00100", "00100", "00000"],
    "/": ["00001", "00010", "00010", "00100", "01000", "01000", "10000"],
    " ": ["00000", "00000", "00000", "00000", "00000", "00000", "00000"],
    "A": ["01110", "10001", "10001", "11111", "10001", "10001", "10001"],
    "B": ["11110", "10001", "10001", "11110", "10001", "10001", "11110"],
    "C": ["01110", "10001", "10000", "10000", "10000", "10001", "01110"],
    "D": ["11110", "10001", "10001", "10001", "10001", "10001", "11110"],
    "E": ["11111", "10000", "10000", "11110", "10000", "10000", "11111"],
    "F": ["11111", "10000", "10000", "11110", "10000", "10000", "10000"],
    "G": ["01110", "10001", "10000", "10111", "10001", "10001", "01110"],
    "H": ["10001", "10001", "10001", "11111", "10001", "10001", "10001"],
    "I": ["01110", "00100", "00100", "00100", "00100", "00100", "01110"],
    "K": ["10001", "10010", "10100", "11000", "10100", "10010", "10001"],
    "L": ["10000", "10000", "10000", "10000", "10000", "10000", "11111"],
    "M": ["10001", "11011", "10101", "10101", "10001", "10001", "10001"],
    "N": ["10001", "11001", "10101", "10011", "10001", "10001", "10001"],
    "O": ["01110", "10001", "10001", "10001", "10001", "10001", "01110"],
    "P": ["11110", "10001", "10001", "11110", "10000", "10000", "10000"],
    "Q": ["01110", "10001", "10001", "10001", "10101", "10010", "01101"],
    "R": ["11110", "10001", "10001", "11110", "10100", "10010", "10001"],
    "S": ["01111", "10000", "10000", "01110", "00001", "00001", "11110"],
    "T": ["11111", "00100", "00100", "00100", "00100", "00100", "00100"],
    "V": ["10001", "10001", "10001", "10001", "10001", "01010", "00100"],
    "W": ["10001", "10001", "10001", "10101", "10101", "11011", "10001"],
    "X": ["10001", "10001", "01010", "00100", "01010", "10001", "10001"],
    "Y": ["10001", "10001", "01010", "00100", "00100", "00100", "00100"],
}


def render_nq_chart_png(bars: list, offset: float = 0.0, active_signal: dict | None = None, out_path: str = "/tmp/nq_chart.png", title: str = "NQ 5M", detect_signals: bool = True) -> str:
    """Render last ~60 bars with EMA20/60, VWAP, and entry arrows to a PNG file.

    title: 차트 상단 제목(ASCII 대문자/숫자만 지원) — 예 "NQ 5M", "NQ 1H"
    detect_signals: 5분봉 3갈래 진입 화살표 표시 여부(1시간봉 등 다른 주기에서는 False)
    """
    W, H = 900, 500
    PAD_L, PAD_R, PAD_T, PAD_B = 25, 95, 42, 36
    cw = W - PAD_L - PAD_R
    ch = H - PAD_T - PAD_B

    view = bars[-60:] if len(bars) > 60 else bars[:]
    n = len(view)
    if n < 5:
        raise ValueError("Not enough bars for chart")

    # Background buffer (RGB)
    BG = (17, 21, 28)
    buf = bytearray(BG * (W * H))

    def px(x: int, y: int, col: tuple):
        if 0 <= x < W and 0 <= y < H:
            i = (y * W + x) * 3
            buf[i], buf[i + 1], buf[i + 2] = col

    def rect(x0: int, y0: int, x1: int, y1: int, col: tuple):
        x0, x1 = max(0, min(x0, x1)), min(W - 1, max(x0, x1))
        y0, y1 = max(0, min(y0, y1)), min(H - 1, max(y0, y1))
        for yy in range(y0, y1 + 1):
            row_start = (yy * W + x0) * 3
            for xx in range(x0, x1 + 1):
                i = row_start + (xx - x0) * 3
                buf[i], buf[i + 1], buf[i + 2] = col

    def line(x0: int, y0: int, x1: int, y1: int, col: tuple, thick: int = 1):
        dx = abs(x1 - x0); dy = abs(y1 - y0)
        sx = 1 if x0 < x1 else -1; sy = 1 if y0 < y1 else -1
        err = dx - dy
        while True:
            if thick <= 1:
                px(x0, y0, col)
            else:
                rect(x0 - thick // 2, y0 - thick // 2, x0 + thick // 2, y0 + thick // 2, col)
            if x0 == x1 and y0 == y1:
                break
            e2 = 2 * err
            if e2 > -dy:
                err -= dy; x0 += sx
            if e2 < dx:
                err += dx; y0 += sy

    def text(x: int, y: int, s: str, col: tuple, scale: int = 1):
        cx = x
        for ch_s in s.upper():
            bmp = FONT_5X7.get(ch_s)
            if bmp:
                for r_i, row in enumerate(bmp):
                    for c_i, bit in enumerate(row):
                        if bit == "1":
                            if scale == 1:
                                px(cx + c_i, y + r_i, col)
                            else:
                                rect(cx + c_i * scale, y + r_i * scale, cx + (c_i + 1) * scale - 1, y + (r_i + 1) * scale - 1, col)
            cx += 6 * scale

    def arrow_up(cx: int, tip_y: int, col: tuple):
        for dy in range(10):
            hw = dy // 2 + 1 if dy < 6 else 2
            rect(cx - hw, tip_y + dy, cx + hw, tip_y + dy, col)
        rect(cx - 1, tip_y + 10, cx + 1, tip_y + 17, col)

    def arrow_down(cx: int, tip_y: int, col: tuple):
        for dy in range(10):
            hw = dy // 2 + 1 if dy < 6 else 2
            rect(cx - hw, tip_y - dy, cx + hw, tip_y - dy, col)
        rect(cx - 1, tip_y - 17, cx + 1, tip_y - 10, col)

    # Price bounds
    vals = []
    for b in view:
        vals.extend([float(b["high"]) + offset, float(b["low"]) + offset])
        if "ema20" in b: vals.append(float(b["ema20"]) + offset)
        if "vwap" in b: vals.append(float(b["vwap"]) + offset)
    if active_signal:
        _ep0 = active_signal.get("entry_price") or active_signal.get("entry")  # 봇 상태는 "entry" 키 사용
        if _ep0: vals.append(float(_ep0) + offset)
        if active_signal.get("sl"): vals.append(float(active_signal["sl"]) + offset)
    lo_p = min(vals) - 12.0
    hi_p = max(vals) + 12.0
    if hi_p <= lo_p:
        hi_p = lo_p + 20.0

    def py(p: float) -> int:
        return int(PAD_T + (hi_p - p) / (hi_p - lo_p) * ch)

    def bx(idx: int) -> int:
        return int(PAD_L + (idx + 0.5) * (cw / n))

    # Grid & right-axis labels
    GRID = (34, 41, 54)
    TXT = (165, 175, 195)
    for step_i in range(6):
        p_val = lo_p + (hi_p - lo_p) * (step_i / 5.0)
        yy = py(p_val)
        line(PAD_L, yy, PAD_L + cw, yy, GRID)
        text(PAD_L + cw + 6, yy - 3, f"{p_val:.1f}", TXT, scale=1)

    # Header
    last_p = float(view[-1]["close"]) + offset
    last_t = view[-1]["dt"].strftime("%m/%d %H:%M")
    text(PAD_L, 14, f"{title}  {last_p:.2f}  {last_t} KST", (235, 242, 255), scale=2)

    # Indicators: EMA60 (blue), EMA20 (amber), VWAP (purple)
    for key, col in (("ema60", (72, 138, 255)), ("ema20", (255, 196, 61)), ("vwap", (196, 113, 255))):
        pts = [(bx(i), py(float(b[key]) + offset)) for i, b in enumerate(view) if key in b]
        for i in range(1, len(pts)):
            line(pts[i - 1][0], pts[i - 1][1], pts[i][0], pts[i][1], col, thick=2)

    # Candlesticks
    bw = max(2, int((cw / n) * 0.56))
    UP = (38, 198, 130)
    DN = (242, 82, 92)
    for i, b in enumerate(view):
        cx = bx(i)
        o, h, l, c = float(b["open"]) + offset, float(b["high"]) + offset, float(b["low"]) + offset, float(b["close"]) + offset
        col = UP if c >= o else DN
        line(cx, py(h), cx, py(l), col, thick=1)
        y_top, y_bot = min(py(o), py(c)), max(py(o), py(c))
        if y_bot == y_top:
            y_bot += 1
        rect(cx - bw // 2, y_top, cx + bw // 2, y_bot, col)

    # Active position lines
    if active_signal:
        ep = float(active_signal.get("entry_price") or active_signal.get("entry") or 0) + offset
        sl = float(active_signal.get("sl", 0)) + offset
        if ep > 0:
            line(PAD_L, py(ep), PAD_L + cw, py(ep), (245, 245, 245), thick=1)
            text(PAD_L + cw + 6, py(ep) - 3, f"E {ep:.1f}", (245, 245, 245))
        if sl > 0:
            line(PAD_L, py(sl), PAD_L + cw, py(sl), (255, 85, 85), thick=1)
            text(PAD_L + cw + 6, py(sl) - 3, f"SL {sl:.1f}", (255, 110, 110))

    # Detect 5m 3-way entry signals on view & draw arrows!
    for i in (range(2, n) if detect_signals else ()):
        cur, prv, prv2 = view[i], view[i - 1], view[i - 2]
        c, o, h, l = float(cur["close"]), float(cur["open"]), float(cur["high"]), float(cur["low"])
        po, pc, ph, pl = float(prv["open"]), float(prv["close"]), float(prv["high"]), float(prv["low"])
        e20, e60, vwap, adx = float(cur.get("ema20", c)), float(cur.get("ema60", c)), float(cur.get("vwap", c)), float(cur.get("adx", 0))
        rng = max(0.001, h - l); br = abs(c - o) / rng
        sdir = None
        if adx >= 22.0 and br >= 0.50:
            if e20 > e60 and l <= vwap * 1.0005 and c > vwap and c > o: sdir = "LONG"
            elif e20 < e60 and (h >= vwap * 0.9995 or h >= e20 * 0.9995) and c < vwap and c < e20 and c < o: sdir = "SHORT"
        if not sdir and rng < 100.0 and br >= 0.60:
            if pc < po and c > ph and c > vwap and (c - l) / rng >= 0.70: sdir = "LONG"
            elif pc > po and c < pl and c < vwap and (c - l) / rng <= 0.30: sdir = "SHORT"
        if not sdir and adx >= 18.0:
            if l > float(prv2["high"]) + 3.0 and c > o and c > vwap: sdir = "LONG"
            elif h < float(prv2["low"]) - 3.0 and c < o and c < vwap: sdir = "SHORT"

        if sdir == "LONG":
            cx = bx(i); ty = min(H - PAD_B - 18, py(l + offset) + 6)
            b_tm = cur["dt"].strftime("%H:%M")
            arrow_up(cx, ty, (52, 235, 145))
            text(max(PAD_L, cx - 20), ty + 20, f"{b_tm} L {c + offset - 10:.0f}", (52, 235, 145))
        elif sdir == "SHORT":
            cx = bx(i); ty = max(PAD_T + 18, py(h + offset) - 6)
            b_tm = cur["dt"].strftime("%H:%M")
            arrow_down(cx, ty, (255, 95, 105))
            text(max(PAD_L, cx - 20), ty - 26, f"{b_tm} S {c + offset + 10:.0f}", (255, 95, 105))

    # Bottom legend
    text(PAD_L, H - 20, "EMA20", (255, 196, 61))
    text(PAD_L + 45, H - 20, "EMA60", (72, 138, 255))
    text(PAD_L + 90, H - 20, "VWAP", (196, 113, 255))
    text(PAD_L + 135, H - 20, "ARROWS = REFERENCE ONLY / NOT BOT SIGNAL", (210, 220, 235))

    # Encode RGB buffer to PNG
    raw = bytearray()
    stride = W * 3
    for y in range(H):
        raw.append(0)
        raw.extend(buf[y * stride : (y + 1) * stride])

    def chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack("!I", len(data)) + tag + data + struct.pack("!I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    ihdr = struct.pack("!IIBBBBB", W, H, 8, 2, 0, 0, 0)
    idat = zlib.compress(bytes(raw), 6)
    png = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", idat) + chunk(b"IEND", b"")
    os.makedirs(os.path.dirname(out_path) or ".", exist_ok=True)
    with open(out_path, "wb") as f:
        f.write(png)
    return out_path
