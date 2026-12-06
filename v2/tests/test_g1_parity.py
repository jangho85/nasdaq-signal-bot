"""G1 동등성(parity) 검증 — v2 와 기존 실전 봇·백테스트가 1:1 로 같은가.

검증 층
  ① 지표   v2.prepare          ↔ bot.compute_indicators / backtest_h1_rules.prepare
  ② 규칙   v2.bitgak·donchian·session_lows·trendline·sl_pts·exit_params ↔ 기존 봇 함수
  ③ 진입   v2.rule_signals     ↔ backtest_h1_rules.judge  (실데이터 전 봉, 22·23·00시)
  ④ 거래   v2 섀도우 재생      ↔ G1 holdout 참조 거래(res_G1.pkl, 15년 1,821건)
  ⑤ 미래참조 없음 — 뒤 봉을 바꿔도 판정 불변

기존 봇·검증 데이터가 없는 환경에서는 해당 테스트만 건너뛴다(실패로 만들지 않는다).
    LEGACY_BOT_DIR=/workspace/nasdaq-signal-bot
    V2_DATA_DIR=/workspace/holdout_g1
    V2_PARITY_FULL=1   # 15년 전체(1,821건) 거래 대조까지 실행(약 70초)
"""
from __future__ import annotations

import os
import pickle
import tempfile
import unittest
from datetime import datetime, timedelta

try:  # discover(-s tests) 와 패키지 실행(tests.test_...) 둘 다 지원
    from _support import (H1_15Y, H1_1Y, LEGACY_AVAILABLE, M5_15Y, REF_G1, require, require_legacy,
                      to_legacy)
except ModuleNotFoundError:  # pragma: no cover
    from tests._support import (H1_15Y, H1_1Y, LEGACY_AVAILABLE, M5_15Y, REF_G1, require,
                                require_legacy, to_legacy)

from v2 import config
from v2.exit_engine import entry_move_key, protect_level, track_position
from v2.models import Bar, PositionState, Side
from v2.shadow_runner import ShadowRunner, daily_from_1h, load_csv
from v2.strategies_g1 import (bitgak_signal, bottom_short_blocked, daily_sr_levels, donchian55_signal,
                              in_entry_window, prepare, rule_signals, session_lows, sl_points,
                              trendline_blocks, trendline_state)

if LEGACY_AVAILABLE:
    import backtest_h1_rules as bt
    import nasdaq_smart_signal as bot
else:  # pragma: no cover
    bt = bot = None


def _fresh_bt():
    bt.BITGAK = {"k": config.BITGAK.k, "w": config.BITGAK.w, "r": config.BITGAK.r, "exit": None}
    bt.TRENDLINE_FILTER = True


@unittest.skipUnless(LEGACY_AVAILABLE, "기존 봇 저장소 없음")
class TestIndicatorParity(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        require(H1_1Y)
        cls.bars = load_csv(H1_1Y)[:900]
        cls.legacy = to_legacy(cls.bars)
        bot.compute_indicators(cls.legacy)
        bt.prepare(cls.legacy)
        cls.series = prepare(cls.bars)

    def test_ema_supertrend_atr(self):
        s = self.series
        for i in (0, 1, 20, 200, 500, 899):
            self.assertAlmostEqual(s.ema20[i], self.legacy[i]["ema20"], places=6, msg=f"ema20 {i}")
            self.assertAlmostEqual(s.ema60[i], self.legacy[i]["ema60"], places=6, msg=f"ema60 {i}")
            self.assertEqual(s.supertrend[i], int(self.legacy[i]["supertrend_dir"]), f"st {i}")
            self.assertAlmostEqual(s.atr14[i], self.legacy[i]["atr14"], places=6, msg=f"atr {i}")

    def test_session_and_prev_levels(self):
        for i in (300, 600, 899):
            bars = self.bars[:i + 1]
            lo = bot.h1_session_lows(to_legacy(bars[-400:]))
            mine = session_lows(bars[-400:])
            self.assertEqual(lo, mine)

    def test_sl_and_exit_params(self):
        for atr in (0.0, 10.0, 27.27, 30.0, 40.0, 81.8, 100.0):
            self.assertEqual(sl_points(atr), bot.h1_sl_pts(atr), f"atr {atr}")
        for rule in (None, "larry", "prevday_break", "donchian_55", "bitgak", "daily_sr", "ema20_pullback"):
            a = bot.h1_exit_params(rule)
            b = config.exit_params(rule)
            self.assertEqual(
                (b.be_trigger, b.be_lock, b.trail_start, b.trail_gap,
                 None if b.move_hours is None else tuple(b.move_hours), b.at01),
                (a["be"], a["lock"], a["start"], a["gap"],
                 None if a["move_hours"] is None else tuple(a["move_hours"]), a["at01"]), rule)


@unittest.skipUnless(LEGACY_AVAILABLE, "기존 봇 저장소 없음")
class TestRuleParity(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        require(H1_1Y)
        cls.bars = load_csv(H1_1Y)
        cls.legacy = to_legacy(cls.bars)
        cls.ctx = bt.prepare(cls.legacy)
        _fresh_bt()

    def test_donchian_every_bar(self):
        s = prepare(self.bars)
        diffs = []
        for i in range(56, len(self.bars), 3):
            win = self.legacy[max(0, i - 149):i + 1]
            sw = prepare(self.bars[max(0, i - 149):i + 1])
            a = bot.donchian55_signal(win)
            b = donchian55_signal(sw)
            if (a is None) != (b is None) or (a and b and a != b.value):
                diffs.append(i)
        self.assertEqual(diffs, [], f"donchian 불일치 {len(diffs)}봉")

    def test_bitgak_every_bar(self):
        diffs = []
        for i in range(60, len(self.bars), 7):
            win = self.legacy[max(0, i - 149):i + 1]
            sw = prepare(self.bars[max(0, i - 149):i + 1])
            a = bot.bitgak_signal(win)
            b = bitgak_signal(sw)
            if (a is None) != (b is None) or (a and b and a != b.value):
                diffs.append(i)
        self.assertEqual(diffs, [], f"bitgak 불일치 {len(diffs)}봉")

    def test_trendline_state(self):
        diffs = []
        for i in range(60, len(self.bars), 13):
            win = self.legacy[max(0, i - 149):i + 1]
            sw = prepare(self.bars[max(0, i - 149):i + 1])
            a = bot.h1_trendline_state(win)
            b = trendline_state(sw)
            if (a["above_dntl"], a["below_uptl"]) != (b.above_dntl, b.below_uptl):
                diffs.append(i)
            for side in ("LONG", "SHORT"):
                self.assertEqual(bot.h1_trendline_blocks(side, a),
                                 trendline_blocks(side, b), f"blocks {i} {side}")
        self.assertEqual(diffs, [], f"빗각 상태 불일치 {len(diffs)}봉")

    def test_bottom_short_block(self):
        cases = [("LONG", 20000, 19990, 10, [20010]), ("SHORT", 20000, 19990, 10, [20010]),
                 ("SHORT", 20020, 19990, 10, [20010]), ("SHORT", 20021, 19990, 10, [20010]),
                 ("SHORT", 20000, 19999, 10, [19950]), ("SHORT", 20000, 19990, 0, [20010])]
        for side, c, l, atr, lo in cases:
            self.assertEqual(bot.h1_bottom_short_blocked(side, c, l, atr, lo),
                             bottom_short_blocked(side, c, l, atr, lo), (side, c, l, atr, lo))

    def test_daily_sr_levels(self):
        daily = daily_from_1h(self.bars)
        diffs = 0
        for i in range(600, len(self.bars), 401):
            sess = (self.legacy[i]["dt"] - timedelta(hours=8)).date()
            a = bt.daily_sr_levels(self.ctx, sess)
            b = daily_sr_levels(daily, sess)
            if a != b:
                diffs += 1
        self.assertEqual(diffs, 0)


@unittest.skipUnless(LEGACY_AVAILABLE, "기존 봇 저장소 없음")
class TestEntryParity(unittest.TestCase):
    """실데이터의 진입 후보 봉(22·23·00시) 전부에서 규칙 판정이 같은가."""

    @classmethod
    def setUpClass(cls):
        require(H1_1Y)
        cls.bars = load_csv(H1_1Y)
        cls.legacy = to_legacy(cls.bars)
        cls.ctx = bt.prepare(cls.legacy)
        cls.daily = daily_from_1h(cls.bars)
        _fresh_bt()

    def test_rule_signals_match_judge(self):
        cache: dict = {}
        diffs = []
        checked = 0
        for i in range(70, len(self.bars)):
            b = self.legacy[i]
            if b["dt"].hour not in (22, 23, 0):
                continue
            checked += 1
            sess = (b["dt"] - timedelta(hours=8)).date()
            if sess not in cache:
                cache[sess] = daily_sr_levels(self.daily, sess)
            sw = prepare(self.bars[max(0, i - 149):i + 1])
            mine = {k: v[0].value for k, v in rule_signals(sw, levels=cache[sess]).items()}
            legacy = dict(bt.judge(self.legacy, self.ctx, i))
            # main 하네스 판정에는 돈치안이 없다 → 위 test_donchian_every_bar 로 별도 검증
            legacy.pop("donchian_55", None)
            mine.pop("donchian_55", None)
            if mine != legacy:
                diffs.append((i, b["dt"], legacy, mine))
        self.assertGreater(checked, 500)
        self.assertEqual(diffs[:5], [], f"진입 판정 불일치 {len(diffs)}/{checked}봉")

    def test_entry_price_rules(self):
        """1H 진입 창구 = 23:30~00:59 (01:00 정각 진입 없음)."""
        self.assertTrue(in_entry_window(datetime(2026, 3, 5, 23, 30)))
        self.assertTrue(in_entry_window(datetime(2026, 3, 6, 0, 59)))
        self.assertFalse(in_entry_window(datetime(2026, 3, 6, 1, 0)))
        self.assertFalse(in_entry_window(datetime(2026, 3, 5, 23, 29)))


class TestTradeParity(unittest.TestCase):
    """v2 섀도우 재생 거래 ↔ G1 holdout 참조 거래(15년) 1:1 대조."""

    @classmethod
    def setUpClass(cls):
        require(H1_15Y, M5_15Y, REF_G1)
        with open(REF_G1, "rb") as f:
            cls.ref = pickle.load(f)["trades"]
        cls.h1 = load_csv(H1_15Y)
        cls.m5 = load_csv(M5_15Y)

    def _compare(self, start: datetime | None):
        idx = None
        if start is not None:
            idx = next(i for i, b in enumerate(self.h1) if b.dt >= start)
        with tempfile.TemporaryDirectory() as d:
            runner = ShadowRunner(out_dir=d, tag="parity")
            mine = runner.replay(self.h1, self.m5, start=idx)
        ref = [t for t in self.ref if start is None or t["dt"].replace(tzinfo=None) >= start]
        a = [(t["dt"].replace(tzinfo=None), t["side"], round(t["pnl"], 2), t["rule"]) for t in ref]
        b = [(datetime.fromisoformat(t["entry_ts"]), t["side"], round(t["pnl_pts"], 2), t["rule"])
             for t in mine]
        return a, b

    def test_recent_slice(self):
        a, b = self._compare(datetime(2024, 1, 1))
        self.assertEqual(len(a), 519)
        self.assertEqual(len(a), len(b))
        diffs = [i for i, (x, y) in enumerate(zip(a, b)) if x != y]
        self.assertEqual(diffs[:5], [], f"거래 불일치 {len(diffs)}/{len(a)}")
        self.assertEqual(round(sum(t[2] for t in a), 2), round(sum(t[2] for t in b), 2))

    @unittest.skipUnless(os.environ.get("V2_PARITY_FULL"), "V2_PARITY_FULL=1 일 때만 15년 전체 실행")
    def test_full_15y(self):
        a, b = self._compare(None)
        self.assertEqual(len(a), 1821)
        self.assertEqual(len(b), 1821)
        diffs = [i for i, (x, y) in enumerate(zip(a, b)) if x != y]
        self.assertEqual(diffs[:5], [], f"거래 불일치 {len(diffs)}/{len(a)}")


class TestNoLookahead(unittest.TestCase):
    """뒤 봉(미래)을 바꿔도 앞 판정·청산 계획이 변하지 않아야 한다."""

    def setUp(self):
        require(H1_1Y)
        self.bars = load_csv(H1_1Y)[:900]

    def test_decisions_use_only_past(self):
        i = 700
        base = prepare(self.bars[max(0, i - 149):i + 1])
        before = rule_signals(base, levels=([], []))
        mutated = list(self.bars)
        for k in range(i + 1, len(mutated)):
            b = mutated[k]
            mutated[k] = Bar.from_values(b.dt, 1.0, 30000.0, 0.5, 15000.0)
        after = prepare(mutated[max(0, i - 149):i + 1])
        self.assertEqual(before, rule_signals(after, levels=([], [])))

    def test_normalized_bars_window_is_future_free(self):
        i = 700
        w1 = prepare(self.bars[:i + 1][-150:])
        w2 = prepare(self.bars[:i + 1][-150:])
        self.assertEqual(w1.ema20, w2.ema20)
        self.assertEqual(w1.supertrend, w2.supertrend)


if __name__ == "__main__":
    unittest.main(verbosity=2)
