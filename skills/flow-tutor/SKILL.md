---
name: flow-tutor
description: 프로젝트의 기획 문서나 코드로 기능 흐름도를 만들고, AI가 개발하는 동안 지금 작업 중인 단계를 실시간으로 표시하며, 끝난 단계는 사용자 학습 프로필에 맞춘 정리 페이지로 남긴다. 이미 완성된 프로젝트는 코드를 분석해 흐름도와 단계별 설명을 만든다. 사용자가 "flow tutor", "흐름도 학습 모드", "흐름도에 표시하면서 개발해", "학습 모드 켜 줘", "이 프로젝트 흐름도로 공부하고 싶어"라고 하거나, 개발하면서·코드를 읽으면서 배우고 싶다고 할 때 쓴다. Use when the user wants to learn from the agent's coding work or an existing codebase via a live feature-flow diagram and profile-tailored summaries.
---

# flow-tutor — 흐름도 학습 도우미

세 쪽이 파일로만 주고받으며 일한다. 이 문서는 **개발 세션**(지금 이 스킬을 읽은 에이전트)이 할 일이다.

| 쪽 | 누가 | 쓰는 파일 |
|---|---|---|
| 개발 세션 | 이 에이전트 (Claude Code · Codex · Antigravity) | 상태 폴더의 `flow.json` **만** |
| 감시 프로그램 | `flow-tutor watch` (AI 아님) | 시작 화면 설정(`config.json` · `profile.md`), 흐름도 초안, `pages/`, `state.json` |
| 분석 · 정리 세션 | 감시 프로그램이 `claude -p` · `codex exec` · `agy --print`로 실행 (읽기 전용) | 없음 (출력만) |

**흐름도는 감시 프로그램의 시작 화면에서 만든다.** 사용자가 `flow-tutor watch`를 켜면 브라우저에 시작 화면이 열리고, 상태 폴더 위치 · 학습 프로필 · 정리 세션과 모델을 고른 뒤 「흐름도 만들기」를 누르면 분석 세션이 초안을 만든다. 사용자가 화면에서 확인하면 `flow.json`이 된다. 개발 세션은 그 뒤 **진행을 기록하는 일만** 한다.

경로 표기: `<스킬>`은 이 `SKILL.md`가 있는 폴더다. **상태 폴더**는 `flow.json` · `pages/`가 모이는 폴더다 (시작 화면에서 고른 위치 안의 `<프로젝트 이름>-data/`).

## 1. 켤 때

1. 흐름도가 있는지 확인한다: `flow-tutor check` (명령이 없으면 `python3 <스킬>/scripts/flow_tutor.py check`)
   - 정상이면 끝에 **상태 폴더** 경로가 나온다. 이 대화 동안 그 폴더의 `flow.json`을 고친다.
     경로를 짐작하지 말고 `check`가 알려 준 경로를 쓴다 (위치는 프로젝트 안 `.flow-tutor/` 또는 `~/.flow-tutor/projects.json`에 적힌 밖 폴더, 그 안의 `<프로젝트 이름>-data/`가 상태 폴더).
   - "flow.json이 아직 없어요"면 사용자에게 **다른 터미널**에서 감시 프로그램을 켜 달라고 안내하고 기다린다. 개발 세션이 직접 띄우지 않는다.
     ```bash
     flow-tutor watch      # 이 프로젝트 폴더에서. 명령이 없으면: python3 <스킬>/scripts/flow_tutor.py watch
     ```
     브라우저 시작 화면에서 「흐름도 만들기」 → 초안 확인 → 「이대로 시작」까지 하면 `flow.json`이 생긴다.
2. `flow-tutor list`로 노드 목록(id · 상태 · 이름)을 보고, 지금 할 작업이 어느 노드인지 사용자에게 한 줄로 알린다.
   `flow.json`을 통째로 읽지 않는다 (토큰을 아끼려고). 연결이 궁금하면 `list --edges`, 노드 하나는 `flow-tutor show <id>`.

브라우저를 쓸 수 없어 사용자가 대화로 흐름도를 만들어 달라고 하면 `references/analyze.md`를 따라 개발 세션이 직접 만든다 (노드 목록을 보여 주고 확인받은 뒤 `flow.json`을 쓰고 `check`).

## 2. 개발하는 동안

진행 기록은 **명령으로** 한다. 명령이 `flow.json`을 고치고 형식 · 근거 줄 · 시각까지 확인하므로 파일을 직접 열지 않는다.
(명령이 없으면 `flow-tutor` 자리에 `python3 <스킬>/scripts/flow_tutor.py`. 윈도우는 `python3` 대신 `py -3` 또는 `python`)

- **작업을 시작할 때**: `flow-tutor start <id>` — 그 노드가 current가 된다 (current는 하나뿐. 끝나지 않은 채 밀려난 노드는 todo로 돌아간다)
- **노드를 끝냈을 때** (기능 하나가 동작하는 단위. 줄 하나 고칠 때마다 아님):
  ```bash
  flow-tutor done <id> --what "무엇을 했나 (한두 문장, 사실만)" --why "왜 그렇게 했나 (한두 문장)" \
    -e "src/a.py:22-36:핵심 함수" -e "src/b.py:10-18:호출하는 곳" [--next <다음 id>]
  ```
  - `-e`: 근거 코드 `파일:줄` 또는 `파일:시작-끝:설명`, 프로젝트 루트 기준 상대경로. **직접 확인한 줄만**. 줄이 파일에 없으면 저장하지 않고 알려 준다
  - `--next`가 없으면 current가 비워진다
  - 오류가 나면 메시지대로 고쳐 다시 실행한다
- 끝난 노드의 정리 페이지는 감시 프로그램이 정리 세션을 불러 **자동으로** 만든다. 개발 세션은 설명을 쓰지 않는다.
- 이미 끝난 노드를 다시 고치면 `flow-tutor done <id>`를 바뀐 칸만 다시 준다 (`-e`를 주면 근거를 통째로 바꾼다). 내용이 바뀌면 정리 페이지도 자동으로 다시 만들어진다.
- **명령이 없는 일만 `flow.json`을 직접 고친다**: DB 표(`tables` · `uses_tables`), 노드 · 연결 추가처럼 구조가 바뀔 때. 형식은 `references/flow-schema.md`, 고친 뒤 `flow-tutor check`
  - DB 표를 만들거나 바꿨으면 그 표를 맡은 노드의 `tables`, 표를 읽고 쓰는 노드의 `uses_tables`도 고친다 (화면의 ERD가 이것으로 그려진다)
  - 직접 고칠 때 `updated`는 짐작하지 말고 셸 `date +%Y-%m-%dT%H:%M:%S%z`로 확인한다. 확인할 수 없으면 이 칸을 지운다

## 3. 기획이 바뀔 때
- 노드 추가·이름 변경은 바로 반영하고 한 줄로 알린다. 구역(`areas`)이 있으면 새 노드에도 `area`를 붙인다.
- **노드를 지우거나 쪼갤 때는 먼저 사용자에게 묻는다.** 지우면 그 노드의 정리 페이지와 이해 표시가 쓸모없어진다.
- 노드 `id`는 바꾸지 않는다 (정리 페이지·이해 표시의 키).

## 꼭 지킬 것
- 개발 세션은 상태 폴더의 `flow.json` 말고 다른 파일을 쓰지 않는다 (`profile.md` · `config.json` · `pages/` · `state.json`은 감시 프로그램 몫).
- 흐름도 갱신은 개발을 방해하지 않을 만큼만: 노드 시작·끝에서 명령 한 번씩.
- 근거 없는 내용은 쓰지 않는다. 확인하지 못한 것은 "확인하지 않음"이라고 쓴다.

## 참고 파일
- `references/flow-schema.md` — `flow.json` 형식 (구역 · DB 표 칸 포함)
- `references/analyze.md` — 흐름도 만들기 규칙 (분석 세션이 따른다. 대화로 만들 때도 같음)
- `references/summarizer.md` — 정리 세션 규칙
- `references/profile-template.md` — 학습 프로필 양식 (시작 화면이 채운다)
- `scripts/flow_tutor.py` — `watch` · `check` · `list` · `show` · `start` · `done` · `usage` · `render` · `init`
- `assets/viewer.html` — 시작 화면과 흐름도 화면
