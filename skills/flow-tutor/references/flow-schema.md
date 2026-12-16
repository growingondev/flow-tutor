# flow.json 형식

`.flow-tutor/flow.json`은 **개발 세션만** 쓴다. 정리 페이지·이해 표시는 여기에 넣지 않는다 (감시 프로그램이 `pages/`·`state.json`에 따로 둔다).

```json
{
  "version": 1,
  "title": "(예시) 레이스 한 판의 흐름",
  "updated": "2026-12-16T10:00:00+09:00",
  "current": "netsync",
  "nodes": [
    {
      "id": "physics",
      "label": "물리·충돌",
      "group": "client",
      "status": "done",
      "what": "차와 바리케이드가 겹치면 밀어내고 법선 방향으로 튕긴다",
      "why": "부딪힌 뒤 튕기는 방향이 프레임마다 달라지지 않게 하려고",
      "evidence": [
        { "file": "src/physics.py", "lines": "22-36", "note": "resolve_collision: 겹침 계산과 반사" }
      ]
    },
    {
      "id": "netsync",
      "label": "네트워크 동기화",
      "group": "client",
      "status": "current",
      "what": "",
      "why": "",
      "evidence": []
    }
  ],
  "edges": [
    { "from": "physics", "to": "netsync", "label": "매 틱 위치" }
  ]
}
```

## 칸 설명

| 칸 | 필수 | 뜻 |
|---|---|---|
| `id` | ✅ | 영어 소문자·숫자·`-`. **바꾸지 않는다** (정리 페이지 파일 이름·이해 표시의 키) |
| `label` | ✅ | 화면에 보이는 이름. 기능 단계 이름 (파일 이름 X) |
| `group` | | 묶음. 예: `client`, `server`, `db`, `infra` |
| `status` | ✅ | `todo` / `current` / `done` |
| `what` | done이면 ✅ | 무엇을 했나 (한두 문장, 사실만) |
| `why` | done이면 ✅ | 왜 그렇게 했나 (한두 문장) |
| `evidence` | done이면 ✅ | 근거 코드 `{file, lines, note}`. 프로젝트 루트 기준 상대경로, 직접 확인한 줄만 |
| `edges[].label` | | 연결에 붙는 짧은 말 (호출 방식, 주기, 데이터 형태) |
| `current` (맨 위) | | 지금 작업 중인 노드 id 또는 `null`. `status: "current"` 노드와 같아야 함 |

## 규칙
- `current` 노드는 최대 하나.
- 노드는 기능 단계 5~12개 정도. 너무 많으면 묶는다.
- 노드를 지우거나 쪼갤 때는 먼저 사용자에게 묻는다.
- 감시 프로그램은 done 노드의 `label`·`what`·`why`·`evidence`가 바뀌면 정리 페이지를 다시 만든다.
- 검사: `python3 <스킬>/scripts/flow_tutor.py check`
