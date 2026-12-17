# 역할별 시그널 대시보드 (프로토타입)

표시 전용. 주문·텔레그램·시그널 판정 코드를 호출하지 않고, 봇 상태 파일을 **읽기만** 한다.

```bash
# 시연 (가상 롱 1건을 최근 실제 봉에 얹음)
python3 dashboard/build_dashboard.py --demo --data-dir <nq16y CSV 폴더> -o dashboard/index.html
# 라이브 스냅샷 (bot_state.json · swing_state.json · logs/trade_log.csv 읽기)
python3 dashboard/build_dashboard.py --data-dir <nq16y CSV 폴더>
```

화면: 좌측 차트 6칸(진입·리스크·청산·보조 30M 켈트너·보조 4H 스토캐스틱·스윙 1D) / 우측 에이전트 5종 + 행동 로그 / 하단 포지션 표(1계약, 1pt=26,800원, 수수료 6,700원 반영).
역할 매핑: 진입=G1 규칙, 리스크=손절 이동(본절·추적), 청산=200/200/50 등, 보조=독립 2종, 스윙·장기=1D·1W.
알려진 한계: 정적 HTML(자동 새로고침 없음), 데모의 손절 이동은 200/200/50을 단순화한 것이며 실전 함수와 연동되지 않음.
