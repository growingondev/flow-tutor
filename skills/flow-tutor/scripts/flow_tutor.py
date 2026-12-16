#!/usr/bin/env python3
"""flow-tutor 감시 프로그램 (AI 아님, 표준 라이브러리만 사용).

하는 일
  - 개발 세션이 쓰는 .flow-tutor/flow.json 을 지켜본다
  - 노드가 done 이 되면 정리 세션(claude -p / codex exec)을 읽기 전용으로 실행하고,
    출력된 정리 페이지를 .flow-tutor/pages/<노드 id>.md 로 저장한다
  - 정리 페이지의 근거 코드(`파일:줄`)가 실제로 있는지 검사한다
  - 흐름도 화면을 로컬 서버(127.0.0.1)로 띄우고 실시간으로 갱신한다

파일마다 쓰는 쪽은 하나다
  flow.json   개발 세션
  pages/*.md  감시 프로그램 (정리 세션의 출력을 받아 저장)
  state.json  감시 프로그램 (정리 상태 · 근거 검사 · 이해 표시)

사용법
  python3 flow_tutor.py init  [--root 프로젝트]
  python3 flow_tutor.py check [--root 프로젝트]
  python3 flow_tutor.py watch [--root 프로젝트] [--agent claude|codex] [--model 모델]
                              [--agent-cmd "명령"] [--port 8765] [--once] [--no-open]
  python3 flow_tutor.py render [--root 프로젝트] [--out 파일]

  모든 명령에 --state-dir <폴더>를 주면 .flow-tutor 대신 그 폴더를 상태 폴더로 쓴다
  (프로젝트 저장소에 아무 파일도 만들면 안 될 때).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import queue
import re
import shlex
import shutil
import subprocess
import sys
import threading
import time
import webbrowser
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

SKILL_DIR = Path(__file__).resolve().parent.parent
VIEWER = SKILL_DIR / "assets" / "viewer.html"
SUMMARIZER_RULES = SKILL_DIR / "references" / "summarizer.md"
PROFILE_TEMPLATE = SKILL_DIR / "references" / "profile-template.md"

VALID_STATUS = {"todo", "current", "done"}
ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]*$")
EVIDENCE_RE = re.compile(r"`([^`\s:]+):(\d+)(?:-(\d+))?`")

# 정리 세션은 읽기만 한다. 페이지는 표준 출력으로 받아 감시 프로그램이 저장한다.
AGENT_CMDS = {
    "claude": [
        "claude", "-p", "--no-session-persistence",
        "--strict-mcp-config",  # MCP 서버를 띄우지 않는다
        "--allowedTools", "Read", "Grep", "Glob",
        "--disallowedTools", "Edit", "Write", "NotebookEdit", "Bash",
    ],
    "codex": ["codex", "exec", "--sandbox", "read-only", "--skip-git-repo-check", "-"],
}
MODEL_FLAG = {"claude": "--model", "codex": "-m"}


def now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def log(msg: str) -> None:
    print(f"[{datetime.now().strftime('%H:%M:%S')}] {msg}", flush=True)


# ---------------------------------------------------------------- 형식 검사

def validate(flow: dict) -> list[str]:
    errors: list[str] = []
    nodes = flow.get("nodes")
    if not isinstance(nodes, list) or not nodes:
        return ["nodes가 비어 있거나 목록이 아님"]
    ids: set[str] = set()
    currents: list[str] = []
    for i, n in enumerate(nodes):
        nid = n.get("id") if isinstance(n, dict) else None
        if not nid:
            errors.append(f"nodes[{i}]: id 없음")
            continue
        if not ID_RE.match(nid):
            errors.append(f"{nid}: id는 영어 소문자·숫자·- 만")
        if nid in ids:
            errors.append(f"id 중복: {nid}")
        ids.add(nid)
        if not n.get("label"):
            errors.append(f"{nid}: label 없음")
        status = n.get("status")
        if status not in VALID_STATUS:
            errors.append(f"{nid}: status는 todo/current/done 중 하나")
        if status == "current":
            currents.append(nid)
        if status == "done":
            for key in ("what", "why"):
                if not n.get(key):
                    errors.append(f"{nid}: done 노드인데 {key} 없음")
            if not n.get("evidence"):
                errors.append(f"{nid}: done 노드인데 evidence 없음")
        for j, ev in enumerate(n.get("evidence") or []):
            if not isinstance(ev, dict) or not ev.get("file"):
                errors.append(f"{nid}: evidence[{j}]에 file 없음")
    errors += validate_layout(flow, nodes, ids)
    if len(currents) > 1:
        errors.append(f"current 노드가 여러 개: {currents}")
    cur = flow.get("current")
    if cur and cur not in ids:
        errors.append(f"맨 위 current({cur})가 노드에 없음")
    if cur and currents and cur != currents[0]:
        errors.append(f"맨 위 current({cur})와 노드 status({currents[0]})가 다름")
    for e in flow.get("edges") or []:
        for side in ("from", "to"):
            if e.get(side) not in ids:
                errors.append(f"edge {e.get('from')}→{e.get('to')}: {side} 노드가 없음")
    return errors


def _id_list(items, what: str, errors: list[str]) -> set[str]:
    """[{id, name}] 목록을 검사하고 id 모음을 돌려준다."""
    out: set[str] = set()
    if items is None:
        return out
    if not isinstance(items, list):
        errors.append(f"{what}는 목록이어야 함")
        return out
    for i, a in enumerate(items):
        aid = a.get("id") if isinstance(a, dict) else None
        if not aid or not ID_RE.match(str(aid)):
            errors.append(f"{what}[{i}]: id는 영어 소문자·숫자·- 만")
            continue
        if aid in out:
            errors.append(f"{what} id 중복: {aid}")
        if not a.get("name"):
            errors.append(f"{what} {aid}: name 없음")
        out.add(aid)
    return out


def validate_layout(flow: dict, nodes: list, ids: set[str]) -> list[str]:
    """화면 배치용 칸(groups · areas)과 DB 표(tables · uses_tables) 검사. 모두 선택 칸이다."""
    errors: list[str] = []
    groups = _id_list(flow.get("groups"), "groups", errors)
    areas = _id_list(flow.get("areas"), "areas", errors)
    tables: dict[str, set[str]] = {}
    for n in nodes:
        if not isinstance(n, dict) or not n.get("id"):
            continue
        nid = n["id"]
        if groups and n.get("group") and n["group"] not in groups:
            errors.append(f"{nid}: group({n['group']})이 groups에 없음")
        if areas:
            if not n.get("area"):
                errors.append(f"{nid}: areas가 있으면 모든 노드에 area 필요")
            elif n["area"] not in areas:
                errors.append(f"{nid}: area({n['area']})가 areas에 없음")
        elif n.get("area"):
            errors.append(f"{nid}: area를 쓰려면 맨 위 areas 목록이 필요")
        tl = n.get("tables")
        if tl is None:
            continue
        if not isinstance(tl, list):
            errors.append(f"{nid}: tables는 목록이어야 함")
            continue
        for j, t in enumerate(tl):
            name = t.get("name") if isinstance(t, dict) else None
            if not name:
                errors.append(f"{nid}: tables[{j}]에 name 없음")
                continue
            if name in tables:
                errors.append(f"표 이름 중복: {name} (표는 한 노드에만 적는다)")
            cols = t.get("cols")
            if not isinstance(cols, list) or not cols:
                errors.append(f"{nid}: 표 {name}에 cols 없음")
                cols = []
            names = set()
            for c in cols:
                cname = c if isinstance(c, str) else (c.get("name") if isinstance(c, dict) else None)
                if not cname:
                    errors.append(f"{nid}: 표 {name}에 이름 없는 칸이 있음")
                    continue
                names.add(cname)
                if isinstance(c, dict) and c.get("key") and not set(str(c["key"]).split()) <= {"PK", "FK"}:
                    errors.append(f"{nid}: {name}.{cname}의 key는 PK / FK / \"PK FK\" 중 하나")
            tables[name] = names
    # 다른 표를 가리키는 칸(ref)과 표를 쓰는 노드(uses_tables)는 표를 다 모은 뒤 본다
    for n in nodes:
        if not isinstance(n, dict) or not n.get("id"):
            continue
        nid = n["id"]
        for t in n.get("tables") or []:
            for c in (t.get("cols") or []) if isinstance(t, dict) else []:
                ref = c.get("ref") if isinstance(c, dict) else None
                if not ref:
                    continue
                tname, _, cname = str(ref).partition(".")
                if tname not in tables or (cname and cname not in tables[tname]):
                    errors.append(f"{nid}: {t.get('name')}.{c.get('name')}의 ref({ref})가 가리키는 표·칸이 없음")
        for j, u in enumerate(n.get("uses_tables") or []):
            if not isinstance(u, dict) or u.get("table") not in tables:
                errors.append(f"{nid}: uses_tables[{j}]의 표가 어느 노드의 tables에도 없음")
            elif u.get("how") not in ("read", "write"):
                errors.append(f"{nid}: uses_tables[{j}]의 how는 read / write 중 하나")
    return errors


def fingerprint(node: dict) -> str:
    """정리 페이지를 다시 만들어야 하는지 판단하는 값. 이 칸들이 바뀌면 다시 만든다."""
    key = {k: node.get(k) for k in ("label", "what", "why", "evidence", "tables") if k != "tables" or node.get("tables")}
    return hashlib.sha1(json.dumps(key, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:12]


def profile_id(text: str) -> str:
    m = re.search(r"^---\s*\n(.*?)\n---", text, re.S)
    if m:
        idm = re.search(r"^id:\s*(\S+)", m.group(1), re.M)
        if idm:
            return idm.group(1)
    return "default"


def check_evidence(root: Path, page_md: str) -> list[dict]:
    """정리 페이지 「## 근거」 절의 `파일:줄`이 실제로 있는지 본다."""
    sec = re.search(r"^##\s*근거\s*$(.*?)(?=^##\s|\Z)", page_md, re.M | re.S)
    if not sec:
        return [{"ref": "(근거 절 없음)", "ok": False, "reason": "「## 근거」 절이 없음"}]
    results = []
    for file, start, end in EVIDENCE_RE.findall(sec.group(1)):
        ref = f"{file}:{start}" + (f"-{end}" if end else "")
        path = (root / file).resolve()
        if root not in path.parents and path != root:
            results.append({"ref": ref, "ok": False, "reason": "프로젝트 밖 경로"})
            continue
        if not path.is_file():
            results.append({"ref": ref, "ok": False, "reason": "파일 없음"})
            continue
        try:
            n_lines = sum(1 for _ in path.open(encoding="utf-8", errors="replace"))
        except OSError as exc:
            results.append({"ref": ref, "ok": False, "reason": f"읽기 실패: {exc}"})
            continue
        s, e = int(start), int(end or start)
        if s < 1 or e < s or e > n_lines:
            results.append({"ref": ref, "ok": False, "reason": f"줄 범위 밖 (파일 {n_lines}줄)"})
        else:
            results.append({"ref": ref, "ok": True, "reason": ""})
    if not results:
        results.append({"ref": "(근거 없음)", "ok": False, "reason": "`파일:줄` 형식 근거가 없음"})
    return results


# ---------------------------------------------------------------- 저장소

class Store:
    def __init__(self, root: Path, state_dir: str | None = None):
        self.root = root.resolve()
        # 상태 폴더는 기본적으로 프로젝트 안. 손대면 안 되는 저장소면 --state-dir로 밖에 둔다
        self.dir = Path(state_dir).resolve() if state_dir else self.root / ".flow-tutor"
        self.flow_path = self.dir / "flow.json"
        self.state_path = self.dir / "state.json"
        self.profile_path = self.dir / "profile.md"
        self.pages_dir = self.dir / "pages"
        self.logs_dir = self.dir / "logs"
        self.lock = threading.RLock()
        self.flow: dict | None = None
        self.flow_error: str | None = None
        self.flow_mtime = 0.0
        self.version = 0
        self.state = self._load_state()

    # state.json: {"pages": {id: {...}}, "understood": {id: true}, "jobs": {id: {...}}}
    def _load_state(self) -> dict:
        try:
            st = json.loads(self.state_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            st = {}
        st.setdefault("pages", {})
        st.setdefault("understood", {})
        st["jobs"] = {}  # 실행 기록은 다시 켤 때 비운다 (실패한 노드도 다시 시도)
        return st

    def save_state(self) -> None:
        with self.lock:
            self.dir.mkdir(parents=True, exist_ok=True)
            tmp = self.state_path.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(self.state, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp, self.state_path)
            self.version += 1

    def reload_flow(self) -> bool:
        """flow.json이 바뀌었으면 다시 읽는다. 바뀌었으면 True."""
        try:
            mtime = self.flow_path.stat().st_mtime
        except FileNotFoundError:
            with self.lock:
                if self.flow_error != "flow.json 없음":
                    self.flow, self.flow_error = None, "flow.json 없음"
                    self.version += 1
                    return True
            return False
        if mtime == self.flow_mtime:
            return False
        self.flow_mtime = mtime
        try:
            flow = json.loads(self.flow_path.read_text(encoding="utf-8"))
            errors = validate(flow)
        except (OSError, json.JSONDecodeError) as exc:
            flow, errors = None, [f"flow.json을 읽지 못함: {exc}"]
        with self.lock:
            if errors:
                # 쓰는 중에 읽었을 수도 있으니 마지막 정상 흐름도는 그대로 두고 오류만 띄운다
                self.flow_error = "; ".join(errors)
            else:
                self.flow, self.flow_error = flow, None
            self.version += 1
        return True

    def profile_text(self) -> str:
        try:
            return self.profile_path.read_text(encoding="utf-8")
        except OSError:
            return ""

    def page_path(self, nid: str) -> Path:
        return self.pages_dir / f"{nid}.md"

    def snapshot(self) -> dict:
        """화면에 보낼 전체 상태."""
        with self.lock:
            flow = self.flow
            pages = {}
            if flow:
                for n in flow["nodes"]:
                    nid = n["id"]
                    info = dict(self.state["pages"].get(nid, {}))
                    p = self.page_path(nid)
                    if info and p.is_file():
                        info["md"] = strip_frontmatter(p.read_text(encoding="utf-8"))
                        info["stale"] = info.get("fingerprint") != fingerprint(n)
                    elif info:
                        info = {}
                    job = self.state["jobs"].get(nid)
                    if job:
                        info["job"] = job
                    if info:
                        pages[nid] = info
            return {
                "version": self.version,
                "flow": flow,
                "flow_error": self.flow_error,
                "profile": profile_id(self.profile_text()),
                "pages": pages,
                "understood": dict(self.state["understood"]),
            }


def strip_frontmatter(md: str) -> str:
    return re.sub(r"^---\s*\n.*?\n---\s*\n", "", md, count=1, flags=re.S)


# ---------------------------------------------------------------- 정리 세션

def build_prompt(store: Store, node: dict) -> str:
    flow = store.flow or {}
    edges = flow.get("edges") or []
    labels = {n["id"]: n["label"] for n in flow.get("nodes", [])}
    ins = [f"- {labels.get(e['from'], e['from'])} → 이 노드" + (f" ({e['label']})" if e.get("label") else "")
           for e in edges if e.get("to") == node["id"]]
    outs = [f"- 이 노드 → {labels.get(e['to'], e['to'])}" + (f" ({e['label']})" if e.get("label") else "")
            for e in edges if e.get("from") == node["id"]]
    rules = SUMMARIZER_RULES.read_text(encoding="utf-8")
    profile = store.profile_text() or "(프로필 없음 — 기본값: 짧게, 비유 하나)"
    return f"""너는 flow-tutor의 **정리 세션**이다. 감시 프로그램이 자동으로 실행한 읽기 전용 작업이다.
다른 지침 노트나 문서를 찾지 말고, 아래 규칙과 자료만으로 일한다. 파일을 고치거나 만들지 않는다.
최종 출력은 정리 페이지 마크다운 **하나뿐**이어야 한다 (앞뒤 인사·설명 없이 `# `로 시작).

# 규칙
{rules}

# 흐름도 제목
{flow.get('title', '')}

# 정리할 노드
```json
{json.dumps(node, ensure_ascii=False, indent=2)}
```

# 앞뒤 연결
{chr(10).join(ins + outs) or '(연결 없음)'}

# 학습 프로필
{profile}
"""


def agent_command(args) -> list[str]:
    if args.agent_cmd:
        return shlex.split(args.agent_cmd)
    cmd = list(AGENT_CMDS[args.agent])
    if args.model:
        # codex는 마지막 인자가 '-'(표준 입력)라서 그 앞에 넣는다
        pos = len(cmd) - 1 if args.agent == "codex" else len(cmd)
        cmd[pos:pos] = [MODEL_FLAG[args.agent], args.model]
    return cmd


def extract_page(stdout: str) -> str | None:
    text = stdout.strip()
    # 코드 블록으로 감싸 출력한 경우 벗긴다
    m = re.match(r"^```(?:markdown|md)?\s*\n(.*)\n```$", text, re.S)
    if m:
        text = m.group(1).strip()
    idx = text.find("# ")
    if idx == -1:
        return None
    if idx > 0 and text[idx - 1] != "\n":
        idx = text.find("\n# ")
        if idx == -1:
            return None
        idx += 1
    return text[idx:].strip() + "\n"


def run_job(store: Store, args, nid: str) -> None:
    with store.lock:
        node = next((n for n in (store.flow or {}).get("nodes", []) if n["id"] == nid), None)
        if not node or node.get("status") != "done":
            store.state["jobs"].pop(nid, None)
            store.save_state()
            return
        fp = fingerprint(node)
        prompt = build_prompt(store, node)
        store.state["jobs"][nid] = {"status": "running", "fingerprint": fp, "started": now()}
        store.save_state()
    cmd = agent_command(args)
    log(f"정리 시작: {nid} ({' '.join(cmd[:2])})")
    store.logs_dir.mkdir(parents=True, exist_ok=True)
    error = None
    page = None
    try:
        proc = subprocess.run(cmd, input=prompt, capture_output=True, text=True,
                              cwd=store.root, timeout=args.timeout)
        (store.logs_dir / f"{nid}.log").write_text(
            f"$ {shlex.join(cmd)}\n[exit {proc.returncode}]\n--- stdout ---\n{proc.stdout}\n--- stderr ---\n{proc.stderr}",
            encoding="utf-8")
        if proc.returncode != 0:
            last = (proc.stderr.strip().splitlines() or [""])[-1][:200]
            error = f"정리 세션 종료 코드 {proc.returncode}: {last} (logs/{nid}.log)"
        else:
            page = extract_page(proc.stdout)
            if not page:
                error = f"출력에서 정리 페이지를 찾지 못함 (logs/{nid}.log)"
    except FileNotFoundError:
        error = f"명령을 찾지 못함: {cmd[0]}"
    except subprocess.TimeoutExpired:
        error = f"{args.timeout}초 안에 끝나지 않음"

    with store.lock:
        if error:
            store.state["jobs"][nid] = {"status": "failed", "fingerprint": fp, "error": error, "finished": now()}
            store.save_state()
            log(f"정리 실패: {nid} — {error}")
            return
        store.pages_dir.mkdir(parents=True, exist_ok=True)
        pid = profile_id(store.profile_text())
        front = (f"---\nnode: {nid}\nprofile: {pid}\nfingerprint: {fp}\n"
                 f"generated: {now()}\nagent: {cmd[0]}\n---\n\n")
        store.page_path(nid).write_text(front + page, encoding="utf-8")
        checks = check_evidence(store.root, page)
        store.state["pages"][nid] = {"fingerprint": fp, "updated": now(), "checks": checks}
        store.state["jobs"].pop(nid, None)
        store.save_state()
    bad = [c for c in checks if not c["ok"]]
    log(f"정리 완료: {nid} → pages/{nid}.md (근거 {len(checks) - len(bad)}/{len(checks)} 확인)")


def pending_nodes(store: Store) -> list[str]:
    """정리 페이지를 (다시) 만들어야 하는 done 노드."""
    out = []
    with store.lock:
        if not store.flow:
            return out
        for n in store.flow["nodes"]:
            if n.get("status") != "done":
                continue
            nid, fp = n["id"], fingerprint(n)
            job = store.state["jobs"].get(nid)
            if job and (job["status"] in ("queued", "running") or job.get("fingerprint") == fp):
                continue  # 진행 중이거나, 같은 내용으로 이미 실패함
            page = store.state["pages"].get(nid)
            if page and page.get("fingerprint") == fp and store.page_path(nid).is_file():
                continue
            out.append(nid)
    return out


# ---------------------------------------------------------------- 화면 서버

def make_handler(store: Store):
    viewer_html = VIEWER.read_text(encoding="utf-8")

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):  # 접속 로그는 찍지 않는다
            pass

        def _send(self, code: int, body: bytes, ctype: str) -> None:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if self.path in ("/", "/index.html"):
                self._send(200, viewer_html.encode(), "text/html; charset=utf-8")
            elif self.path == "/api/state":
                body = json.dumps(store.snapshot(), ensure_ascii=False).encode()
                self._send(200, body, "application/json; charset=utf-8")
            else:
                self._send(404, b"not found", "text/plain")

        def do_POST(self):
            # 다른 사이트에서 보내는 요청을 막기 위해 JSON 요청만 받는다 (교차 출처면 사전 요청에서 막힘)
            if self.path != "/api/understood" or not self.headers.get("Content-Type", "").startswith("application/json"):
                self._send(400, b"bad request", "text/plain")
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
                data = json.loads(self.rfile.read(min(length, 10_000)))
                nid, value = data["id"], bool(data["value"])
            except (ValueError, KeyError, TypeError):
                self._send(400, b"bad json", "text/plain")
                return
            with store.lock:
                ids = {n["id"] for n in (store.flow or {}).get("nodes", [])}
                if nid not in ids:
                    self._send(404, b"no node", "text/plain")
                    return
                if value:
                    store.state["understood"][nid] = True
                else:
                    store.state["understood"].pop(nid, None)
                store.save_state()
            self._send(200, b'{"ok":true}', "application/json")

    return Handler


# ---------------------------------------------------------------- 명령

def cmd_init(args) -> int:
    store = Store(Path(args.root), args.state_dir)
    store.pages_dir.mkdir(parents=True, exist_ok=True)
    made = []
    if not store.profile_path.exists():
        tpl = PROFILE_TEMPLATE.read_text(encoding="utf-8")
        m = re.search(r"```markdown\n(.*?)\n```", tpl, re.S)
        store.profile_path.write_text((m.group(1) if m else tpl) + "\n", encoding="utf-8")
        made.append("profile.md")
    print(f"{store.dir} 준비됨" + (f" (새로 만듦: {', '.join(made)})" if made else ""))
    return 0


def cmd_check(args) -> int:
    store = Store(Path(args.root), args.state_dir)
    store.reload_flow()
    if store.flow_error:
        print("flow.json 형식 오류:", file=sys.stderr)
        for e in store.flow_error.split("; "):
            print(f"  - {e}", file=sys.stderr)
        return 1
    n = len(store.flow["nodes"])
    print(f"flow.json 정상 (노드 {n}개, current: {store.flow.get('current') or '없음'})")
    return 0


def cmd_render(args) -> int:
    store = Store(Path(args.root), args.state_dir)
    store.reload_flow()
    if not store.flow:
        print(store.flow_error, file=sys.stderr)
        return 1
    payload = json.dumps(store.snapshot(), ensure_ascii=False).replace("</", "<\\/")
    html = VIEWER.read_text(encoding="utf-8").replace("/*__FLOW_DATA__*/null", payload)
    out = Path(args.out) if args.out else store.dir / "flow.html"
    out.write_text(html, encoding="utf-8")
    print(out.resolve())
    return 0


def cmd_watch(args) -> int:
    store = Store(Path(args.root), args.state_dir)
    if not args.agent_cmd and not shutil.which(AGENT_CMDS[args.agent][0]):
        print(f"'{AGENT_CMDS[args.agent][0]}' 명령을 찾지 못함. 설치하거나 --agent / --agent-cmd를 바꿔 주세요.", file=sys.stderr)
        return 1
    store.reload_flow()
    if store.flow_error:
        log(f"흐름도 오류: {store.flow_error}")

    jobs: queue.Queue[str] = queue.Queue()

    def enqueue_pending() -> None:
        for nid in pending_nodes(store):
            with store.lock:
                store.state["jobs"][nid] = {"status": "queued", "queued": now()}
                store.save_state()
            jobs.put(nid)
            log(f"정리 대기: {nid}")

    if args.once:
        enqueue_pending()
        while not jobs.empty():
            run_job(store, args, jobs.get())
        return 0

    def worker() -> None:
        while True:
            run_job(store, args, jobs.get())

    try:
        server = ThreadingHTTPServer(("127.0.0.1", args.port), make_handler(store))
    except OSError as exc:
        print(f"포트 {args.port}을(를) 열지 못함 ({exc.strerror}). 다른 감시 프로그램이 켜져 있거나 다른 프로그램이 쓰는 중. --port로 바꿔 주세요.", file=sys.stderr)
        return 1
    threading.Thread(target=worker, daemon=True).start()
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{args.port}/"
    log(f"흐름도 화면: {url}  (끄려면 Ctrl+C)")
    if not args.no_open:
        webbrowser.open(url)

    try:
        while True:
            if store.reload_flow():
                if store.flow_error:
                    log(f"흐름도 오류: {store.flow_error}")
                elif store.flow:
                    log(f"흐름도 갱신 (current: {store.flow.get('current') or '없음'})")
            enqueue_pending()
            time.sleep(args.interval)
    except KeyboardInterrupt:
        log("감시 종료")
        server.shutdown()
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="flow-tutor 감시 프로그램")
    sub = ap.add_subparsers(dest="cmd", required=True)

    def common(p):
        p.add_argument("--root", default=".", help="작업 중인 프로젝트 루트 (기본: 현재 폴더)")
        p.add_argument("--state-dir", help="상태 폴더 위치 (기본: <root>/.flow-tutor). 프로젝트에 파일을 만들면 안 될 때 밖으로")

    p = sub.add_parser("init", help=".flow-tutor/ 와 학습 프로필 양식 만들기")
    common(p)
    p = sub.add_parser("check", help="flow.json 형식 검사")
    common(p)
    p = sub.add_parser("render", help="지금 상태를 정적 HTML 한 장으로 저장")
    common(p)
    p.add_argument("--out")
    p = sub.add_parser("watch", help="감시 + 정리 세션 자동 실행 + 실시간 화면")
    common(p)
    p.add_argument("--agent", choices=sorted(AGENT_CMDS), default="claude")
    p.add_argument("--model", help="정리 세션 모델 (예: sonnet)")
    p.add_argument("--agent-cmd", help="정리 세션 명령을 직접 지정 (프롬프트는 표준 입력으로 전달)")
    p.add_argument("--port", type=int, default=8765)
    p.add_argument("--interval", type=float, default=1.0, help="flow.json 확인 주기(초)")
    p.add_argument("--timeout", type=int, default=600, help="정리 세션 하나의 제한 시간(초)")
    p.add_argument("--once", action="store_true", help="밀린 정리만 하고 끝내기 (화면 없음)")
    p.add_argument("--no-open", action="store_true", help="브라우저를 자동으로 열지 않기")

    args = ap.parse_args()
    return {"init": cmd_init, "check": cmd_check, "render": cmd_render, "watch": cmd_watch}[args.cmd](args)


if __name__ == "__main__":
    sys.exit(main())
