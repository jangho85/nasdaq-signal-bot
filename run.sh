#!/data/data/com.termux/files/usr/bin/bash
cd "$(dirname "$0")"
termux-wake-lock 2>/dev/null || true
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
      cp nasdaq_smart_signal.py "backups/nasdaq_smart_signal_${TS}.py"
      [ -f nasdaq_swing_long.py ] && cp nasdaq_swing_long.py "backups/nasdaq_swing_long_${TS}.py"
      echo "💾 기존 파일 백업 완료: backups/nasdaq_smart_signal_${TS}.py"
      git reset --hard origin/main >/dev/null 2>&1 || echo "⚠️ 업데이트 실패 (기존 코드로 실행)"
    fi
  fi
  python nasdaq_smart_signal.py
  echo "⚠️ 봇이 종료되어 5초 후 자동 재시작합니다..."
  sleep 5
done
