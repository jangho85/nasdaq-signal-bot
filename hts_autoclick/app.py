"""HTS 마우스 자동주문 도구 — 실행 파일 (윈도우, 재호님이 직접 켜고 끔).

  python app.py calibrate   화면 위치 보정(처음 1회, 창 크기를 바꾸면 다시)
  python app.py practice    1단계 연습 모드: 마우스 입력 0. 읽고 기록만
  python app.py confirm     2단계 확인 모드: 휠로 가격만 맞추고 멈춤. 더블클릭은 재호님이 직접
  python app.py report      연습 기록에서 화면 판독 정확도 요약
  python app.py save-zero   포지션 없을 때 1회: '0' 칸 견본 저장(보정 직후)

3단계(자동 클릭)는 없다. 별도 승인 전까지 만들지 않는다.
네트워크는 '나가는 연결'만 쓴다(GitHub에서 신호 읽기, 텔레그램 알림 보내기). 포트를 열지 않는다.
"""
from __future__ import annotations

import csv
import json
import os
import sys
import time
import urllib.error
import urllib.request
from dataclasses import asdict
from datetime import datetime

import core

HERE = os.path.dirname(os.path.abspath(__file__))
CFG_PATH = os.path.join(HERE, "config.json")            # 로컬 전용(커밋 금지) — config.example.json 복사
CALIB_PATH = os.path.join(HERE, "calibration.json")
STATE_PATH = os.path.join(HERE, "day_state.json")
STOP_FILE = os.path.join(HERE, "STOP")
LOG_DIR = os.path.join(HERE, "logs")
SIGNAL_URL = "https://api.github.com/repos/jangho85/nasdaq-signal-bot/contents/logs/live_position.json?ref=main"


# ============================================================================= 설정·기록
def load_json(path: str, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def save_json(path: str, obj) -> None:
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def now_kst() -> datetime:
    return datetime.now(core.KST)


def log(event: str, **kw) -> None:
    os.makedirs(LOG_DIR, exist_ok=True)
    t = now_kst()
    path = os.path.join(LOG_DIR, f"{core.trading_day(t)}.csv")
    new = not os.path.exists(path)
    with open(path, "a", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        if new:
            w.writerow(["time_kst", "event", "detail"])
        w.writerow([t.strftime("%H:%M:%S"), event, json.dumps(kw, ensure_ascii=False, default=str)])
    print(f"[{t:%H:%M:%S}] {event} {kw if kw else ''}")


class Alerter:
    """콘솔·로그에는 항상 남기고, 텔레그램은 telegram=True일 때 + local_only가 아닌 알림만 보낸다.
    연습 모드는 텔레그램을 아예 쓰지 않는다(시그널봇 대화방이 도구 알림으로 어지럽지 않게)."""

    def __init__(self, cfg: dict, telegram: bool = True):
        self.token = str(cfg.get("TELEGRAM_BOT_TOKEN", "")).strip() if telegram else ""
        self.chat = str(cfg.get("TELEGRAM_CHAT_ID", "")).strip() if telegram else ""

    def send(self, text: str, local_only: bool = False) -> None:
        import win
        win.beep()
        print("\n" + text + "\n")
        log("ALERT", text=text)
        if local_only:
            return
        if not (self.token and self.chat):
            return
        body = json.dumps({"chat_id": self.chat, "text": "🖱 HTS 도구\n" + text}).encode("utf-8")
        req = urllib.request.Request(f"https://api.telegram.org/bot{self.token}/sendMessage", data=body,
                                     headers={"Content-Type": "application/json"}, method="POST")
        try:
            urllib.request.urlopen(req, timeout=8).read()
        except Exception as exc:
            print(f"[텔레그램 전송 실패] {type(exc).__name__}")


class SignalFeed:
    """봇이 이미 올리고 있는 logs/live_position.json을 GitHub API로 읽는다(실전 봇 코드 변경 없음)."""

    def __init__(self, cfg: dict):
        self.token = str(cfg.get("GITHUB_READ_TOKEN", "")).strip()
        self.etag = ""
        self.doc: dict | None = None
        self.last_ok = 0.0

    def poll(self) -> dict | None:
        headers = {"Accept": "application/vnd.github.raw+json", "User-Agent": "hts-autoclick"}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        if self.etag:
            headers["If-None-Match"] = self.etag
        try:
            with urllib.request.urlopen(urllib.request.Request(SIGNAL_URL, headers=headers), timeout=8) as r:
                self.doc = json.loads(r.read().decode("utf-8"))
                self.etag = r.headers.get("ETag", "")
            self.last_ok = time.time()
        except urllib.error.HTTPError as he:
            if he.code == 304:
                self.last_ok = time.time()
            else:
                print(f"[신호 읽기 실패] HTTP {he.code}")
        except Exception as exc:
            print(f"[신호 읽기 실패] {type(exc).__name__}")
        return self.doc


# ============================================================================= 화면 보정
POINTS = [
    ("ladder_tl", "호가 열(가운데 가격 열) '맨 위 칸'의 왼쪽 위 모서리"),
    ("ladder_br", "호가 열 '맨 아래 보이는 칸'의 오른쪽 아래 모서리"),
    ("sell_mit", "왼쪽 끝 MIT 열(매도 MIT) 아무 칸 가운데"),
    ("sell", "매도 열 아무 칸 가운데"),
    ("buy", "매수 열 아무 칸 가운데"),
    ("buy_mit", "오른쪽 끝 MIT 열(매수 MIT) 아무 칸 가운데"),
    ("price_tl", "오른쪽 위 '현재가' 숫자 칸의 왼쪽 위"),
    ("price_br", "'현재가' 숫자 칸의 오른쪽 아래"),
    ("qty_tl", "왼쪽 위 '보유잔고' 아래 숫자 칸의 왼쪽 위"),
    ("qty_br", "'보유잔고' 숫자 칸의 오른쪽 아래"),
    ("avg_tl", "'평균단가' 아래 숫자 칸(평소 0.00)의 왼쪽 위"),
    ("avg_br", "'평균단가' 숫자 칸의 오른쪽 아래"),
    ("pnl_tl", "'실현손익' 아래 숫자 칸의 왼쪽 위"),
    ("pnl_br", "'실현손익' 숫자 칸의 오른쪽 아래"),
    ("orders_tl", "아래쪽 주문 목록(타입·종목명·구분·수량·주문가…) 내용 칸의 왼쪽 위"),
    ("orders_br", "주문 목록 내용 칸의 오른쪽 아래"),
    ("park", "더블클릭해도 아무 일도 안 일어나는 빈 곳(빠른주문 창 안, 호가창·버튼이 아닌 곳)"),
]


def calibrate() -> None:
    import win
    w = win.find_hts_window()
    if not w:
        sys.exit("빠른주문(MNQZ26) 창을 하나만 찾지 못했습니다. 창을 하나만 띄워 주세요.")
    hwnd, title = w
    L, T, R, B = win.window_rect(hwnd)
    print(f"창: {title}  위치 {L},{T}  크기 {R - L}x{B - T}")
    print("각 위치에 마우스를 올려 두고 Enter를 누르세요. (클릭하지 마세요)\n")
    pts = {}
    for key, desc in POINTS:
        input(f"  ▶ {desc} ... Enter")
        x, y = win.cursor_pos()
        pts[key] = [x - L, y - T]
        print(f"     기록: 창 기준 ({x - L}, {y - T})")
    save_json(CALIB_PATH, {"title": title, "size": [R - L, B - T], "points": pts,
                           "saved_at": now_kst().isoformat()})
    print("\n보정 저장 완료. 확인용으로 한 번 읽어 봅니다…")
    scr = Screen(load_json(CALIB_PATH, {}))
    print(json.dumps(scr.snapshot(save_crops=True), ensure_ascii=False, indent=2, default=str))
    print(f"잘라낸 이미지는 {LOG_DIR}\\crops 에 있습니다. 숫자가 맞게 읽혔는지 확인해 주세요.")


# ============================================================================= 화면 읽기
class Screen:
    def __init__(self, calib: dict):
        if not calib.get("points"):
            raise SystemExit("보정 정보가 없습니다. 먼저 'python app.py calibrate'를 실행하세요.")
        self.calib = calib
        self.p = calib["points"]
        self.last_ladder = {"read": 0, "ok": False, "reason": "아직 안 읽음"}

    # --- 창 확인 -------------------------------------------------------------
    def window(self) -> tuple[bool, str, tuple[int, int]]:
        import win
        w = win.find_hts_window()
        if not w:
            return False, "빠른주문(MNQZ26) 창이 없거나 2개 이상", (0, 0)
        hwnd, _title = w
        if win.is_minimized(hwnd):
            return False, "빠른주문 창이 최소화됨", (0, 0)
        L, T, R, B = win.window_rect(hwnd)
        if [R - L, B - T] != list(self.calib["size"]):
            return False, f"창 크기 바뀜({R - L}x{B - T}, 보정 {self.calib['size']}) — 다시 보정", (0, 0)
        self.hwnd = hwnd
        return True, "OK", (L, T)

    def _abs(self, key: str, origin) -> tuple[int, int]:
        return origin[0] + self.p[key][0], origin[1] + self.p[key][1]

    def _box(self, a: str, b: str, origin) -> tuple[int, int, int, int]:
        (x0, y0), (x1, y1) = self._abs(a, origin), self._abs(b, origin)
        return min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1)

    # --- 읽기 ----------------------------------------------------------------
    def read_ladder(self, origin, save_as: str = "") -> list[core.Row]:
        import win
        box = self._box("ladder_tl", "ladder_br", origin)
        img = win.grab(box)
        if save_as:
            _save_crop(img, save_as)
        raw = []
        for text, y in win.ocr_lines(img):
            p = core.parse_price(text)
            if p is not None:
                raw.append(core.Row(p, int(box[1] + y)))
        rows, ok, why = core.complete_ladder(raw, box[1], box[3])
        self.last_ladder = {"read": len(raw), "ok": ok, "reason": why}
        return rows   # 불일치면 빈 목록 → validate_ladder가 실패시킴

    def read_field(self, a: str, b: str, origin, save_as: str = "", small: bool = False) -> str:
        import win
        img = win.grab(self._box(a, b, origin))
        if save_as:
            _save_crop(img, save_as)
        return win.ocr_text(img, small=small)

    def read_number(self, a: str, b: str, origin, parser, tol: float = 0.0, zero: str = ""):
        """0.15초 간격 2번 읽기. 두 값 차이가 tol 이하일 때만 인정(현재가는 시세가 움직여 tol=3pt).
        글자를 못 읽었는데 칸이 '0 견본'(save-zero로 저장)과 같으면 0으로 인정."""
        import win
        vals = []
        for i in range(2):
            img = win.grab(self._box(a, b, origin))
            v = parser(win.ocr_text(img, small=True))
            if v is None and zero:
                tpl = os.path.join(HERE, f"zero_{zero}.png")
                if os.path.exists(tpl):
                    from PIL import Image
                    with Image.open(tpl) as t:
                        if win.same_image(img, t.convert(img.mode)):
                            v = 0
            vals.append(v)
            if i == 0:
                time.sleep(0.15)
        a1, a2 = vals
        if a1 is None or a2 is None or abs(a1 - a2) > tol:
            return None
        return a2

    def read_twice(self, a: str, b: str, origin, parser):
        return self.read_number(a, b, origin, parser)

    def position(self, origin) -> int | None:
        """보유 수량. '보유잔고' 칸을 우선 쓰고, 못 읽으면 '평균단가'(0.00이면 0, 가격이면 1 이상)로 대신한다."""
        qty = self.read_number("qty_tl", "qty_br", origin, core.parse_int, zero="qty")
        if qty is not None:
            return qty
        if "avg_tl" not in self.p:
            return None
        avg = self.read_number("avg_tl", "avg_br", origin, _parse_money, zero="avg")
        if avg is None:
            return None
        return 0 if avg == 0 else 1

    def snapshot(self, save_crops: bool = False) -> dict:
        ok, why, origin = self.window()
        if not ok:
            return {"window_ok": False, "reason": why}
        tag = now_kst().strftime("%H%M%S") if save_crops else ""
        rows = self.read_ladder(origin, save_as=f"{tag}_ladder" if tag else "")
        lad_ok, lad_why = core.validate_ladder(rows)
        if not rows:
            lad_why = self.last_ladder["reason"]
        price = self.read_number("price_tl", "price_br", origin, core.parse_price, tol=3.0)
        qty = self.position(origin)
        pnl = self.read_number("pnl_tl", "pnl_br", origin, _parse_money, tol=0.0, zero="pnl")
        if tag:
            for k in ("price", "qty", "pnl", "avg"):
                if f"{k}_tl" in self.p:
                    self.read_field(f"{k}_tl", f"{k}_br", origin, save_as=f"{tag}_{k}")
        return {"window_ok": True, "origin": origin, "ladder_ok": lad_ok, "ladder_reason": lad_why,
                "ladder_top": rows[0].price if rows else None, "ladder_bottom": rows[-1].price if rows else None,
                "ladder_rows": len(rows), "ladder_read": self.last_ladder["read"], "price": price, "qty": qty, "realized": pnl, "_rows": rows}

    def orders_text(self, origin) -> str:
        return self.read_field("orders_tl", "orders_br", origin)

    def column_x(self, col: str, origin) -> int:
        return self._abs(col, origin)[0]


def _parse_money(text: str) -> float | None:
    if not text:
        return None
    t = text.replace(",", "").replace(" ", "")
    import re
    m = re.search(r"-?\d+(?:\.\d+)?", t)
    return float(m.group(0)) if m else None


def _orders_without(text: str, price: float) -> bool:
    """주문 목록에 가격 숫자는 있는데 목표가는 없으면 True(엉뚱한 가격 주문 의심)."""
    t = (text or "").replace(",", "").replace(" ", "")
    return core.parse_price(t) is not None and f"{core.round_tick(price):.2f}" not in t


def _save_crop(img, name: str) -> None:
    d = os.path.join(LOG_DIR, "crops")
    os.makedirs(d, exist_ok=True)
    img.save(os.path.join(d, f"{name}.png"))


# ============================================================================= 2단계: 가격 칸 맞추기(휠·이동만)
def bring_into_view(scr: Screen, origin, target: float, ks, max_notches: int = 60) -> core.Row | None:
    """목표가 칸이 보일 때까지 휠을 1칸씩 굴리고 매번 다시 읽는다. 읽기가 어긋나면 즉시 None."""
    import win
    lx = (scr._abs("ladder_tl", origin)[0] + scr._abs("ladder_br", origin)[0]) // 2
    ly = (scr._abs("ladder_tl", origin)[1] + scr._abs("ladder_br", origin)[1]) // 2
    for _ in range(max_notches + 1):
        if ks.tripped():
            return None
        rows = scr.read_ladder(origin)
        ok, why = core.validate_ladder(rows)
        if not ok:
            log("LADDER_MISMATCH", reason=scr.last_ladder.get("reason", why))
            return None
        row = core.find_row(rows, target)
        if row:
            return row
        direction = core.wheel_needed(rows, target)
        if direction == 0:
            return None
        win.move_to(lx, ly)
        if win.root_window_at(lx, ly) != scr.hwnd:
            log("WRONG_WINDOW_UNDER_MOUSE")
            return None
        win.wheel(direction)
        time.sleep(0.25)
    return None


def point_at(scr: Screen, origin, target: float, col: str, ks) -> tuple[bool, str]:
    """목표가 행의 지정 열 위에 마우스를 '올려두기만' 한다. 올린 뒤 다시 읽어 같은 자리인지 확인."""
    import win
    for attempt in range(3):
        row = bring_into_view(scr, origin, target, ks)
        if row is None:
            return False, "목표가 칸을 찾지 못함(화면 불일치·정지)"
        x = scr.column_x(col, origin)
        if win.root_window_at(x, row.y) != scr.hwnd:
            return False, "마우스 위치가 빠른주문 창 밖"
        win.move_to(x, row.y)
        time.sleep(0.3)
        again = core.find_row(scr.read_ladder(origin), target)
        if again and abs(again.y - row.y) <= 3:
            return True, f"y={row.y}"
        log("LADDER_MOVED", attempt=attempt + 1)
    park(scr, origin)
    return False, "호가창이 계속 움직여 칸을 붙잡지 못함"


def park(scr: Screen, origin) -> None:
    """마우스를 '눌러도 안전한 빈 곳'으로 뺀다."""
    import win
    win.move_to(*scr._abs("park", origin))


class HoverGuard:
    """호가고정 OFF 대비: 마우스를 칸에 올려 둔 동안 0.25초마다 '마우스 아래 칸 = 목표가'인지 확인.
    - 어긋나면 즉시 마우스를 빈 곳으로 빼고(엉뚱한 가격 더블클릭 방지) 다시 맞춘다.
    - 재호님이 마우스를 움직였으면 더 이상 마우스를 건드리지 않는다(손 뗌).
    - 너무 자주 어긋나면(기본 5회) 빼 둔 채로 포기하고 직접 주문하라고 알린다."""

    def __init__(self, target: float, col: str, max_repoints: int = 5):
        self.target, self.col, self.max_repoints = target, col, max_repoints
        self.pos: tuple[int, int] | None = None
        self.repoints = 0
        self.active = False

    def start(self, scr: Screen, origin, ks) -> tuple[bool, str]:
        import win
        ok, why = point_at(scr, origin, self.target, self.col, ks)
        self.active = ok
        self.pos = win.cursor_pos() if ok else None
        return ok, why

    def watch(self, scr: Screen, origin, ks, seconds: float, alert) -> None:
        import win
        end = time.time() + seconds
        while self.active and time.time() < end:
            if ks.tripped():
                park(scr, origin)
                return
            if win.cursor_pos() != self.pos:          # 재호님이 마우스를 잡음 → 손 뗌
                self.active = False
                log("HOVER_HANDOFF")
                return
            if not core.hover_ok(scr.read_ladder(origin), self.target, self.pos[1]):
                park(scr, origin)
                self.repoints += 1
                log("HOVER_SHIFTED", n=self.repoints)
                if self.repoints > self.max_repoints:
                    self.active = False
                    alert.send(f"⚠️ 호가창이 자꾸 움직여 마우스를 빈 곳으로 빼 두었습니다. "
                               f"{COL_KO[self.col]} {self.target:,.2f}은 직접 찾아 주문하세요.")
                    return
                ok, _ = self.start(scr, origin, ks)
                if not ok:
                    self.active = False
                    alert.send(f"⚠️ 칸을 다시 맞추지 못해 마우스를 빼 두었습니다. {COL_KO[self.col]} {self.target:,.2f} 직접 주문하세요.")
                    return
            time.sleep(0.25)


# ============================================================================= 메인 루프
COL_KO = {"buy": "매수", "sell": "매도", "buy_mit": "MIT(매수)", "sell_mit": "MIT(매도)"}


def run(mode: str) -> None:
    import win
    cfg = load_json(CFG_PATH, {})
    lim = core.Limits(**{k: v for k, v in cfg.get("limits", {}).items() if k in core.Limits.__dataclass_fields__})
    scr = Screen(load_json(CALIB_PATH, {}))
    feed, alert = SignalFeed(cfg), Alerter(cfg, telegram=(mode != "practice"))
    ks = win.KillSwitch(STOP_FILE, corner=(mode != "practice"))   # 연습 모드는 모서리 정지 없음
    st = core.DayState(**load_json(STATE_PATH, {}))
    poll_sec = 5 if feed.token else 60
    selftest_sec = int(cfg.get("practice_selftest_sec", 30))
    entry_wait_sec = int(cfg.get("entry_wait_sec", 180))

    if os.path.exists(STOP_FILE):
        sys.exit(f"STOP 파일이 있습니다. 지우고 다시 켜세요: {STOP_FILE}")
    if st.halted_reason and core.trading_day(now_kst()) == st.day:
        sys.exit(f"오늘은 정지 상태입니다: {st.halted_reason}  (내일 자동 해제, 또는 {STATE_PATH} 삭제)")
    if not feed.token:
        print("[주의] GITHUB_READ_TOKEN이 없어 60초마다만 신호를 읽습니다(신호 오래됨 차단에 걸리기 쉬움).")
    alert.send(f"{'1단계 연습' if mode == 'practice' else '2단계 확인'} 모드 시작 · 비상정지 Ctrl+Alt+Q" + ("" if mode == "practice" else " / 마우스 왼쪽 위 모서리"), local_only=True)
    log("START", mode=mode, limits=asdict(lim))

    phase, cur, phase_t, last_selftest, last_nag = "IDLE", None, 0.0, 0.0, 0.0
    realized_at_entry = None
    guard: HoverGuard | None = None
    wrong_order_warned = False

    def halt(reason: str) -> None:
        st.halted_reason = reason
        save_json(STATE_PATH, asdict(st))
        log("HALT", reason=reason)
        alert.send(f"⛔ 정지: {reason}\n보유 포지션·미체결 주문을 HTS에서 직접 확인하세요.")
        sys.exit(1)

    while True:
        if ks.tripped():
            halt(f"비상 정지({ks.reason})")
        st = core.roll_day(st, now_kst())
        doc = feed.poll()
        if feed.last_ok and time.time() - feed.last_ok > 300:
            alert.send("⚠️ 5분째 신호를 읽지 못함(인터넷·GitHub 확인)")
            feed.last_ok = time.time()
        sig = core.parse_live_position(doc) if doc else None
        t = now_kst()

        # ---------------------------------------------------------------- 연습 모드: 판독 정확도 기록
        if mode == "practice" and time.time() - last_selftest >= selftest_sec:
            last_selftest = time.time()
            snap = scr.snapshot()
            rows1 = snap.pop("_rows", None) or []
            if snap.get("window_ok") and rows1:
                time.sleep(1.0)
                rows2 = scr.read_ladder(snap["origin"])
                snap["recenter_1s"] = (rows2[0].price - rows1[0].price) if rows2 else None   # 1초 사이 호가창이 움직인 폭
            log("SELFTEST", **snap)

        # ---------------------------------------------------------------- 새 신호
        if phase == "IDLE" and sig and sig.signal_id not in st.seen_ids:
            snap = scr.snapshot(save_crops=True)
            v = core.check_entry(sig, t, st, lim, hts_price=snap.get("price"), position_qty=snap.get("qty"),
                                 realized_usd=snap.get("realized"),
                                 screen_ok=bool(snap.get("window_ok") and snap.get("ladder_ok")),
                                 screen_reason=snap.get("reason") or snap.get("ladder_reason", ""))
            st.seen_ids.append(sig.signal_id)
            save_json(STATE_PATH, asdict(st))
            cols = core.order_columns(sig.direction)
            badge = "🟢 롱" if sig.direction == "LONG" else "🔴 숏"
            plan = (f"{badge} {sig.rule} | 진입 {COL_KO[cols['entry']]}칸 {sig.entry_hts:,.2f} · "
                    f"손절 {COL_KO[cols['stop']]}칸 {sig.sl_hts:,.2f}\n{core.stop_text(sig)}")
            rows = snap.get("_rows") or []
            visible = bool(rows) and core.find_row(rows, sig.entry_hts) is not None
            log("SIGNAL", id=sig.signal_id, plan=plan, verdict=v.reason, visible=visible,
                hts_price=snap.get("price"), qty=snap.get("qty"))
            if not v.ok:
                alert.send(f"⏭ 신호 건너뜀: {v.reason}\n{plan}")
                if v.halt:
                    halt(v.reason)
                continue
            if mode == "practice":
                where = "지금 보이는 칸" if visible else f"보이는 범위({snap.get('ladder_bottom')}~{snap.get('ladder_top')}) 밖 → 2단계에선 휠"
                alert.send(f"📝 [연습] 이렇게 했을 것: {plan}\n위치: {where}\n(마우스 입력 없음)")
                continue
            ok_w, why_w, origin = scr.window()
            if not ok_w:
                halt(f"화면 불일치: {why_w}")
            guard = HoverGuard(sig.entry_hts, cols["entry"])
            ok, why = guard.start(scr, origin, ks)
            if not ok:
                alert.send(f"⚠️ 진입 칸을 맞추지 못했습니다({why}). 마우스는 빈 곳에 있습니다. 직접 판단하세요.\n{plan}")
                continue
            realized_at_entry = snap.get("realized")
            cur, phase, phase_t, wrong_order_warned = sig, "WAIT_FILL", time.time(), False
            alert.send(f"👉 진입 준비 끝. 마우스가 {COL_KO[cols['entry']]}칸 {sig.entry_hts:,.2f} 위에 있습니다.\n"
                       f"호가창이 움직이면 마우스를 빈 곳으로 뺐다가 다시 맞춥니다. 마우스 아래 가격을 눈으로 확인한 뒤 직접 더블클릭하세요. ({entry_wait_sec}초 안에)\n{plan}")

        # ---------------------------------------------------------------- 2단계: 체결 대기 → 손절 예약 → 보유
        elif phase in ("WAIT_FILL", "WAIT_STOP", "HOLD") and cur:
            ok_w, why_w, origin = scr.window()
            if not ok_w:
                halt(f"보유/대기 중 화면 불일치: {why_w}")
            qty = scr.position(origin)
            if qty is None:
                halt("보유잔고를 읽지 못함")
            if qty > lim.max_position:
                halt(f"보유 {qty}계약 — 상한 {lim.max_position} 초과")
            cols = core.order_columns(cur.direction)

            if phase == "WAIT_FILL":
                if qty >= 1:
                    st.entries += 1
                    save_json(STATE_PATH, asdict(st))
                    log("FILLED", id=cur.signal_id)
                    guard = HoverGuard(cur.sl_hts, cols["stop"])
                    ok, why = guard.start(scr, origin, ks)
                    if not ok:
                        alert.send(f"🚨 손절 칸 맞추기 실패({why}) — 지금 직접 손절 {cur.sl_hts:,.2f} 예약하세요!")
                    else:
                        alert.send(f"✅ 체결 확인. 이제 손절: 마우스가 {COL_KO[cols['stop']]}칸 {cur.sl_hts:,.2f} 위에 있습니다. "
                                   f"직접 더블클릭하세요.")
                    phase, phase_t, last_nag = "WAIT_STOP", time.time(), time.time()
                elif not wrong_order_warned and _orders_without(scr.orders_text(origin), cur.entry_hts):
                    wrong_order_warned = True
                    alert.send(f"🚨 주문 목록에 주문이 있는데 목표가 {cur.entry_hts:,.2f}가 안 보입니다. "
                               f"다른 가격에 들어갔을 수 있으니 확인·취소하세요.")
                elif time.time() - phase_t > entry_wait_sec:
                    log("ENTRY_TIMEOUT", id=cur.signal_id)
                    if guard and guard.active:
                        park(scr, origin)
                    alert.send("⌛ 진입 대기 시간 끝 — 미체결 주문이 남아 있으면 직접 취소하세요.")
                    phase, cur, guard = "IDLE", None, None

            elif phase == "WAIT_STOP":
                if qty == 0:
                    phase = "DONE"
                elif f"{cur.sl_hts:.2f}" in scr.orders_text(origin).replace(",", "").replace(" ", ""):
                    log("STOP_CONFIRMED", sl=cur.sl_hts)
                    guard = None
                    alert.send(f"🛡 손절 예약 확인({cur.sl_hts:,.2f}). 이후 손절 이동·청산은 알림만 드립니다.")
                    phase = "HOLD"
                elif time.time() - last_nag > 30:
                    last_nag = time.time()
                    alert.send(f"🚨 손절 예약이 아직 안 보입니다! {COL_KO[cols['stop']]} {cur.sl_hts:,.2f}")

            if phase == "HOLD":
                if qty == 0:
                    phase = "DONE"
                elif sig is None or sig.signal_id != cur.signal_id:
                    if time.time() - last_nag > 30:
                        last_nag = time.time()
                        alert.send("🏁 봇이 이 포지션을 청산했습니다. HTS에서 직접 청산·주문 취소하세요.")
                elif abs(sig.sl_hts - cur.sl_hts) >= core.TICK:
                    alert.send(f"↕️ 봇 손절 이동: {cur.sl_hts:,.2f} → {sig.sl_hts:,.2f}. HTS 손절을 직접 정정하세요.")
                    log("SL_MOVE", old=cur.sl_hts, new=sig.sl_hts)
                    cur = sig

            if phase == "DONE":
                snap = scr.snapshot()
                r0, r1 = realized_at_entry, snap.get("realized")
                if r0 is not None and r1 is not None:
                    st.consecutive_losses = st.consecutive_losses + 1 if r1 < r0 else 0
                save_json(STATE_PATH, asdict(st))
                log("FLAT", realized_before=r0, realized_after=r1, consecutive_losses=st.consecutive_losses)
                alert.send(f"⬜ 포지션 0 확인. 남은 예약 주문이 있으면 직접 취소하세요. (실현손익 {r1})")
                phase, cur, guard = "IDLE", None, None

        w_ok, _w_why, w_origin = scr.window() if guard is not None and guard.active else (False, "", (0, 0))
        if phase in ("WAIT_FILL", "WAIT_STOP") and w_ok:
            guard.watch(scr, w_origin, ks, 1.0, alert)   # 1초 동안 0.25초 간격으로 마우스 아래 칸 확인
        else:
            time.sleep(1 if phase != "IDLE" else poll_sec)


def save_zero() -> None:
    """포지션 없고 실현손익 0일 때 1회: '0' 칸 견본 저장(윈도우 OCR이 '0' 한 글자를 못 읽을 때 대조용)."""
    import win
    scr = Screen(load_json(CALIB_PATH, {}))
    ok, why, origin = scr.window()
    if not ok:
        sys.exit(why)
    for k in ("qty", "pnl", "avg"):
        if f"{k}_tl" in scr.p:
            win.grab(scr._box(f"{k}_tl", f"{k}_br", origin)).save(os.path.join(HERE, f"zero_{k}.png"))
            print(f"저장: zero_{k}.png")
    print("화면에서 보유잔고 0 · 평균단가 0.00 · 실현손익 0 인 상태였는지 꼭 확인하세요.")


def report() -> None:
    """연습 기록의 SELFTEST 줄로 판독 성공률을 낸다."""
    tot = ok = 0
    for name in sorted(os.listdir(LOG_DIR)) if os.path.isdir(LOG_DIR) else []:
        if not name.endswith(".csv"):
            continue
        with open(os.path.join(LOG_DIR, name), encoding="utf-8-sig") as f:
            for row in csv.DictReader(f):
                if row["event"] != "SELFTEST":
                    continue
                d = json.loads(row["detail"])
                tot += 1
                ok += bool(d.get("window_ok") and d.get("ladder_ok") and d.get("price") is not None
                           and d.get("qty") is not None)
    print(f"판독 점검 {tot}회 중 정상 {ok}회 ({(ok / tot * 100) if tot else 0:.1f}%)")


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    if cmd == "calibrate":
        calibrate()
    elif cmd in ("practice", "confirm"):
        run(cmd)
    elif cmd == "report":
        report()
    elif cmd == "save-zero":
        save_zero()
    else:
        print(__doc__)
