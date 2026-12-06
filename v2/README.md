# 나스닥 시그널 봇 v2 — G1 독립 모듈

기존 실전 봇(`/workspace/nasdaq-signal-bot/`, `main 56a9818`)은 **한 줄도 수정하지 않고**,
같은 G1 규칙을 완전히 분리된 모듈로 다시 구현한 차세대 봇이다.
목적은 세 가지다.

1. **검증 가능한 구조** — 진입·청산·사이징·체결 기록을 작은 순수 함수로 나눠, 기존 봇/백테스트와
   1:1 동등성(parity)을 테스트로 고정한다.
2. **봉 마감 기준 청산** — 봉 중간 고점으로 본절을 올려 백테스트에 없는 청산이 나던 문제를 없앤다
   (PR #31 `h1_track_update` 방식).
3. **섀도우 운영** — 실전 봇과 나란히 돌려 로그만 남기는 모드(텔레그램·주문 간섭 없음).

```
nasdaq-bot-v2/
├─ v2/
│  ├─ config.py          NQ 26,800원/pt · MNQ 2,680원/pt · 창구(23:30·00:00·01:00) · G1 상수
│  ├─ models.py          Bar · Side · Signal · PositionState · ExecutionRecord · AccountState
│  ├─ strategies_g1.py   G1 진입 5종 + 바닥 숏 차단 + 손절폭 (마감 봉만 보는 순수 함수)
│  ├─ exit_engine.py     봉 마감 기준 본절·추적·01:00 정리 엔진
│  ├─ risk_and_tools.py  선배치 계산기 · DynamicSizer · ExecutionAuditor · 진행률 바
│  └─ shadow_runner.py   로그만 남기는 섀도우 러너(CSV 재생 / 실데이터 추종)
├─ tests/
│  ├─ test_g1_parity.py  기존 봇·백테스트·G1 holdout 참조와 1:1 대조
│  └─ test_v2_modules.py 모듈 전수 단위 테스트
└─ README.md
```

## 1. G1 규칙 (2026-12-06 재호님 승인)

### 진입 — 판정 순서 고정, 앞 규칙이 서면 뒤는 보지 않는다

| 순서 | 규칙 | 조건 |
|---|---|---|
| 1 | `prevday_break` | 직전 세션 고가/저가를 이번 봉에서 새로 돌파 + EMA20/60 추세 일치 |
| 2 | `daily_sr` | 과거 일봉 지지선 반등(양봉 15pt↑) / 저항선 반락(음봉 15pt↑). 1H 빗각 역추세면 이 규칙만 버림 |
| 3 | `larry` | 래리 윌리엄스 변동성 돌파(직전 봉 범위 ×0.5) + 슈퍼트렌드(10, 3.0) 방향 |
| 4 | `bitgak`(3,48,12) | 상태형 앵커 빗각 — 최근 12봉 안 돌파 후 판정 봉도 선 밖 유지 |
| 5 | `donchian_55` | 55봉 신고가/신저가 신선 돌파 |

- `ema20_pullback` 은 코드에 남아 있지만 기본 OFF.
- **바닥 숏 차단**: `close - min(20세션 저가, 봉 저가) <= 3×ATR14` 이면 SHORT 금지 → 다음 규칙으로.
- **손절폭**: `min(90pt, max(30pt, round(ATR14×1.1)))`.

### 진입 창구 (KST)

| 창구 | 판정 봉 | 진입가 |
|---|---|---|
| 23:30 (미국장 개장) | 22시봉(23:00 마감) | 창구 시점 현재가 (마감가에서 `max(15pt, 0.3×ATR)` 넘게 벌어지면 '묵은 신호'로 버림) |
| 00:00 | 23시봉(00:00 마감) | 봉 종가 |
| 01:00 | 00시봉 | **진입 없음** (자는 사이 보호선까지 못 감) |

### 청산 — 봉 마감 때만 손절선을 옮긴다

| 규칙 | 본절 | 추적 | 이동 창구 | 01:00 정리 |
|---|---|---|---|---|
| `larry` · `prevday_break` · `donchian_55` | +50pt → 진입±5 | +200pt부터 peak∓100 | 23시·00시 봉 마감 | 없음(오버나잇) |
| `bitgak` | +50pt → 진입±5 | +150pt부터 peak∓70 | 23시·00시 봉 마감 | 없음(오버나잇) |
| `daily_sr` (그 밖) | +35pt → 진입±5 | +90pt부터 peak∓40 | 매 봉 마감 | 미보호면 청산 |

1회 추적 순서(PR #31과 동일)

1. 직전 확인 이후 1분봉을 시간순으로 보며 **현재 손절선**에 닿았는지 먼저 본다(갭이면 시가 체결).
2. 기록(`last_move_bar`)보다 새로 마감된 1H 봉이 있으면 그 봉까지의 peak 로 본절·추적선을 옮긴다.
3. 마감 이후(현재 봉)의 1분봉·현재가는 **새** 손절선으로 다시 본다.

`entry_move_key`: 23:30 진입(22시봉 신호)은 진행 중인 23시봉을 기록 → 첫 이동은 01:00.
00:00 진입(23시봉 신호)도 신호 봉을 기록 → 첫 이동은 01:00. daily_sr 은 신호 봉을 기록해 00:00에 첫 이동.

## 2. 검증 결과 — 기존 봇과 1:1

실데이터: `/workspace/holdout_g1/work_a/nq15_1h.csv`(97,995봉, 2010-06~2026-11) +
`nq15_5m_win.csv`(22·23시 5분봉 정밀 재현). 참조: `res_G1.pkl` — PR #27 G1 holdout 이 실제로
산출한 거래 목록(1,821건).

| 검증 | 범위 | 결과 |
|---|---|---|
| **거래 1:1 (15년)** | 1,821건 진입시각·방향·손익·규칙 | **불일치 0건**, 순손익 14,942.5pt 동일 |
| **거래 1:1 (2024~)** | 519건 | **불일치 0건**, 순손익 8,875.5pt 동일 |
| **진입 판정** | 1년 CSV의 22·23·00시 732봉, 규칙별 방향 | **불일치 0건** (돈치안은 전 봉 별도 대조 0건) |
| **지표** | EMA20/60 · ATR14 · 슈퍼트렌드 | 실데이터 표본 전부 일치 |
| **규칙 함수** | bitgak · donchian · session_lows · trendline · sl_pts · exit_params · bottom-short | 전부 일치 |
| **일봉 지지·저항** | 1년 세션 일봉 레벨 | 일치 |

테스트: **47개 — 46 PASS / 0 FAIL / 1 SKIP**(15년 전체 대조는 `V2_PARITY_FULL=1`일 때 실행).
`test_recent_slice`(519건)는 기본 실행에 포함된다.

```bash
cd /workspace/nasdaq-bot-v2
python3 -m unittest discover -s tests -v          # 46 PASS (약 10초)
V2_PARITY_FULL=1 python3 -m unittest tests.test_g1_parity.TestTradeParity -v   # 15년 1,821건까지
```

## 3. 쓰는 법

### 섀도우 — CSV 재생 (네트워크 없음)

```bash
python3 -m v2.shadow_runner \
  --csv /workspace/holdout_pkg4/nq_1h_1y.csv \
  --lower /workspace/holdout_pkg4/nq_5m_60d.csv \
  --out /workspace/nasdaq-bot-v2/logs
```

### 섀도우 — 실데이터 추종 (기존 봇 조회 함수를 읽기 전용으로 빌림)

```bash
python3 -m v2.shadow_runner --source legacy --interval 30 --out /workspace/nasdaq-bot-v2/logs
```

- 30초마다 1H 봉을 받아 **새로 마감된 봉만** 처리하고, `logs/shadow-YYYYMMDD.jsonl` 에
  `SIGNAL / MOVE / EXIT / CLEANUP / SKIP` 이벤트를 남긴다.
- **텔레그램 전송·주문 코드가 없다**(`tests/test_v2_modules.py::test_no_telegram_or_orders` 가 고정).
- 실전 봇과 같은 상태 파일·소켓을 쓰지 않으므로 서로 간섭하지 않는다.

### 선배치 계산기 (23:25·23:55)

```python
from v2.strategies_g1 import prepare
from v2.risk_and_tools import compute_pre_order_levels

plan = compute_pre_order_levels(prepare(bars_150), now_kst, levels=(저항, 지지), lo20=세션저가)
print(plan.text())
# ⏰ 23:30 창구 선배치 (12-05 23:25 기준)
# 🎯 돌파 예정가 — 슬리피지 제로 선배치
#   ▲ 래리 돌파 🟢 롱 지정가 21,345.50 · 손절 21,295.50 (-50pt)
#   ▲ 돈치안 55 돌파 🟢 롱 지정가 21,380.25 · ...
```

- 23:30 창구는 신호 봉이 이미 마감 → `ready`(조건 충족) / `watch`(돌파 예정가)로 나뉜다.
- 00:00 창구는 23시봉이 진행 중 → 잠정(`exact=False`) 표시, 래리 문턱만 시가로 확정.

### 동적 사이징

```python
from v2.risk_and_tools import DynamicSizer
sz = DynamicSizer(macro_days={"2026-12-10"})     # FOMC·CPI 등 확정 일정
d = sz.decide(high_water_krw=12_000_000, equity_krw=10_800_000, day="2026-12-10")
# d.label == "2 MNQ" (고점 -10% → 3 MNQ, 매크로 0.5x → 2 MNQ)
d.risk_krw(30)   # 이 사이즈로 30pt 손절 시 원화
```

- 1 NQ(10 MNQ) → 5 MNQ → 3 MNQ. 감량은 즉시, 복귀는 여유(1%)를 두고 한 단계씩.
- 매크로 당일은 0.5x(내림, 최소 1 MNQ). 확정 일정은 `v2/config.py` 의 `MACRO_EVENT_DAYS` 에 추가.

### 체결 슬리피지 감사

```python
from v2.risk_and_tools import ExecutionAuditor
aud = ExecutionAuditor()
aud.register_signal(sig)          # 신호가 등록
aud.log_fill(21346.25)            # `/체결 21346.25` → 신호가 대비 슬리피지
print(aud.report())               # 평균·중앙·최악·누적(원화)·규칙별
aud.save("audit.json")
```

롱은 더 비싸게, 숏은 더 싸게 체결된 폭을 **+** 로 센다.

### 진행률 바 (원화 평가손익 대신)

```python
from v2.risk_and_tools import format_progress_bar
print(format_progress_bar(pos.side, pos.entry, price, pos.stop, pos.signal.exit_params))
# 🟢 롱 +37.25pt  [██████████░░░░░░]  75% · 본절 +50pt까지 12.75pt
# 🛡️ 손절선 20,950.00 · 현재가에서 46.50pt
```

## 4. 설계 메모 · 알려진 차이

- **봉 마감 원칙**: `track_position` 은 1H 봉이 마감될 때만 본절·추적선을 옮긴다(PR #31).
  예전 실전처럼 1분봉 고점으로 봉 중간에 올렸다가 같은 봉 되돌림에 청산되는 일(12/4 00:20 -12pt)을 없앤다.
- **daily_sr 의 진입 직후 5분봉**: 백테스트 `run_exit` 은 23:30 진입 뒤 남은 5분봉(23:30~24:00)에서도
  손절선을 옮긴다. v2 는 이 부분을 **백테스트와 똑같이** 재현한다(`simulate_exit`, 섀도우 재생).
  반면 실시간 추적(`track_position`)은 PR #31 과 같이 1H 봉 마감에서만 옮긴다 — 이 한 구간만
  백테스트와 실전이 다르며, 기존 봇도 같다. 15년 기준 daily_sr 23:30 진입 중 약 2%에서 결과가 갈린다.
- **일봉 지지·저항**: 재생 모드는 1H 봉을 세션 일봉으로 묶어 근사한다(백테스트 하네스와 동일).
  실전 경로는 Yahoo 일봉을 쓰고, `basis_offset` 만큼 레벨을 이동해 OANDA 가격 공간에 맞춘다
  (`shift_levels`). 기본 0.
- **1계약 고정 · 수수료 6,700원**: 손익은 `pnl_pts × 26,800 - 6,700` 으로 계산한다.
- **계좌 고점**: 평가손익으로 매번 갱신하지 않고 청산 손익이 확정된 뒤에만 올린다(감량·복귀 왕복 방지).
- **기존 봇 무수정**: v2 는 `nasdaq-signal-bot` 을 import 하지 않는다(섀도우 실데이터 추종 시에만
  `fetch_1h_bars`/`fetch_latest_price`/`fetch_yahoo_bars` 를 읽기 전용으로 빌린다).

## 5. 참고

- G1 정의·검증: `/workspace/holdout_g1/REPORT.md`, `tests/test_g1_live.py`
- 봉 마감 SL 이동(PR #31): `git show origin/claude/project-thread-68nzhh -- nasdaq_smart_signal.py`
- 백테스트 하네스: `/workspace/nasdaq-signal-bot/tests/backtest_h1_rules.py`
