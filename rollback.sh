#!/data/data/com.termux/files/usr/bin/bash
cd "$(dirname "$0")"
if [ ! -d "backups" ] || [ -z "$(ls -A backups 2>/dev/null)" ]; then
  echo "❌ 백업 폴더가 비어 있습니다."
  exit 1
fi
echo "💾 복원할 백업 파일 번호를 선택하세요:"
FILES=($(ls -1t backups/*.py))
i=1
for f in "${FILES[@]}"; do
  echo "  [$i] $f"
  i=$((i+1))
done
read -p "번호 입력 (취소: 엔터): " NUM
if [ -z "$NUM" ]; then
  echo "취소했습니다."
  exit 0
fi
IDX=$((NUM-1))
TARGET="${FILES[$IDX]}"
if [ -z "$TARGET" ] || [ ! -f "$TARGET" ]; then
  echo "❌ 잘못된 번호입니다."
  exit 1
fi
cp "$TARGET" nasdaq_smart_signal.py
echo "✅ $TARGET 으로 교체 완료! 봇을 실행합니다."
python nasdaq_smart_signal.py
