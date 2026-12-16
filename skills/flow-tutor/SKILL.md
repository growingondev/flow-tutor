---
name: flow-tutor
description: 프로젝트의 기획 문서나 코드로 기능 흐름도를 만들고, AI가 개발하는 동안 지금 작업 중인 단계를 실시간으로 표시하며, 끝난 단계는 사용자 학습 프로필에 맞춘 정리 페이지로 남긴다. 이미 완성된 프로젝트는 코드를 분석해 흐름도와 단계별 설명을 만든다. 사용자가 "flow tutor", "흐름도 학습 모드", "흐름도에 표시하면서 개발해", "학습 모드 켜 줘", "이 프로젝트 흐름도로 공부하고 싶어"라고 하거나, 개발하면서·코드를 읽으면서 배우고 싶다고 할 때 쓴다. Use when the user wants to learn from the agent's coding work or an existing codebase via a live feature-flow diagram and profile-tailored summaries.
---

# flow-tutor — 흐름도 학습 도우미

세 쪽이 파일로만 주고받으며 일한다. 이 문서는 **개발 세션**(지금 이 스킬을 읽은 에이전트)이 할 일이다.

| 쪽 | 누가 | 쓰는 파일 |
|---|---|---|
| 개발 세션 | 이 에이전트 (Claude Code 또는 Codex) | `.flow-tutor/flow.json` **만** |
| 감시 프로그램 | `scripts/flow_tutor.py watch` (AI 아님) | `pages/`, `state.json` |
| 정리 세션 | 감시 프로그램이 `claude -p`·`codex exec`로 실행 (읽기 전용) | 없음 (출력만) |

경로 표기: `<스킬>`은 이 `SKILL.md`가 있는 폴더다. **상태 폴더**는 흐름도(`flow.json`) · 정리 페이지(`pages/`) · 화면(`flow.html`)이 모이는 폴더로, 처음 켤 때 사용자에게 위치를 묻는다.
아래 `.flow-tutor/`는 상태 폴더를 뜻한다. 프로젝트 밖에 두기로 했으면 **모든 명령에 같은 `--state-dir <폴더>`를 붙인다.**

## 1. 처음 켤 때 (한 번)

1. **상태 폴더 위치부터 묻는다** (흐름도·정리 페이지·화면 파일이 쌓이는 곳). 다른 일보다 먼저.
   - (기본) 프로젝트 안 `.flow-tutor/` — 이때는 git에 올릴지도 함께 묻는다 (기본은 `.gitignore`에 넣기)
   - 프로젝트 밖 폴더 — 회사 저장소처럼 프로젝트에 파일을 만들면 안 될 때. 사용자가 정한 경로를 `--state-dir`로 쓴다
   - 정한 위치는 대화 동안 기억하고 모든 명령에 같게 쓴다. 다음 세션을 위해 사용자에게 경로를 한 줄로 알려 준다
2. 준비: `python3 <스킬>/scripts/flow_tutor.py init` (밖이면 `--state-dir <폴더>` 붙임)
   → 상태 폴더에 `pages/`와 `profile.md`(양식)가 생긴다.
3. **학습 프로필**: `profile.md`가 양식 그대로면 `references/profile-template.md`의 질문 3~5개만 사용자에게 묻고 채운다. 길게 인터뷰하지 않는다.
4. **흐름도 만들기**: `references/analyze.md`를 따른다. 기획 문서와 코드가 있는지 보고 셋 중 하나로 만든다.
   - **A. 기획에서** (기획 문서만 있음) — 모든 노드 `todo`
   - **B. 기획 + 코드 대조** (둘 다 있음) — 기획으로 노드를 만들고, 코드에 이미 있는 노드는 `done`
   - **C. 코드 분석** (코드만 있음, 이미 완성된 프로젝트) — 코드로 노드를 만들고 모두 `done`
   - 노드는 파일이 아니라 **기능 단계**다. 형식은 `references/flow-schema.md`.
   - 쓰기 전에 노드 목록을 보여 주고 **확인받는다.** `done` 노드는 정리 세션이 한 번씩 돌아 비용이 든다.
5. 형식 검사: `python3 <스킬>/scripts/flow_tutor.py check`
6. 사용자에게 **다른 터미널**에서 감시 프로그램을 켜 달라고 안내한다 (개발 세션이 직접 띄우지 않는다). 상태 폴더가 밖이면 `--state-dir`까지 붙인 명령을 그대로 복사해 쓸 수 있게 준다:
   ```bash
   flow-tutor watch --agent claude   # Codex로 정리하려면 --agent codex
   # flow-tutor 명령이 없으면(install.sh 안 씀): python3 <스킬>/scripts/flow_tutor.py watch
   ```
   브라우저에 흐름도 화면이 열린다 (기본 http://127.0.0.1:8765/). 감시 프로그램 없이 볼 때는 `render`로 상태 폴더에 `flow.html`을 만든다.

## 2. 개발하는 동안

- **작업을 시작할 때**: 그 기능에 해당하는 노드를 `status: "current"`로, 맨 위 `current`도 같은 id로 바꾼다. `current`는 한 번에 하나뿐이다.
- **노드를 끝냈을 때** (기능 하나가 동작하는 단위. 줄 하나 고칠 때마다 아님):
  - `status: "done"`
  - `what`: 무엇을 했나 (한두 문장, 사실만)
  - `why`: 왜 그렇게 했나 (한두 문장)
  - `evidence`: 핵심 코드 위치 `{file, lines, note}` — **직접 확인한 줄만**. 프로젝트 루트 기준 상대경로
  - 맨 위 `current`는 다음 작업 노드로, 없으면 `null`
  - `updated`를 지금 시각으로 — 짐작하지 말고 셸에서 `date +%Y-%m-%dT%H:%M:%S%z`로 확인한다. 확인할 수 없으면 이 칸을 지운다
- 고친 뒤에는 `flow_tutor.py check`로 형식을 확인한다. 오류가 나면 바로 고친다.
- 끝난 노드의 정리 페이지는 감시 프로그램이 정리 세션을 불러 **자동으로** 만든다. 개발 세션은 설명을 쓰지 않는다.
- 이미 끝난 노드를 다시 고치면 `what`·`why`·`evidence`를 고쳐 둔다. 내용이 바뀌면 정리 페이지도 자동으로 다시 만들어진다.

## 3. 기획이 바뀔 때
- 노드 추가·이름 변경은 바로 반영하고 한 줄로 알린다.
- **노드를 지우거나 쪼갤 때는 먼저 사용자에게 묻는다.** 지우면 그 노드의 정리 페이지와 이해 표시가 쓸모없어진다.
- 노드 `id`는 바꾸지 않는다 (정리 페이지·이해 표시의 키).

## 꼭 지킬 것
- 개발 세션은 상태 폴더의 `flow.json` 말고 다른 파일을 쓰지 않는다 (`pages/`, `state.json`은 감시 프로그램 몫).
- 흐름도 갱신은 개발을 방해하지 않을 만큼만: 노드 시작·끝에서 한 번씩.
- 근거 없는 내용은 쓰지 않는다. 확인하지 못한 것은 "확인하지 않음"이라고 쓴다.

## 참고 파일
- `references/analyze.md` — 흐름도 만들기 (기획 문서 · 코드 분석)
- `references/flow-schema.md` — `flow.json` 형식
- `references/profile-template.md` — 학습 프로필 양식과 처음 물어볼 질문
- `references/summarizer.md` — 정리 세션 규칙 (감시 프로그램이 정리 세션에 넘긴다)
- `scripts/flow_tutor.py` — `init` · `check` · `watch` · `render`
- `assets/viewer.html` — 흐름도 화면
