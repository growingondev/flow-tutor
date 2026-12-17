#!/usr/bin/env bash
# flow-tutor 스킬을 Claude Code · Codex · Antigravity 사용자 스킬 폴더에 심볼릭 링크로 연결하고,
# 짧은 명령 `flow-tutor`를 ~/.local/bin 에 만든다. 저장소에서 고치면 바로 반영된다.
set -euo pipefail
REPO="$(cd "$(dirname "$0")" && pwd)"
SRC="$REPO/skills/flow-tutor"
# Antigravity(agy · 앱 공통)의 전역 스킬 폴더는 ~/.gemini/config/skills
for DIR in "$HOME/.claude/skills" "$HOME/.codex/skills" "$HOME/.gemini/config/skills"; do
  mkdir -p "$DIR"
  if [ -e "$DIR/flow-tutor" ] && [ ! -L "$DIR/flow-tutor" ]; then
    echo "건너뜀: $DIR/flow-tutor 에 링크가 아닌 폴더가 이미 있음" >&2
    continue
  fi
  ln -sfn "$SRC" "$DIR/flow-tutor"
  echo "연결: $DIR/flow-tutor -> $SRC"
done

# 짧은 명령: flow-tutor watch / init / check / render
BIN="${FLOW_TUTOR_BIN:-$HOME/.local/bin}"
mkdir -p "$BIN"
if [ -e "$BIN/flow-tutor" ] && [ ! -L "$BIN/flow-tutor" ]; then
  echo "건너뜀: $BIN/flow-tutor 에 링크가 아닌 파일이 이미 있음" >&2
else
  ln -sfn "$REPO/bin/flow-tutor" "$BIN/flow-tutor"
  echo "명령: $BIN/flow-tutor -> $REPO/bin/flow-tutor"
  case ":$PATH:" in
    *":$BIN:"*) echo "이제 프로젝트 폴더에서 'flow-tutor watch' 로 켤 수 있어요." ;;
    *) echo "주의: $BIN 이 PATH에 없어요. 셸 설정(~/.zshrc 등)에 다음 줄을 넣고 새 터미널을 여세요:" >&2
       echo "  export PATH=\"$BIN:\$PATH\"" >&2 ;;
  esac
fi
