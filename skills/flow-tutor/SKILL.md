---
name: flow-tutor
description: AI가 코드를 만들거나 고치는 동안 그 작업을 "기능 흐름 단위" 흐름도로 정리하고, 사용자 학습 프로필에 맞춰 각 단계를 설명한다. 사용자가 "흐름도로 보여줘", "지금 어디 만드는 거야", "이 단계 설명해줘", "학습 모드", "flow tutor"라고 하거나, 개발 작업을 하면서 배우고 싶다고 할 때 쓴다. Use when the user wants to learn while the agent codes — feature-level flow diagram plus profile-tailored explanations.
---

# flow-tutor — 흐름도 학습 도우미

AI가 개발하는 동안 **"지금 기능 흐름의 어디를, 왜 만드는지"**를 흐름도에 남기고,
사용자가 노드를 고르면 **그 사람의 학습 프로필에 맞춘 설명**을 준다.

이 스킬은 Claude Code와 Codex 양쪽에서 같은 방식으로 동작해야 한다.
그래서 **파일 읽기·쓰기, 셸에서 Python 실행, 텍스트 출력만** 쓴다.
특정 에이전트에만 있는 기능(hooks, 전용 도구, 모델 메모리)에 기대지 않는다.

## 상태 파일 (작업 중인 프로젝트 루트의 `.flow-tutor/`)

| 파일 | 내용 | 누가 쓰나 |
|---|---|---|
| `.flow-tutor/profile.md` | 학습 프로필 | 처음 한 번 사용자와 함께 만들고, 사용자가 고친다 |
| `.flow-tutor/flow.json` | 흐름도 상태 (노드·연결·현재 위치·설명) | 에이전트 |
| `.flow-tutor/flow.html` | 클릭해서 보는 흐름도 화면 | `scripts/render_flow.py`가 만든다 |

상태는 전부 이 파일에만 둔다. 다음 세션이나 다른 에이전트(Claude ↔ Codex)도 이 파일만 읽으면 이어서 할 수 있어야 한다.

## 동작 순서

### 1. 시작할 때
1. `.flow-tutor/profile.md`가 있는지 본다.
   - 없으면 `references/profile-template.md`를 복사해 두고, 템플릿의 질문 3~5개만 사용자에게 묻고 채운다. 길게 인터뷰하지 않는다.
2. `.flow-tutor/flow.json`이 있으면 읽고 이어서 쓴다. 없으면 `references/flow-schema.md` 형식대로 새로 만든다.

### 2. 개발 작업을 하는 동안
- 의미 있는 작업 단위(기능 하나, 버그 하나)가 끝날 때마다 `flow.json`을 고친다. 줄 하나 바꿀 때마다 고치지 않는다.
- 노드는 **파일이 아니라 기능 흐름의 단계**다. 예: `입력 처리 → 게임 루프 → 물리·충돌 → 네트워크 동기화 → 서버 → 랭킹 DB`.
  파일·함수는 노드 안의 `evidence`에 적는다.
- 지금 손대는 노드는 `status: "current"`로 두고, 끝나면 `"done"`으로 바꾼다. `current`는 한 번에 하나만 둔다.
- 각 노드의 `what`(무엇을 했나)과 `why`(왜 그렇게 했나)는 짧게, 사실만 쓴다.
- 고친 뒤에는 화면을 다시 만든다:
  ```bash
  python3 <이 스킬 폴더>/scripts/render_flow.py .flow-tutor/flow.json
  ```
  만들어진 `.flow-tutor/flow.html` 경로를 사용자에게 한 줄로 알린다.

### 3. 사용자가 노드 설명을 원할 때
- 사용자가 노드 이름이나 id를 말하면 `references/explain-rules.md` 규칙대로 설명을 만든다.
- 만든 설명은 그 노드의 `explanations`에 프로필 id를 키로 저장한다. 같은 노드와 같은 프로필 조합은 다시 만들지 않고 저장된 것을 쓴다. 코드가 바뀌어 `evidence`가 달라졌으면 다시 만든다.
- 사용자가 "이해했어"라고 하면 그 노드에 `understood: true`를 넣는다.

## 꼭 지킬 것
- **근거 없는 설명 금지.** 설명마다 근거 코드 위치(`파일:줄`)를 붙인다. 직접 읽어서 확인한 줄만 적는다. 확인하지 못했으면 "확인하지 않음"이라고 쓴다.
- 흐름도를 처음 그릴 때는 에이전트가 초안을 만들고, 사용자에게 "단계 나눈 게 맞는지" 한 번 묻는다. 사용자가 고친 구조를 그 뒤로 우선한다.
- 설명의 깊이와 말투는 `profile.md`를 따른다. 프로필에 없는 내용은 기본값(짧게, 비유 하나)으로 한다.
- `.flow-tutor/`는 학습용 로컬 상태다. 사용자가 원하지 않으면 git에 올리지 않는다(`.gitignore`에 넣을지 물어본다).

## 참고 파일
- `references/flow-schema.md` — `flow.json` 형식
- `references/profile-template.md` — 학습 프로필 양식과 처음 물어볼 질문
- `references/explain-rules.md` — 노드 설명을 쓰는 규칙
- `scripts/render_flow.py` — `flow.json` → `flow.html` (Python 표준 라이브러리만 사용)
