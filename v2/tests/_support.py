"""테스트 공통 지원 — 경로·실데이터 픽스처·레거시 봇 접근.

parity 테스트는 기존 실전 봇(`/workspace/nasdaq-signal-bot`)과 그 백테스트 하네스를
읽기 전용으로 불러 비교한다. 저장소 위치가 다르면 환경변수로 지정한다.
    LEGACY_BOT_DIR=/path/to/nasdaq-signal-bot
"""
from __future__ import annotations

import os
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

KST = timezone(timedelta(hours=9))
LEGACY_DIR = Path(os.environ.get("LEGACY_BOT_DIR", "/workspace/nasdaq-signal-bot"))
DATA_DIR = Path(os.environ.get("V2_DATA_DIR", "/workspace/holdout_g1"))
H1_15Y = DATA_DIR / "work_a" / "nq15_1h.csv"
M5_15Y = DATA_DIR / "work_a" / "nq15_5m_win.csv"
REF_G1 = DATA_DIR / "res_G1.pkl"
H1_1Y = Path(os.environ.get("V2_H1_1Y", "/workspace/holdout_pkg4/nq_1h_1y.csv"))


def _add_legacy_path() -> bool:
    if not (LEGACY_DIR / "nasdaq_smart_signal.py").exists():
        return False
    for p in (str(LEGACY_DIR), str(LEGACY_DIR / "tests")):
        if p not in sys.path:
            sys.path.insert(0, p)
    return True


LEGACY_AVAILABLE = _add_legacy_path()


def require_legacy() -> None:
    if not LEGACY_AVAILABLE:
        raise unittest.SkipTest(f"기존 봇 저장소가 없습니다: {LEGACY_DIR}")


def require(*paths: Path) -> None:
    missing = [str(p) for p in paths if not p.exists()]
    if missing:
        raise unittest.SkipTest(f"검증 데이터가 없습니다: {missing}")


def to_legacy(bars) -> list[dict]:
    """v2 Bar → 기존 봇 dict(dt 는 KST tz-aware)."""
    out = []
    for b in bars:
        d = b.as_mapping() if hasattr(b, "as_mapping") else dict(b)
        dt = d["dt"]
        out.append({**d, "dt": dt.replace(tzinfo=KST) if dt.tzinfo is None else dt})
    return out


def naive(dt: datetime) -> datetime:
    return dt.replace(tzinfo=None) if dt.tzinfo else dt
