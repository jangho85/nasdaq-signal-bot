#!/data/data/com.termux/files/usr/bin/bash
SELF="$(cd "$(dirname "$0")" && pwd)/$(basename "$0")"
cd "$(dirname "$0")"
LOCK_FILE=".bot.lock"
if [ -f "$LOCK_FILE" ] && kill -0 "$(cat "$LOCK_FILE")" 2>/dev/null; then
  echo "⚠️ 이미 봇이 실행 중입니다 (PID: $(cat "$LOCK_FILE"))"
  exit 0
fi
echo $$ > "$LOCK_FILE"
trap 'rm -f "$LOCK_FILE"' EXIT
termux-wake-lock 2>/dev/null || true

CODE_FILES="nasdaq_smart_signal.py nasdaq_swing_long.py cl_signal_bot.py chart_renderer.py paper_trader.py"
STATE_FILES="bot_state.json config.json trade_log.csv"
FAILS=0
echo "🔄 최신 코드 확인 중..."
while true; do
  timeout 30 git fetch origin main >/dev/null 2>&1
  LOCAL=$(git rev-parse HEAD 2>/dev/null)
  REMOTE=$(git rev-parse origin/main 2>/dev/null)
  if [ -n "$LOCAL" ] && [ -n "$REMOTE" ] && [ "$LOCAL" != "$REMOTE" ]; then
    CODE_CHANGED=$(git diff --name-only HEAD origin/main 2>/dev/null | grep -E '\.(py|sh)$')
    if [ -n "$CODE_CHANGED" ]; then
      mkdir -p backups
      TS=$(date +%Y%m%d_%H%M%S)
      for f in $CODE_FILES; do [ -f "$f" ] && cp "$f" "backups/${f%.py}_${TS}.py"; done
      for f in $STATE_FILES; do [ -f "$f" ] && cp "$f" "backups/${f}_${TS}.bak"; done
      echo "💾 기존 파일 백업 완료: backups/*_${TS}"
      if git reset --hard origin/main >/dev/null 2>&1; then
        # 상태 파일이 git 추적 대상이라면 덮어써졌을 수 있으므로 복원
        for f in $STATE_FILES; do [ -f "backups/${f}_${TS}.bak" ] && cp "backups/${f}_${TS}.bak" "$f"; done
        # 새 코드 문법 검사 실패 시 이전 코드로 롤백 (잘못된 푸시가 봇을 죽이지 않도록)
        if ! python -m py_compile $CODE_FILES >/dev/null 2>&1; then
          echo "❌ 새 코드 문법 오류 → 이전 코드로 롤백"
          for f in $CODE_FILES; do [ -f "backups/${f%.py}_${TS}.py" ] && cp "backups/${f%.py}_${TS}.py" "$f"; done
        fi
        # run.sh 자체가 바뀌었다면 실행 중인 스크립트를 덮어쓴 것이므로 새로 시작
        if echo "$CODE_CHANGED" | grep -q '^run\.sh$'; then
          echo "🔁 run.sh 갱신 → 재시작"
          rm -f "$LOCK_FILE"
          exec bash "$SELF"
        fi
      else
        echo "⚠️ 업데이트 실패 (기존 코드로 실행)"
      fi
    fi
  fi
  START_TS=$(date +%s)
  python -u nasdaq_smart_signal.py
  ELAPSED=$(( $(date +%s) - START_TS ))
  # 60초 내 즉사 반복 시 재시작 간격을 늘려 텔레그램/TV 접속 폭주 방지
  if [ "$ELAPSED" -lt 60 ]; then FAILS=$((FAILS + 1)); else FAILS=0; fi
  [ "$FAILS" -gt 6 ] && FAILS=6
  WAIT=$(( 5 * (1 << FAILS) ))
  echo "⚠️ 봇이 종료되어 ${WAIT}초 후 자동 재시작합니다... (연속 즉시종료 ${FAILS}회)"
  sleep "$WAIT"
done
