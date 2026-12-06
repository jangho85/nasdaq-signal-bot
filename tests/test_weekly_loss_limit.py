#!/usr/bin/env python3
"""주간 손실한도 300만 → 450만 검증 — 네트워크·텔레그램 없이 실행.

15년 검증(2026-12-07): 주간 300만원(112pt)은 G1 단일 최대 손실(-90pt)보다 작아
한 거래로는 걸릴 수 없고, 15년 중 90주(14.4%)의 '평범한 2~3연패 주'에서 발동해
수익 상위 거래(2026-02-13 +510.8pt 등)를 잘랐다. 300만 → 450만: 15년 +2,829만·MDD 1,596만 개선,
최근 12개월 +1,814만. 일일 150만원은 그대로 둔다.

  python3 tests/test_weekly_loss_limit.py
"""
import os
import sys
from datetime import datetime

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import nasdaq_smart_signal as bot  # noqa: E402

KST = bot.KST
PASS, FAIL = [], []


def chk(cond, name, detail=""):
    (PASS if cond else FAIL).append(name)
    print(("  ✅ " if cond else "  ❌ ") + name + ("" if cond else "  " + str(detail)))


def _agg(krw, pts=0.0, n=1):
    return {"n": n, "w": 0, "l": n, "pts": pts, "krw": krw}


def run_circuit(week_krw, week_limit=None, day_krw=0):
    """주간(·일간) 실현손익을 정해 두고 check_loss_circuit 1회 실행 → (발송 메시지, 상태)."""
    sent = []
    state = {}
    saved = {k: getattr(bot, k) for k in ("realized_summary", "send_reliable", "save_bot_state")}
    old_limit = bot.WEEKLY_LOSS_LIMIT_KRW
    bot.realized_summary = lambda now: {"day": _agg(day_krw, day_krw / bot.PT_KRW),
                                        "week": _agg(week_krw, week_krw / bot.PT_KRW)}
    bot.send_reliable = lambda m, s, reply_markup=None: (sent.append(m), True)[1]
    bot.save_bot_state = lambda s: None
    if week_limit is not None:
        bot.WEEKLY_LOSS_LIMIT_KRW = week_limit
    try:
        bot.check_loss_circuit(state, datetime(2026, 12, 7, 23, 30, tzinfo=KST))
        return sent, state
    finally:
        for k, v in saved.items():
            setattr(bot, k, v)
        bot.WEEKLY_LOSS_LIMIT_KRW = old_limit


def main() -> int:
    chk(bot.WEEKLY_LOSS_LIMIT_KRW == 4_500_000, "기본값 4,500,000원", bot.WEEKLY_LOSS_LIMIT_KRW)
    chk(bot.DAILY_LOSS_LIMIT_KRW == 1_500_000, "일일 한도는 150만원 유지", bot.DAILY_LOSS_LIMIT_KRW)

    # 1) 이전 300만 한도라면 걸렸을 주(-320만) — 새 기본값에서는 잠기지 않는다
    sent, state = run_circuit(-3_200_000)
    chk(not sent and not state.get("risk_lock_week"), "주간 -320만: 450만 한도에서는 잠금 없음", (sent, state))

    # 2) 같은 주를 옛 300만 한도로 돌리면 잠겼다(변경의 효과 확인)
    sent_old, state_old = run_circuit(-3_200_000, week_limit=3_000_000)
    chk(bool(sent_old) and state_old.get("risk_lock_week"), "주간 -320만: 옛 300만 한도에서는 잠금(대조군)",
        (sent_old, state_old))

    # 3) 450만을 넘으면 경보 + 잠금, 문구의 한도도 450만
    sent2, state2 = run_circuit(-4_600_000)
    chk(len(sent2) == 1 and "주간 손실 한도 도달" in sent2[0], "주간 -460만: 경보 1건", sent2)
    chk(bool(sent2) and "-4,500,000원" in sent2[0], "경보 문구에 -4,500,000원", sent2)
    chk(state2.get("risk_lock_week") is not None and state2.get("circuit_week") is not None,
        "주간 잠금 키 기록", state2)

    # 4) 일일 한도는 그대로 150만에서 작동
    dsent, dstate = run_circuit(0, day_krw=-1_600_000)
    chk(any("일일 손실 한도 도달" in m for m in dsent) and dstate.get("risk_lock_day"),
        "일일 -160만: 150만 한도에서 잠금(변경 없음)", dsent)
    chk(not any("주간 손실 한도 도달" in m for m in dsent), "주간 한도는 이 금액에서 반응하지 않음", dsent)

    # 5) 설정 경로·문서 일치
    src = open(os.path.join(ROOT, "nasdaq_smart_signal.py"), encoding="utf-8").read()
    chk('_cfg_int("WEEKLY_LOSS_LIMIT_KRW", 4_500_000)' in src, "config.json 재정의 경로 유지(_cfg_int 4,500,000)")
    chk("3_000_000" not in src, "코드에 3_000_000 기본값 잔존 없음")
    readme = open(os.path.join(ROOT, "README.md"), encoding="utf-8").read()
    chk("| `WEEKLY_LOSS_LIMIT_KRW` | 4500000 |" in readme, "README 기본값 표 갱신")

    print(f"\n결과: {len(PASS)} PASS / {len(FAIL)} FAIL")
    return 1 if FAIL else 0


if __name__ == "__main__":
    raise SystemExit(main())
