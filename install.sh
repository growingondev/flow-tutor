#!/usr/bin/env bash
# flow-tutor 스킬을 Claude Code와 Codex 사용자 스킬 폴더에 심볼릭 링크로 연결한다.
# 저장소에서 고치면 양쪽에 바로 반영된다.
set -euo pipefail
SRC="$(cd "$(dirname "$0")" && pwd)/skills/flow-tutor"
for DIR in "$HOME/.claude/skills" "$HOME/.codex/skills"; do
  mkdir -p "$DIR"
  if [ -e "$DIR/flow-tutor" ] && [ ! -L "$DIR/flow-tutor" ]; then
    echo "건너뜀: $DIR/flow-tutor 에 링크가 아닌 폴더가 이미 있음" >&2
    continue
  fi
  ln -sfn "$SRC" "$DIR/flow-tutor"
  echo "연결: $DIR/flow-tutor -> $SRC"
done
