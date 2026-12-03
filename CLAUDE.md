# CLAUDE.md

> **이 프로젝트는 Claude와 Kkomi가 대등하게 공동 작업하는 프로젝트입니다.**
> **작업 시작 전 반드시 `COLLABORATION.md`를 먼저 읽고 그 원칙을 함께 따라 주세요.**

레포지토리: `jangho85/nasdaq-signal-bot` — 재호님의 나스닥100 선물(일반 NQ) 시그널 봇.

---

## 0. 지금 하는 일

- 목표: **매매는 적게, 확실한 자리에서 크게.** 나스닥100 단일 종목 집중, 시드 증가 시 복리.
- 현재 운영: **고승률 정예 4종** — `1H 래리 돌파` · `22:30 낮장(1H EMA60+ST)` · `1D 스윙` · `1W 장기`
- **5분봉 단타 메인 알림 OFF** (`ENABLE_5M_ALERTS=False`, 보유 포지션은 청산까지 추적)
- 오일: `cl_signal_bot.py`, 창구 `22:00~01:30 KST`, `EXCLUSIVE_NQ_CL=False`

## 1. 불변 규칙 (양쪽 공통 · 예외 없음)

1. **일반 NQ 1계약 고정** — MNQ·다계약 기준으로 보고하지 않는다.
2. **1pt = 26,800원**, **왕복 수수료 6,700원**. 손익은 항상 pt와 원화를 함께 쓴다.
3. **실전 매매 창구 23:30~01:00 KST** — 재호님이 직접 주문 가능한 유일한 시간. 오버나잇 가능하나 손절·목표 동시 예약 전제.
4. **매 신호에 최소 손절 여유폭 안내**: `⚠️ 필요 여유폭: 최소 -OOpt (1계약 약 OO원)`.
5. **모든 변경 전 플랜 모드 5줄 설계도**(무엇을 / 왜 / 어떻게 / 위험 / 검증) 선제안 → 승인 → 적용.
6. **API 키·토큰·시크릿·개인정보 커밋 절대 금지.** `config.json`(gitignore)·환경변수에만.
7. **`main` 직접 푸시 금지** — 브랜치 `claude/<주제>-<날짜>` + PR.
8. **판정은 데이터로만**: 동일 실차트 Holdout(5,000봉·1년) + "기존 vs 신규 비교표". 저자·지위는 판정에 영향 없음.
9. **Holdout은 최대 10회**, 몇 번째인지 기록. 표본 부족·애매하면 채택하지 않는다.
10. **기각 이력 재제안 금지**(새 결정적 근거 없이는): 3분봉·10분봉, ORB(15분 시가 돌파), 샹들리에 청산, 오일 일봉, 오일 진입 창 축소(23:30~01:00), 마르코프 레짐 필터, 5분봉 스나이퍼 A/C(-35/-45pt), 롱 눌림 -8pt, ICT 실버불릿, 0.85% 컷. 전체 목록은 `COLLABORATION.md` 5장.

## 2. 실행·검증 명령

```bash
# 문법 검사
python3 -m py_compile nasdaq_smart_signal.py nasdaq_swing_long.py cl_signal_bot.py chart_renderer.py paper_trader.py

# 고승률 개편 검증 (네트워크·텔레그램 없이 실행)
python3 tests/test_high_winrate_plan.py

# 지표 엔진 일치 확인 (라이브 시세 필요, NumPy vs 순수 파이썬)
python3 tests/check_indicator_parity.py
```

- 실전 반영은 **장 마감 후**, 태블릿 `/업데이트` 반영까지 확인.
- 장애 시 `bash rollback.sh`로 직전 정상 커밋 복구.

## 3. 파일 지도

| 파일 | 역할 |
| --- | --- |
| `nasdaq_smart_signal.py` | 메인 봇 — 시세 수집, 지표, 신호 판정, 텔레그램 명령 |
| `nasdaq_swing_long.py` | 1D 스윙·1W 장기 신호 |
| `cl_signal_bot.py` | 오일(WTI) 신호 봇 |
| `chart_renderer.py` | 진입선·손절선 차트 이미지 생성 |
| `paper_trader.py` | 모의매매 기록 |
| `run.sh` | 실행·자동 업데이트·롤백 래퍼 |
| `tests/` | 네트워크 없이 도는 검증 스크립트 |
| `config.json` | **로컬 전용 비밀 설정 (커밋 금지)** |

## 4. 협업 프로토콜

- **Claude**: 브랜치 → diff + 단위 테스트 + 가설 근거 → PR. PR 본문에 변경 요약 / 가설 / 예상 효과 / 위험 / 검증 방법 / 건드린 파일.
- **Kkomi**: PR을 실차트 Holdout으로 검증 → 3장 비교표(거래 횟수·승률·PF·순손익·MDD·월평균·최악 월) → 채택/보류/기각 리포트 → 병합.
- 커밋 접두어: `feat:` `fix:` `tune:` `docs:` `test:`. 한 커밋에 한 가지 변경.
- 보고는 **원화 금액 먼저**, 그다음 pt·승률·PF·MDD. 커밋 해시와 검증 출력을 함께 남긴다.

## 5. 문서 우선순위

`CLAUDE.md`(이 문서, 진입점) → `COLLABORATION.md`(헌장, 상세 원칙) → `README.md`(사용법·설정) → `tests/`(기대 동작).

충돌 시 **사용자(재호님) 승인 > COLLABORATION.md > CLAUDE.md > README** 순.
