#!/data/data/com.termux/files/usr/bin/bash
cd "$(dirname "$0")"
echo "🔄 최신 코드 확인 중..."
git pull --ff-only origin main || echo "⚠️ 업데이트 확인 실패 (기존 코드로 실행합니다)"
python nasdaq_smart_signal.py
