#!/usr/bin/env python3
"""22:30 브리핑 '합산 노출' 줄 검증 — 네트워크·텔레그램 없이 실행.

  python3 tests/test_22h_exposure.py
"""
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import nasdaq_smart_signal as bot  # noqa: E402

PT = bot.PT_KRW


def krw(x):
    return f"{int(round(x)):,}"


def main() -> int:
    fails = []

    def chk(cond, msg):
        if not cond:
            fails.append(msg)
        print(("  ok   " if cond else "  FAIL ") + msg)

    # 1) 자리가 없으면 아무것도 붙이지 않는다(메시지 변화 0)
    chk(bot.night_exposure_block([]) == "", "빈 자리 → 빈 문자열")
    chk(bot.night_exposure_block([("낮장", 0.0), ("1D", None)]) == "", "0/None 손절폭 → 빈 문자열")

    # 2) 한 자리: 계약 수 1, '한 자리만' 경고 없음, 원화·배수 표기
    b1 = bot.night_exposure_block([("낮장(1H EMA60)", 90.0)])
    print(b1)
    chk("이 밤 노출 — 1계약" in b1, "한 자리 → '이 밤 노출 — 1계약'")
    chk("한 자리만" not in b1, "한 자리 → 1계약 경고 없음")
    chk(f"-{90}pt" in b1, "한 자리 → -90pt")
    chk(krw(90 * PT) in b1, "한 자리 → 원화 합계")
    chk(f"일일 한도(-{bot.DAILY_LOSS_LIMIT_KRW:,}원)의 {90 * PT / bot.DAILY_LOSS_LIMIT_KRW:.1f}배" in b1,
        "한 자리 → 일일 한도 배수")
    chk("주간 한도" in b1, "한 자리 → 주간 한도 배수")

    # 3) 세 자리(2026년 실제 예: 낮장 90 + 1D 800 + 1W 2,000)
    items = [("낮장(1H EMA60)", 90.0), ("일봉 스윙", 800.0), ("주봉 장기", 2_000.0)]
    b3 = bot.night_exposure_block(items)
    print(b3)
    total = 2_890
    chk("3자리 전부 체결 시 3계약" in b3, "세 자리 → '3자리 전부 체결 시 3계약'")
    chk(f"-{total}pt" in b3, "세 자리 → 합계 pt")
    chk(krw(total * PT) in b3, "세 자리 → 합계 원화")
    chk("한 자리만" in b3, "세 자리 → 1계약 경고")
    chk("손실한도" in b3 and "낮장·스윙·장기 제외" in b3, "세 자리 → 한도 사각지대 문구")
    chk(f"{total * PT / bot.WEEKLY_LOSS_LIMIT_KRW:.1f}배" in b3, "세 자리 → 주간 한도 배수")

    # 4) 2026-12-08 문구 개편: 두 함수는 남기고, 22:30 브리핑은 '선택 가이드' 블록을 쓴다
    src = open(os.path.join(ROOT, "nasdaq_smart_signal.py"), encoding="utf-8").read()
    chk("def margin_block" in src and "def night_exposure_block" in src, "margin_block·night_exposure_block 함수 유지")
    chk("💡 오늘 밤 선택 가이드" in src and "_guide_txt" in src, "22:30 브리핑은 새 선택 가이드 블록 사용")
    chk("night_exposure_block(_mg_items)" not in src, "22:30 브리핑에서 옛 합산 노출 블록 제거")

    print()
    if fails:
        print(f"실패 {len(fails)}건")
        return 1
    print("전체 통과")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
