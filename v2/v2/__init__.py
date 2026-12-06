"""나스닥 시그널 봇 v2 — G1 독립 모듈 패키지.

기존 실전 봇(`/workspace/nasdaq-signal-bot`)은 수정하지 않는다. v2 는 같은 규칙을
순수 함수로 다시 구현하고, 기존 봇·백테스트와 1:1 동등성(parity)을 테스트로 고정한다.

모듈
  config           상수·창구 시간·규칙별 청산 파라미터
  models           Bar · Signal · PositionState · ExecutionRecord · AccountState
  strategies_g1    G1 진입 5종 + 바닥 숏 차단 + 손절폭(순수 함수)
  exit_engine      봉 마감 기준 본절·추적·01:00 정리 엔진
  risk_and_tools   선배치 계산기 · 동적 사이징 · 슬리피지 감사 · 진행률 바
  shadow_runner    로그만 남기는 섀도우 실행기(주문·텔레그램 없음)
"""
from __future__ import annotations

__version__ = "2.0.0-g1"
__all__ = ["config", "models", "strategies_g1", "exit_engine", "risk_and_tools", "shadow_runner"]
