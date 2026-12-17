# flow.json 형식

상태 폴더(`flow-tutor check`가 알려 주는 `<위치>/<프로젝트 이름>-data/`)의 `flow.json`은 **개발 세션만** 쓴다. 진행 기록(시작 · 완료)은 `flow-tutor start` · `flow-tutor done` 명령으로 하고, 구조(노드 · 연결 · DB 표)를 바꿀 때만 파일을 직접 고친다. 정리 페이지·이해 표시는 여기에 넣지 않는다 (감시 프로그램이 `pages/`·`state.json`에 따로 둔다).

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

## 화면 배치와 DB 표 (선택 칸)

노드가 많아지면 화면이 **구역 지도**(구역끼리 어떻게 이어지나)와 **노드 흐름**(구역 하나 안의 노드)으로 나눠 보여 준다. 이때 쓰는 칸이다. 없어도 흐름도는 그대로 동작한다.

```json
{
  "groups": [
    { "id": "client", "name": "클라이언트" },
    { "id": "server", "name": "게임 서버" },
    { "id": "db", "name": "DB" }
  ],
  "areas": [
    { "id": "enter", "name": "입장", "desc": "로그인하고 메뉴까지" },
    { "id": "solo", "name": "혼자 달리기", "desc": "한 판 달리고 기록 제출" }
  ],
  "nodes": [
    { "id": "login", "label": "로그인", "group": "server", "area": "enter", "status": "done",
      "uses_tables": [{ "table": "users", "how": "write" }], "...": "..." },
    { "id": "records", "label": "기록 저장 (DB)", "group": "db", "area": "solo", "status": "done",
      "tables": [
        { "name": "users", "cols": [{ "name": "id", "key": "PK" }, "nickname"] },
        { "name": "records", "note": "한 사람의 맵별 최고 기록",
          "cols": [
            { "name": "user_id", "key": "PK FK", "ref": "users.id" },
            { "name": "map_id", "key": "PK" },
            { "name": "best_ms", "note": "가장 빠른 기록(밀리초)" }
          ] }
      ], "...": "..." }
  ]
}
```

| 칸 | 뜻 |
|---|---|
| `groups` (맨 위) | 세로 띠(레인)의 순서와 이름. 없으면 노드의 `group` 값을 나온 순서대로 쓴다 |
| `areas` (맨 위) | 구역 목록 `{id, name, desc}`. **기능 묶음** 단위 (입장 · 결제 · 랭킹 …), 3~6개 |
| `area` | 노드가 속한 구역 id. `areas`가 있으면 **모든 노드에** 필요 |
| `tables` | DB 노드에만. 이 노드가 맡는 표 `{name, note, cols}`. 표는 **한 노드에만** 적는다 |
| `tables[].cols` | 칸 이름 문자열, 또는 `{name, key, ref, note}`. `key`는 `PK` · `FK` · `"PK FK"`, `ref`는 가리키는 `표.칸` |
| `uses_tables` | 다른 노드의 표를 읽거나 쓰는 노드에 `{table, how: "read" \| "write"}` |

- 표와 칸은 **코드에서 확인한 것만** 적는다 (마이그레이션 · 모델 정의 · 쿼리). 확인하지 못한 칸은 적지 않는다.
- 정리 페이지의 ERD는 이 칸으로 화면이 그린다. 정리 세션은 표마다 무엇을 담는지 설명한다.
- `tables`가 바뀌면 그 노드의 정리 페이지도 다시 만들어진다.

## 규칙
- `current` 노드는 최대 하나.
- 노드는 기능 단계 5~12개 정도. 그보다 많으면 `areas`로 구역을 나눈다 (구역 하나에 2~8개).
- 노드를 지우거나 쪼갤 때는 먼저 사용자에게 묻는다.
- 감시 프로그램은 done 노드의 `label`·`what`·`why`·`evidence`가 바뀌면 정리 페이지를 다시 만든다.
- 검사: `python3 <스킬>/scripts/flow_tutor.py check`
