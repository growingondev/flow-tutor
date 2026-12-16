#!/usr/bin/env python3
"""flow.json -> flow.html (클릭해서 보는 흐름도). 표준 라이브러리만 사용.

사용법:
    python3 render_flow.py .flow-tutor/flow.json [--profile default] [--out .flow-tutor/flow.html]
"""
import argparse
import json
import sys
from pathlib import Path

TEMPLATE = Path(__file__).resolve().parent.parent / "assets" / "viewer.html"
VALID_STATUS = {"todo", "current", "done"}


def validate(flow: dict) -> list[str]:
    errors = []
    nodes = flow.get("nodes")
    if not isinstance(nodes, list) or not nodes:
        return ["nodes가 비어 있거나 목록이 아님"]
    ids = set()
    currents = []
    for i, n in enumerate(nodes):
        nid = n.get("id")
        if not nid:
            errors.append(f"nodes[{i}]: id 없음")
            continue
        if nid in ids:
            errors.append(f"id 중복: {nid}")
        ids.add(nid)
        for key in ("label", "status", "what", "why"):
            if not n.get(key):
                errors.append(f"{nid}: {key} 없음")
        if n.get("status") not in VALID_STATUS:
            errors.append(f"{nid}: status는 todo/current/done 중 하나여야 함")
        if n.get("status") == "current":
            currents.append(nid)
    if len(currents) > 1:
        errors.append(f"current 노드가 여러 개: {currents}")
    if flow.get("current") and currents and flow["current"] != currents[0]:
        errors.append(f"맨 위 current({flow['current']})와 노드 status가 다름({currents[0]})")
    for e in flow.get("edges", []):
        for side in ("from", "to"):
            if e.get(side) not in ids:
                errors.append(f"edge {e}: {side} 노드가 없음")
    return errors


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("flow_json")
    ap.add_argument("--profile", default="default", help="보여 줄 설명의 프로필 id")
    ap.add_argument("--out", help="기본값: flow.json과 같은 폴더의 flow.html")
    args = ap.parse_args()

    src = Path(args.flow_json)
    try:
        flow = json.loads(src.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        print(f"flow.json을 읽지 못함: {exc}", file=sys.stderr)
        return 1

    errors = validate(flow)
    if errors:
        print("flow.json 형식 오류:", file=sys.stderr)
        for err in errors:
            print(f"  - {err}", file=sys.stderr)
        return 1

    payload = json.dumps({"flow": flow, "profile": args.profile}, ensure_ascii=False)
    # </script> 로 스크립트 블록이 끊기지 않게 막는다
    payload = payload.replace("</", "<\\/")
    html = TEMPLATE.read_text(encoding="utf-8").replace("/*__FLOW_DATA__*/null", payload)

    out = Path(args.out) if args.out else src.with_name("flow.html")
    out.write_text(html, encoding="utf-8")
    print(out.resolve())
    return 0


if __name__ == "__main__":
    sys.exit(main())
