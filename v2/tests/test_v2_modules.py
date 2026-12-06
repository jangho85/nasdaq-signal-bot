"""v2 모듈 전수 단위 테스트 — PreOrder · DynamicSizer · ExecutionAuditor · ProgressBar · ShadowRunner
+ 청산 엔진(봉 마감 기준)과 데이터 모델.

실행:
    cd /workspace/nasdaq-bot-v2 && python3 -m unittest discover -s tests -v
"""
from __future__ import annotations

import json
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path

try:  # discover(-s tests) 와 패키지 실행(tests.test_...) 둘 다 지원
    from _support import ROOT  # noqa: F401  (sys.path 설정)
except ModuleNotFoundError:  # pragma: no cover
    from tests._support import ROOT  # noqa: F401

from v2 import config
from v2.exit_engine import (at01_cleanup_due, closed_bar_start, entry_move_key, init_position,
                            protect_level, simulate_exit, track_position)
from v2.models import AccountState, Bar, ExecutionRecord, PositionState, Side, Signal
from v2.risk_and_tools import (DynamicSizer, ExecutionAuditor, compute_pre_order_levels,
                               format_progress_bar, progress_of)
from v2.shadow_runner import ShadowRunner, load_csv
from v2.strategies_g1 import (Candidate, daily_sr_levels, donchian55_signal, evaluate_g1, make_signal,
                              prepare, session_lows, sl_points)

KST_START = datetime(2026, 3, 1, 0, 0)


def B(dt, o, h, l, c):
    return Bar.from_values(dt, o, h, l, c)


def flat_series(n=160, price=21000.0, start=KST_START):
    return [B(start + timedelta(hours=i), price, price + 5, price - 5, price) for i in range(n)]


def daily_sr_signal(entry=21000.0, stop=20950.0, session="2026-03-05"):
    return Signal(rule="daily_sr", side=Side.LONG, entry=entry, stop=stop, stop_pts=abs(entry - stop),
                  atr=45.0, bar_dt=datetime(2026, 3, 4, 22), session_date=session)


def larry_signal(entry=21000.0, stop=20950.0, direction="LONG", session="2026-03-05", sid="t1"):
    return Signal(rule="larry", side=Side(direction), entry=entry, stop=stop, stop_pts=abs(entry - stop),
                  atr=45.0, bar_dt=datetime(2026, 3, 4, 22), session_date=session, signal_id=sid)


class TestModels(unittest.TestCase):
    def test_bar_validation_and_properties(self):
        b = B(datetime(2026, 3, 2, 22), 100, 105, 95, 104)
        self.assertEqual(b.range, 10)
        self.assertEqual(b.body, 4)
        self.assertEqual(b.session.isoformat(), "2026-03-02")
        self.assertTrue(b.is_bull)
        with self.assertRaises(ValueError):
            B(datetime(2026, 3, 2, 22), 100, 90, 95, 104)   # high < low
        with self.assertRaises(ValueError):
            B(datetime(2026, 3, 2, 22), 100, float("nan"), 95, 104)

    def test_side(self):
        self.assertEqual(Side.parse("long"), Side.LONG)
        self.assertEqual(Side.LONG.sign, 1.0)
        self.assertEqual(Side.SHORT.sign, -1.0)
        self.assertEqual(Side.SHORT.badge, "🔴 숏")
        with self.assertRaises(ValueError):
            Side.parse("up")

    def test_signal_properties(self):
        sig = larry_signal(entry=21000, stop=20950)
        self.assertEqual(sig.risk_krw, 50 * config.NQ_POINT_KRW)
        self.assertTrue(sig.overnight)
        self.assertFalse(config.is_overnight("daily_sr"))
        self.assertEqual(sig.exit_params, config.EXIT_TREND)

    def test_position_protected(self):
        pos = PositionState(signal=larry_signal(), stop=20950.0, peak=21000.0)
        self.assertFalse(pos.protected)
        pos.stop = 21005.0
        self.assertTrue(pos.protected)

    def test_account_state(self):
        acc = AccountState(equity_krw=10_000_000)
        self.assertEqual(acc.drawdown_pct, 0.0)
        acc.equity_krw = 9_000_000
        self.assertAlmostEqual(acc.drawdown_pct, 0.10)
        acc.apply_result(-100_000)
        self.assertEqual(acc.high_water_krw, 10_000_000)   # 고점은 손익으로만 오른다
        acc.apply_result(1_500_000)
        self.assertEqual(acc.high_water_krw, 10_400_000)


class TestExitEngine(unittest.TestCase):
    def test_protect_level(self):
        p = config.EXIT_TREND
        self.assertIsNone(protect_level(Side.LONG, 100, 149.75, p))
        self.assertEqual(protect_level(Side.LONG, 100, 150, p), 105.0)
        self.assertEqual(protect_level(Side.LONG, 100, 350, p), 250.0)
        self.assertEqual(protect_level(Side.SHORT, 21000, 20799.75, p), 20899.75)  # +200.25 → trail
        self.assertEqual(protect_level(Side.SHORT, 21000, 20950, p), 20995.0)     # +50 → 본절
        self.assertIsNone(protect_level(Side.SHORT, 21000, 20951, p))

    def test_entry_move_key(self):
        sig_bar = datetime(2026, 3, 5, 22)
        self.assertEqual(entry_move_key(datetime(2026, 3, 5, 23, 30), sig_bar, "larry"),
                         datetime(2026, 3, 5, 23, 0))
        self.assertEqual(entry_move_key(datetime(2026, 3, 6, 0, 0), datetime(2026, 3, 5, 23), "larry"),
                         datetime(2026, 3, 5, 23, 0))
        # daily_sr 은 신호 봉을 기록 → 00:00(23시봉 마감)에 첫 이동
        self.assertEqual(entry_move_key(datetime(2026, 3, 5, 23, 30), sig_bar, "daily_sr"), sig_bar)

    def test_closed_bar_start(self):
        self.assertEqual(closed_bar_start(datetime(2026, 3, 6, 1, 0, 30)), datetime(2026, 3, 6, 0, 0))
        self.assertEqual(closed_bar_start(datetime(2026, 3, 5, 23, 59)), datetime(2026, 3, 5, 22, 0))

    def test_no_mid_bar_move(self):
        """12/4 사례 — 봉 중간 고점으로 본절을 올리지 않는다(PR #31)."""
        pos = PositionState(signal=larry_signal(entry=27451.5, stop=27401.5), stop=27401.5,
                            peak=27451.5, last_move_bar=datetime(2026, 12, 3, 23, 0))
        t = datetime(2026, 12, 4, 0, 15, 30)
        r = track_position(pos, t, 27515.0, [B(t.replace(second=0), 27485, 27515.5, 27480, 27515)])
        self.assertIsNone(r.exit_price)
        self.assertEqual(r.moves, ())
        self.assertEqual(pos.stop, 27401.5)
        self.assertEqual(pos.peak, 27515.5)
        t2 = datetime(2026, 12, 4, 0, 20, 30)
        r = track_position(pos, t2, 27439.0, [B(t2.replace(second=0), 27470, 27470, 27438, 27439)])
        self.assertIsNone(r.exit_price)
        self.assertEqual(pos.stop, 27401.5)

    def test_move_at_bar_close_then_check(self):
        """01:00 — 00시봉 마감 뒤 본절 이동, 그 뒤 현재 봉은 새 손절로 판정."""
        pos = PositionState(signal=larry_signal(entry=27451.5, stop=27401.5), stop=27401.5,
                            peak=27515.5, last_move_bar=datetime(2026, 12, 3, 23, 0))
        t = datetime(2026, 12, 4, 1, 0, 30)
        bars = [B(datetime(2026, 12, 4, 0, 59), 27600, 27635, 27598, 27613),
                B(datetime(2026, 12, 4, 1, 0), 27612.5, 27620, 27610, 27615)]
        r = track_position(pos, t, 27615.0, bars)
        self.assertEqual([(m.kind, m.old, m.new) for m in r.moves], [("be", 27401.5, 27456.5)])
        self.assertEqual(pos.last_move_bar, datetime(2026, 12, 4, 0, 0))
        self.assertIsNone(r.exit_price)
        # 같은 봉 재처리 없음
        r2 = track_position(pos, t + timedelta(seconds=40), 27615.0, [])
        self.assertEqual(r2.moves, ())

    def test_stop_first_in_closed_bar(self):
        pos = PositionState(signal=larry_signal(entry=27451.5, stop=27401.5), stop=27401.5,
                            peak=27560.0, last_move_bar=datetime(2026, 12, 3, 23, 0))
        bars = [B(datetime(2026, 12, 4, 0, 59), 27420, 27425, 27400, 27405)]
        r = track_position(pos, datetime(2026, 12, 4, 1, 0, 30), 27405.0, bars)
        self.assertEqual(r.exit_price, 27401.5)
        self.assertEqual(r.moves, ())

    def test_move_then_exit_on_new_stop(self):
        pos = PositionState(signal=larry_signal(entry=27451.5, stop=27401.5), stop=27401.5,
                            peak=27515.5, last_move_bar=datetime(2026, 12, 3, 23, 0))
        bars = [B(datetime(2026, 12, 4, 0, 59), 27500, 27510, 27490, 27495),
                B(datetime(2026, 12, 4, 1, 0), 27470, 27472, 27440, 27445)]
        r = track_position(pos, datetime(2026, 12, 4, 1, 0, 30), 27445.0, bars)
        self.assertEqual(pos.stop, 27456.5)
        self.assertEqual(r.exit_price, 27456.5)

    def test_gap_exit_uses_open(self):
        pos = PositionState(signal=larry_signal(entry=27451.5, stop=27401.5), stop=27401.5,
                            peak=27451.5, last_move_bar=datetime(2026, 12, 3, 23, 0))
        bars = [B(datetime(2026, 12, 4, 1, 0), 27300, 27310, 27290, 27300)]
        r = track_position(pos, datetime(2026, 12, 4, 1, 0, 30), 27300.0, bars)
        self.assertEqual(r.exit_price, 27300.0)

    def test_at01_cleanup_due(self):
        pos = PositionState(signal=daily_sr_signal(), stop=20950.0, peak=21000.0)
        self.assertTrue(at01_cleanup_due(datetime(2026, 3, 6, 2, 0), pos))
        pos.stop = 21005.0
        self.assertFalse(at01_cleanup_due(datetime(2026, 3, 6, 2, 0), pos))   # 본절 도달 → 유지
        pos.stop = 20950.0
        self.assertFalse(at01_cleanup_due(datetime(2026, 3, 6, 0, 30), pos))  # 00:30 이른 정리 금지
        self.assertFalse(at01_cleanup_due(datetime(2026, 3, 6, 8, 0), pos))   # 08:00 이후 소급 정리 없음
        self.assertFalse(at01_cleanup_due(datetime(2026, 3, 6, 2, 0), pos, {"2026-03-05"}))
        pos_l = PositionState(signal=larry_signal(), stop=20950.0, peak=21000.0)
        self.assertFalse(at01_cleanup_due(datetime(2026, 3, 6, 2, 0), pos_l))  # 오버나잇 규칙 제외

    def test_simulate_exit_trend_move_window(self):
        start = datetime(2026, 3, 5, 0)
        # 23시봉(00:00 마감)에서 +200을 넘겨도 00시봉(01:00 마감)에만 이동? → 23시봉도 창구다
        bars = [
            B(start.replace(hour=23), 21000, 21010, 20990, 21000),
            B(start + timedelta(days=1), 21000, 21260, 20990, 21255),
            B(start + timedelta(days=1, hours=1), 21255, 21260, 21180, 21190),
            B(start + timedelta(days=1, hours=2), 21190, 21200, 21100, 21150),
        ]
        res = simulate_exit(bars, 0, Side.LONG, 21000.0, 20950.0, config.EXIT_TREND)
        # 00시봉 마감에 peak 21260 → 21160 추적, 다음 봉에서 21100 < 21160 → 21160 청산
        self.assertEqual(res.exit_price, 21160.0)
        self.assertEqual(res.reason, "stop")
        self.assertEqual(res.pnl_pts, 160.0)
        self.assertTrue(res.moves and res.moves[0].kind == "trail")

    def test_simulate_exit_at01(self):
        bars = [B(datetime(2026, 3, 6, 0), 21000, 21010, 20990, 21000),
                B(datetime(2026, 3, 6, 1), 21000, 21020, 20980, 20990)]
        res = simulate_exit(bars, 0, Side.LONG, 21000.0, 20950.0, config.EXIT_DEFAULT)
        self.assertEqual(res.reason, "at01")
        self.assertEqual(res.exit_price, 21000.0)
        self.assertEqual(res.pnl_pts, 0.0)

    def test_simulate_exit_gap(self):
        bars = [B(datetime(2026, 3, 5, 23), 21000, 21010, 20990, 21000),
                B(datetime(2026, 3, 6, 0), 20900, 20905, 20890, 20895)]
        res = simulate_exit(bars, 1, Side.LONG, 21000.0, 20950.0, config.EXIT_TREND)
        self.assertEqual(res.exit_price, 20900.0)
        self.assertEqual(res.pnl_pts, -100.0)


class TestPreOrder(unittest.TestCase):
    def _flat(self, n=130, last_dt=datetime(2026, 3, 5, 22), price=21000.0):
        start = last_dt - timedelta(hours=n - 1)
        return [B(start + timedelta(hours=i), price, price + 5, price - 5, price) for i in range(n)]

    def test_window_2330_watch_levels(self):
        bars = self._flat()
        self.assertEqual(bars[-1].dt, datetime(2026, 3, 5, 22))
        plan = compute_pre_order_levels(prepare(bars), datetime(2026, 3, 5, 23, 25),
                                        rules=("larry", "donchian_55"))
        self.assertEqual(plan.window, "23:30")
        self.assertTrue(plan.bar_closed)
        self.assertFalse(plan.ready)
        rules = {x.rule for x in plan.watch}
        self.assertIn("larry", rules)
        self.assertIn("donchian_55", rules)
        lv = [x for x in plan.watch if x.rule == "larry"]
        prev = bars[-2]
        self.assertAlmostEqual(lv[0].trigger, bars[-1].open + 0.5 * prev.range, places=2)
        self.assertTrue(all(x.exact for x in lv))
        dn = [x for x in plan.watch if x.rule == "donchian_55"]
        self.assertAlmostEqual(dn[0].trigger, max(b.high for b in bars[-55:]), places=2)

    def test_window_0000_partial(self):
        bars = self._flat()
        partial = B(datetime(2026, 3, 5, 23), 21030, 21040, 21020, 21035)
        plan = compute_pre_order_levels(prepare(bars), datetime(2026, 3, 5, 23, 55),
                                        rules=("larry",), partial_bar=partial)
        self.assertEqual(plan.window, "00:00")
        self.assertFalse(plan.bar_closed)
        lv = [x for x in plan.watch if x.rule == "larry"]
        self.assertTrue(lv and not lv[0].exact)
        self.assertAlmostEqual(lv[0].trigger, 21030 + 0.5 * bars[-1].range, places=2)

    def test_ready_when_signal_fires(self):
        bars = self._flat(120, last_dt=datetime(2026, 3, 5, 21))
        hh = max(b.high for b in bars[-55:])
        bars = bars + [B(datetime(2026, 3, 5, 22), hh, hh + 30, hh - 5, hh + 25)]
        plan = compute_pre_order_levels(prepare(bars), datetime(2026, 3, 5, 23, 25),
                                        rules=("donchian_55",))
        self.assertEqual(plan.window, "23:30")
        self.assertTrue(plan.ready, plan.text())
        self.assertEqual(plan.ready[0].rule, "donchian_55")
        self.assertFalse([x for x in plan.watch if x.rule == "donchian_55"])

    def test_next_window_morning(self):
        bars = self._flat(130, last_dt=datetime(2026, 3, 5, 2))
        plan = compute_pre_order_levels(prepare(bars), datetime(2026, 3, 5, 12, 0))
        self.assertEqual(plan.window, "23:30")
        self.assertEqual(plan.at, datetime(2026, 3, 5, 23, 30))


class TestDynamicSizer(unittest.TestCase):
    def setUp(self):
        self.sz = DynamicSizer()

    def test_tiers(self):
        self.assertEqual(self.sz.decide(10_000_000, 10_000_000).label, "1 NQ")
        d = self.sz.decide(10_000_000, 9_400_000)
        self.assertEqual((d.label, d.tier, d.mnq_units), ("5 MNQ", 1, 5))
        d = self.sz.decide(10_000_000, 8_900_000)
        self.assertEqual((d.label, d.tier, d.mnq_units), ("3 MNQ", 2, 3))

    def test_macro_half(self):
        sz = DynamicSizer(macro_days={"2026-03-20"})
        d = sz.decide(10_000_000, 10_000_000, day="2026-03-20")
        self.assertEqual((d.mnq_units, d.macro_factor), (5, 0.5))
        d2 = sz.decide(10_000_000, 9_400_000, day="2026-03-20")
        self.assertEqual(d2.mnq_units, 2)      # 5 × 0.5 = 2.5 → 내림
        self.assertEqual(d2.point_krw, 2 * config.MNQ_POINT_KRW)

    def test_recovery_hysteresis(self):
        # 1단계(5 MNQ)에서 고점 4.6% 아래로는 복귀하지 않는다(4% 이하라야)
        self.assertEqual(self.sz.decide(10_000_000, 9_590_000, prev_tier=1).tier, 1)
        self.assertEqual(self.sz.decide(10_000_000, 9_600_000, prev_tier=1).tier, 0)
        # 2단계 → 1단계는 9% 이하일 때
        self.assertEqual(self.sz.decide(10_000_000, 9_050_000, prev_tier=2).tier, 2)   # 9.5% > 9%
        self.assertEqual(self.sz.decide(10_000_000, 9_200_000, prev_tier=2).tier, 1)   # 8.0% <= 9%

    def test_risk(self):
        d = self.sz.decide(10_000_000, 9_400_000)
        self.assertEqual(d.risk_krw(30), 5 * config.MNQ_POINT_KRW * 30)
        self.assertAlmostEqual(d.nq_equiv, 0.5)


class TestExecutionAuditor(unittest.TestCase):
    def test_slippage_sign(self):
        aud = ExecutionAuditor()
        long_sig = larry_signal(entry=21000.0)
        aud.register_signal(long_sig, key="a")
        rec = aud.log_fill(21001.0, key="a", ts=datetime(2026, 3, 5, 23, 31))
        self.assertEqual(rec.slippage_pts, 1.0)
        self.assertEqual(rec.slippage_krw, config.NQ_POINT_KRW)
        short_sig = Signal(rule="bitgak", side=Side.SHORT, entry=21000.0, stop=21050.0, stop_pts=50.0,
                           atr=45.0, bar_dt=datetime(2026, 3, 6, 23), session_date="2026-03-06")
        s = aud.summary()
        self.assertEqual(s["count"], 1)
        rec2 = aud.log_fill(20998.0, signal=short_sig, ts=datetime(2026, 3, 7, 0, 1))
        self.assertEqual(rec2.slippage_pts, 2.0)
        s = aud.summary()
        self.assertEqual(s["count"], 2)
        self.assertAlmostEqual(s["avg_pts"], 1.5)
        self.assertAlmostEqual(s["avg_krw"], 1.5 * config.NQ_POINT_KRW)
        self.assertEqual(s["adverse_ratio"], 1.0)
        self.assertIn("bitgak", aud.by_rule())

    def test_save_load(self):
        aud = ExecutionAuditor()
        sig = larry_signal(entry=21000.0, sid="x")
        aud.log_fill(21000.5, signal=sig, ts=datetime(2026, 3, 5, 23, 30))
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "audit.json"
            aud.save(p)
            back = ExecutionAuditor.load(p)
            self.assertEqual(len(back.records), 1)
            self.assertAlmostEqual(back.records[0].slippage_pts, 0.5)
            self.assertIn("체결 슬리피지 1건", back.report())

    def test_no_pending(self):
        with self.assertRaises(KeyError):
            ExecutionAuditor().log_fill(100.0)


class TestProgressBar(unittest.TestCase):
    def test_stages(self):
        p = config.EXIT_TREND
        pr = progress_of(Side.LONG, 21000, 20990, 20950, p)
        self.assertEqual(pr.stage, "risk")
        self.assertAlmostEqual(pr.fraction, 0.8)
        pr = progress_of(Side.LONG, 21000, 21025, 20950, p)
        self.assertEqual(pr.stage, "to_be")
        self.assertAlmostEqual(pr.fraction, 0.5)
        pr = progress_of(Side.LONG, 21000, 21100, 20950, p)
        self.assertEqual(pr.stage, "to_trail")
        self.assertAlmostEqual(pr.fraction, (100 - 50) / 150)
        pr = progress_of(Side.LONG, 21000, 21250, 20950, p)
        self.assertEqual(pr.stage, "trail")

    def test_bar_shape_and_no_krw(self):
        txt = format_progress_bar(Side.SHORT, 21000, 20825, 21050, config.EXIT_TREND)
        self.assertIn("🔴 숏", txt)
        self.assertIn("█", txt)
        self.assertNotIn("원", txt)
        line = txt.splitlines()[0]
        self.assertEqual(line.count("█") + line.count("░"), 16)

    def test_monotonic_within_stage(self):
        """단계(손절→진입 / 본절 / 추적) 안에서는 진행률이 줄지 않는다."""
        prev = {}
        for cur in (20950, 20975, 21000, 21025, 21050, 21100, 21150, 21250):
            pr = progress_of(Side.LONG, 21000, cur, 20950, config.EXIT_TREND)
            self.assertGreaterEqual(pr.fraction, prev.get(pr.stage, -1) - 1e-9)
            prev[pr.stage] = pr.fraction


class TestShadowRunner(unittest.TestCase):
    def _breakout_bars(self):
        last_dt = datetime(2026, 3, 5, 22)
        start = last_dt - timedelta(hours=120)
        bars = []
        p = 21200.0
        for i in range(120):
            bars.append(B(start + timedelta(hours=i), p, p + 5, p - 5, p - 2))
            p -= 2.0
        hh = max(b.high for b in bars[-56:-1])
        bars.append(B(last_dt, bars[-1].close, hh + 15, hh - 5, hh + 12))
        return bars

    def test_replay_single_trade_and_log(self):
        bars = self._breakout_bars()
        with tempfile.TemporaryDirectory() as d:
            r = ShadowRunner(out_dir=d, tag="t", rules=("donchian_55",))
            trades = r.replay(bars)
            self.assertEqual(len(trades), 1)
            self.assertEqual(trades[0]["rule"], "donchian_55")
            logs = list(Path(d).glob("t-*.jsonl"))
            self.assertTrue(logs)
            lines = [json.loads(x) for x in logs[0].read_text(encoding="utf-8").splitlines()]
            kinds = [x["kind"] for x in lines]
            self.assertIn("SIGNAL", kinds)
            self.assertIn("EXIT", kinds)
            s = r.summary()
            self.assertEqual(s["n"], 1)
            self.assertIn("순손익", r.summary_text())

    def test_no_telegram_or_orders(self):
        src = (ROOT / "v2" / "shadow_runner.py").read_text(encoding="utf-8")
        for banned in ("send_telegram", "requests", "urllib"):
            self.assertNotIn(banned, src)


if __name__ == "__main__":
    unittest.main(verbosity=2)
