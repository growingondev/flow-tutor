# flow.json 형식

```json
{
  "version": 1,
  "title": "(예시) 레이스 한 판의 흐름",
  "updated": "2026-12-16T10:00:00+09:00",
  "current": "physics",
  "nodes": [
    {
      "id": "physics",
      "label": "물리·충돌",
      "group": "client",
      "status": "current",
      "understood": false,
      "what": "차량과 바리케이드 충돌 판정을 추가했다",
      "why": "부딪힌 뒤 튕겨 나가는 방향이 프레임마다 달라지던 문제를 막으려고",
      "evidence": [
        { "file": "Assets/Scripts/Example/CarCollision.cs", "lines": "42-78", "note": "OnCollisionEnter에서 법선 방향 계산" }
      ],
      "explanations": {
        "default": {
          "text": "…프로필에 맞춘 설명…",
          "made_from": ["Assets/Scripts/Example/CarCollision.cs:42-78"],
          "updated": "2026-12-16T10:05:00+09:00"
        }
      }
    }
  ],
  "edges": [
    { "from": "loop", "to": "physics", "label": "매 FixedUpdate" }
  ]
}
```

## 칸 설명

| 칸 | 필수 | 뜻 |
|---|---|---|
| `id` | ✅ | 영어 소문자·숫자·`-`. 바꾸지 않는다 (설명 캐시의 키) |
| `label` | ✅ | 화면에 보이는 이름. 기능 단계 이름으로 (파일 이름 X) |
| `group` | | 묶음. 예: `client`, `server`, `db`, `infra`. 화면에서 색으로 구분 |
| `status` | ✅ | `todo` / `current` / `done` |
| `understood` | | 사용자가 이해했다고 한 노드면 `true` |
| `what` | ✅ | 무엇을 했나 (한두 문장, 사실만) |
| `why` | ✅ | 왜 그렇게 했나 (한두 문장) |
| `evidence` | ✅ | 근거 코드. `file`·`lines`는 직접 읽어서 확인한 것만 |
| `explanations` | | 프로필 id → 설명. 프로필 id는 `profile.md` 맨 위의 `id` |
| `edges[].label` | | 연결에 붙는 짧은 말 (호출 방식, 주기, 데이터 형태 등) |

## 규칙
- `current`인 노드는 최대 하나. 맨 위 `current` 칸과 같은 값으로 맞춘다.
- 노드는 기능 흐름 단계 5~12개 정도로 유지한다. 너무 많아지면 묶는다.
- 노드를 지울 때는 사용자에게 먼저 묻는다 (설명 캐시도 같이 사라짐).
