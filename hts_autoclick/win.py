"""윈도우 전용: HTS 창 찾기 · 화면 캡처 · OCR · 마우스(이동·휠만) · 비상 정지.

안전 원칙
- 이 파일에는 클릭(왼쪽/오른쪽/더블) 함수가 없다. 1·2단계 도구는 주문을 넣을 수 없다.
- 휠·이동 전에는 매번 '마우스 아래 창이 HTS 빠른주문 창인지'와 비상 정지 여부를 확인한다.
"""
from __future__ import annotations

import asyncio
import ctypes
import os
import threading
from ctypes import wintypes

from PIL import Image, ImageGrab

user32 = ctypes.windll.user32
try:   # 화면 배율(125%·150%)과 무관하게 실제 픽셀 좌표를 쓰도록
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
except Exception:
    try:
        user32.SetProcessDPIAware()
    except Exception:
        pass

WINDOW_KEYWORDS = ("빠른주문", "MNQZ26")
GA_ROOT = 2


# ----------------------------------------------------------------------------- 창
def _title(hwnd: int) -> str:
    n = user32.GetWindowTextLengthW(hwnd)
    buf = ctypes.create_unicode_buffer(n + 1)
    user32.GetWindowTextW(hwnd, buf, n + 1)
    return buf.value


def find_hts_window(keywords=WINDOW_KEYWORDS) -> tuple[int, str] | None:
    found: list[tuple[int, str]] = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def cb(hwnd, _):
        if user32.IsWindowVisible(hwnd):
            t = _title(hwnd)
            if all(k in t for k in keywords):
                found.append((hwnd, t))
        return True

    user32.EnumWindows(cb, 0)
    return found[0] if len(found) == 1 else None   # 0개·2개 이상이면 모호 → None


def window_rect(hwnd: int) -> tuple[int, int, int, int]:
    r = wintypes.RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(r))
    return r.left, r.top, r.right, r.bottom


def root_window_at(x: int, y: int) -> int:
    h = user32.WindowFromPoint(wintypes.POINT(x, y))
    return user32.GetAncestor(h, GA_ROOT) if h else 0


def is_minimized(hwnd: int) -> bool:
    return bool(user32.IsIconic(hwnd))


# ----------------------------------------------------------------------------- 캡처·OCR
def grab(box: tuple[int, int, int, int]) -> Image.Image:
    return ImageGrab.grab(bbox=box, all_screens=True)


_ENGINE = None


def _engine():
    global _ENGINE
    if _ENGINE is None:
        from winsdk.windows.globalization import Language
        from winsdk.windows.media.ocr import OcrEngine
        _ENGINE = OcrEngine.try_create_from_language(Language("en-US")) or \
            OcrEngine.try_create_from_user_profile_languages()
        if _ENGINE is None:
            raise RuntimeError("윈도우 OCR 엔진을 만들 수 없습니다(영어 OCR 언어 팩 확인).")
    return _ENGINE


async def _ocr_async(img: Image.Image):
    from winsdk.windows.graphics.imaging import BitmapAlphaMode, BitmapPixelFormat, SoftwareBitmap
    from winsdk.windows.storage.streams import DataWriter
    rgba = img.convert("RGBA")
    r, g, b, a = rgba.split()
    data = Image.merge("RGBA", (b, g, r, a)).tobytes()
    dw = DataWriter()
    try:
        dw.write_bytes(data)
    except TypeError:
        dw.write_bytes(list(data))
    sb = SoftwareBitmap.create_copy_from_buffer(
        dw.detach_buffer(), BitmapPixelFormat.BGRA8, rgba.width, rgba.height, BitmapAlphaMode.PREMULTIPLIED)
    return await _engine().recognize_async(sb)


def prep(img: Image.Image, upscale: int) -> tuple[Image.Image, int]:
    """OCR 전처리: 흑백 → 어두운 바탕이면 반전 → 대비 최대 → 흰 여백 → 확대.
    작은 숫자 칸(현재가·보유잔고)은 여백이 없으면 윈도우 OCR이 자주 놓친다."""
    from PIL import ImageOps
    g = ImageOps.grayscale(img)
    if sum(g.getdata()) / max(1, g.width * g.height) < 128:
        g = ImageOps.invert(g)
    g = ImageOps.autocontrast(g)
    pad = 12
    g = ImageOps.expand(g, border=pad, fill=255)
    return g.resize((g.width * upscale, g.height * upscale), Image.LANCZOS), pad


def ocr_lines(img: Image.Image, upscale: int = 3) -> list[tuple[str, float]]:
    """(줄 글자, 줄 가운데 y[원본 이미지 기준]) 목록."""
    big, pad = prep(img, upscale)
    res = asyncio.run(_ocr_async(big))
    out = []
    for line in res.lines:
        words = list(line.words)
        if not words:
            continue
        ys = [w.bounding_rect.y + w.bounding_rect.height / 2 for w in words]
        out.append(("".join(w.text for w in words), sum(ys) / len(ys) / upscale - pad))
    return out


def ocr_text(img: Image.Image, small: bool = False) -> str:
    """small=True: 숫자 한두 글자 칸('0', '1')은 윈도우 OCR이 못 읽는 경우가 많아,
    비면 같은 칸을 4번 옆으로 이어 붙여 다시 읽고 4번 똑같이 반복된 경우만 인정한다."""
    t = " ".join(t for t, _ in ocr_lines(img))
    if t.strip() or not small:
        return t
    return ocr_tiled(img)


def ocr_tiled(img: Image.Image, n: int = 4) -> str:
    rgb = img.convert("RGB")
    canvas = Image.new("RGB", (rgb.width * n, rgb.height), rgb.getpixel((0, 0)))
    for i in range(n):
        canvas.paste(rgb, (i * rgb.width, 0))
    s = "".join(t for t, _ in ocr_lines(canvas)).replace(" ", "")
    if s and len(s) % n == 0:
        chunk = s[: len(s) // n]
        if chunk * n == s:
            return chunk
    return ""


def same_image(a: Image.Image, b: Image.Image, tol: float = 6.0) -> bool:
    """두 칸 이미지가 사실상 같은지(흑백 평균 픽셀 차 tol 이하). '0' 칸 견본 비교용."""
    from PIL import ImageChops, ImageOps
    if a.size != b.size:
        return False
    d = ImageChops.difference(ImageOps.grayscale(a), ImageOps.grayscale(b))
    return sum(d.getdata()) / max(1, a.width * a.height) <= tol


# ----------------------------------------------------------------------------- 마우스 (이동·휠만)
MOUSEEVENTF_WHEEL = 0x0800


def cursor_pos() -> tuple[int, int]:
    p = wintypes.POINT()
    user32.GetCursorPos(ctypes.byref(p))
    return p.x, p.y


def move_to(x: int, y: int) -> None:
    user32.SetCursorPos(int(x), int(y))


def wheel(notches: int) -> None:
    """+면 위로, -면 아래로. 한 번에 1칸씩만 쓰도록 app.py에서 제한한다."""
    user32.mouse_event(MOUSEEVENTF_WHEEL, 0, 0, int(120 * notches), 0)


def beep() -> None:
    try:
        import winsound
        winsound.MessageBeep(winsound.MB_ICONEXCLAMATION)
    except Exception:
        pass


# ----------------------------------------------------------------------------- 비상 정지
class KillSwitch:
    """Ctrl+Alt+Q · 마우스를 화면 왼쪽 위 모서리로 · STOP 파일 — 셋 중 하나면 정지.
    corner=False(연습 모드)면 모서리 정지는 끈다. 연습 모드는 마우스를 쓰지 않으므로
    평소 PC 사용 중 모서리에 닿아 하루 기록이 멈추는 일을 막기 위함."""

    def __init__(self, stop_file: str, corner: bool = True):
        self.stop_file = stop_file
        self.corner = corner
        self._ev = threading.Event()
        self.reason = ""
        threading.Thread(target=self._hotkey_loop, daemon=True).start()

    def _hotkey_loop(self) -> None:
        MOD_ALT, MOD_CONTROL, WM_HOTKEY = 0x1, 0x2, 0x0312
        if not user32.RegisterHotKey(None, 1, MOD_CONTROL | MOD_ALT, ord("Q")):
            print("[경고] Ctrl+Alt+Q 등록 실패 — 모서리·STOP 파일 정지만 동작합니다.")
            return
        msg = wintypes.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) != 0:
            if msg.message == WM_HOTKEY:
                self.trip("Ctrl+Alt+Q")
                return

    def trip(self, reason: str) -> None:
        if not self._ev.is_set():
            self.reason = reason
            self._ev.set()

    def tripped(self) -> bool:
        if not self._ev.is_set():
            x, y = cursor_pos()
            vx, vy = user32.GetSystemMetrics(76), user32.GetSystemMetrics(77)   # 가상 화면 왼쪽 위
            if self.corner and x <= vx + 2 and y <= vy + 2:
                self.trip("마우스 왼쪽 위 모서리")
            elif os.path.exists(self.stop_file):
                self.trip("STOP 파일")
        return self._ev.is_set()
