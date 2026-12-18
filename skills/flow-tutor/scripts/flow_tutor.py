#!/usr/bin/env python3
"""flow-tutor 감시 프로그램 (AI 아님, 표준 라이브러리만 사용).

하는 일
  - 흐름도가 없으면 브라우저에 시작 화면을 띄우고, 고른 설정으로 분석 세션을 실행해 흐름도 초안을 만든다
    (초안은 화면에서 확인받은 뒤에 flow.json 이 된다)
  - 개발 세션이 쓰는 flow.json 을 지켜본다
  - 노드가 done 이 되면 정리 세션(claude -p / codex exec / agy --print)을 읽기 전용으로 실행하고,
    출력된 정리 페이지를 상태 폴더(<위치>/<프로젝트 이름>-data/)의 pages/<노드 id>.md 로 저장한다
  - 정리 페이지의 근거 코드(`파일:줄`)가 실제로 있는지 검사한다
  - 정리 · 분석 세션의 토큰 사용량을 logs/usage.jsonl 에 남긴다 (claude · agy)
  - 흐름도 화면을 로컬 서버(127.0.0.1)로 띄우고 실시간으로 갱신한다

파일마다 쓰는 쪽은 하나다
  flow.json        개발 세션 (처음 한 번은 감시 프로그램이 확인받은 초안을 옮겨 둔다)
  flow.draft.json  감시 프로그램 (분석 세션이 만든 초안)
  pages/*.md       감시 프로그램 (정리 세션의 출력을 받아 저장)
  state.json       감시 프로그램 (정리 상태 · 근거 검사 · 이해 표시)
  config.json      감시 프로그램 (시작 화면에서 고른 정리 세션 · 모델 · 학습 프로필 값)
  profile.md       감시 프로그램 (시작 화면) 또는 사용자

사용법
  python3 flow_tutor.py init  [--root 프로젝트]
  python3 flow_tutor.py check [--root 프로젝트]
  python3 flow_tutor.py watch [--root 프로젝트] [--agent claude|codex|antigravity] [--model 모델]
                              [--agent-cmd "명령"] [--port 8765] [--once] [--no-open]
  python3 flow_tutor.py render [--root 프로젝트] [--out 파일]

  개발 세션용 (flow.json 을 통째로 읽지 않고 기록)
  python3 flow_tutor.py list  [--edges]
  python3 flow_tutor.py show  <id>
  python3 flow_tutor.py start <id>
  python3 flow_tutor.py done  <id> --what "…" --why "…" -e 파일:줄[:설명] … [--next <id>]
  python3 flow_tutor.py usage            정리 · 분석 세션 토큰 사용량 합계 (logs/usage.jsonl)

  모든 명령에 --state-dir <폴더>를 주면 프로젝트 안 flow-tutor/ 대신 그 폴더를 위치로 쓴다 (그 안에 <이름>.html · <이름>-data/)
  (프로젝트 저장소에 아무 파일도 만들면 안 될 때). 시작 화면에서 정한 위치는
  ~/.flow-tutor/projects.json 에 적어 두므로 다음부터는 붙이지 않아도 된다.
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
import socket
import subprocess
import tempfile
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
ANALYZE_RULES = SKILL_DIR / "references" / "analyze.md"
FLOW_SCHEMA = SKILL_DIR / "references" / "flow-schema.md"
POINTERS = Path(os.environ.get("FLOW_TUTOR_HOME") or Path.home() / ".flow-tutor") / "projects.json"   # 프로젝트 → 상태 폴더 (프로젝트 밖에 둔 경우를 찾으려고)
PROFILE_TEMPLATE = SKILL_DIR / "references" / "profile-template.md"
IS_WINDOWS = os.name == "nt"


def replace_file(src, dst) -> None:
    """os.replace. 윈도우는 다른 쪽(화면 서버 · 백신 등)이 파일을 잠깐 열고 있으면 실패하므로 몇 번 다시 시도한다."""
    for attempt in range(10):
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            if not IS_WINDOWS or attempt == 9:
                raise
            time.sleep(0.05 * (attempt + 1))


def resolve_cmd(cmd: list[str]) -> list[str]:
    """명령 이름을 실제 실행 파일 경로로 바꾼다. 윈도우는 npm 으로 깐 codex · claude 가 codex.cmd 같은
    파일이라 이름만으로는 실행되지 않는다. 못 찾으면 그대로 두어 FileNotFoundError 가 나게 한다."""
    found = shutil.which(cmd[0]) if cmd else None
    return [found, *cmd[1:]] if found else list(cmd)


def split_cmd(text: str) -> list[str]:
    """--agent-cmd 문자열을 나눈다. 윈도우 경로(C:\\...)의 역슬래시가 사라지지 않게 윈도우는 따로 처리한다."""
    if not IS_WINDOWS:
        return shlex.split(text)
    parts = shlex.split(text, posix=False)
    return [x[1:-1] if len(x) >= 2 and x[0] == x[-1] and x[0] in "\"'" else x for x in parts]


# 정리 · 분석 세션과 주고받는 글자는 UTF-8 로 고정 (한국어 윈도우 기본값 cp949 로 깨지지 않게)
AGENT_IO = {"text": True, "encoding": "utf-8", "errors": "replace"}

VALID_STATUS = {"todo", "current", "done"}
ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]*$")
EVIDENCE_RE = re.compile(r"`([^`\s:]+):(\d+)(?:-(\d+))?`")

# 정리 세션은 읽기만 한다. 페이지는 표준 출력으로 받아 감시 프로그램이 저장한다.
AGENT_CMDS = {
    "claude": [
        "claude", "-p", "--no-session-persistence",
        "--strict-mcp-config",  # MCP 서버를 띄우지 않는다
        "--disable-slash-commands", "--tools", "Read,Grep,Glob",  # 스킬 목록 · 안 쓰는 도구 설명을 빼서 기본 토큰을 줄인다
        "--output-format", "json",  # 사용량(토큰 · 비용)을 받으려고
        "--allowedTools", "Read", "Grep", "Glob",
        "--disallowedTools", "Edit", "Write", "NotebookEdit", "Bash",
    ],
    "codex": ["codex", "exec", "--sandbox", "read-only", "--skip-git-repo-check", "-"],
    # Antigravity CLI: 프롬프트를 표준 입력으로 받지 않고 --print 인자로 받는다.
    # 실행 폴더는 빈 임시 폴더로 하고, 프로젝트는 read_file 로만 허용해 OS 샌드박스에서 읽기 전용으로 붙인다.
    # 설정은 --settings 로 이번 실행에만 준다 (사용자 settings.json 은 건드리지 않음). → run_agent()
    "antigravity": ["agy", "--sandbox", "--disable-slash-commands", "--output-format", "json"],
}
MODEL_FLAG = {"claude": "--model", "codex": "-m", "antigravity": "--model"}
# 모델을 고르지 않았을 때. 정리는 단순 작업이라 사용자 기본 모델(더 비쌀 수 있음) 대신 opus 로 (2026-12-17 비교: README 「토큰」)
DEFAULT_MODEL = {"claude": "opus"}
AGENT_LABEL = {"claude": "claude -p", "codex": "codex exec", "antigravity": "agy --print"}
AGY_PROMPT_ARG_MAX = 100_000   # 이보다 긴 프롬프트는 임시 폴더의 파일로 넘긴다

# 상태 폴더 찾기에서 보지 않는 폴더 (외부 패키지 · 빌드 결과 · 엔진 캐시)
SKIP_DIRS = {".git", "node_modules", "Library", "Temp", "Logs", "obj", "bin", "dist", "build", "vendor", "Packages",
             "PackageCache", ".venv", "venv", "__pycache__", ".next", ".flow-tutor", "target", ".gradle", ".idea", ".vscode"}
CODE_EXT = {".py", ".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx", ".cs", ".go", ".rs", ".java", ".kt", ".swift", ".rb",
            ".php", ".c", ".cc", ".cpp", ".h", ".hpp", ".lua", ".gd", ".dart", ".scala", ".sql", ".vue", ".svelte"}
DOC_DIRS = ("docs", "doc", "design", "plan", "plans", "planning", "spec", "specs")
DOC_WORDS = ("기획", "설계", "spec", "design", "prd")


def elapsed(t0: float) -> str:
    sec = int(time.time() - t0)
    return f"{sec // 60}분 {sec % 60}초" if sec >= 60 else f"{sec}초"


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
    # 근거 줄은 목록 항목 맨 앞의 `파일:줄`만 본다. 설명 속 `server:7600` 같은 주소:포트는 근거가 아니다
    refs = [m.groups() for line in sec.group(1).splitlines()
            if (m := re.match(r"\s*(?:[-*]|\d+\.)\s+" + EVIDENCE_RE.pattern, line))]
    for file, start, end in refs:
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


# ---------------------------------------------------------------- 상태 폴더 위치

def _pointers() -> dict:
    try:
        return json.loads(POINTERS.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}


def remember_state_dir(root: Path, state_dir: Path) -> None:
    data = _pointers()
    data[str(root.resolve())] = str(state_dir.resolve())
    POINTERS.parent.mkdir(parents=True, exist_ok=True)
    tmp = POINTERS.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    replace_file(tmp, POINTERS)


# 상태 폴더(사용자가 고른 위치) 안의 배치:
#   <위치>/<프로젝트 이름>.html   — 「HTML로 저장」으로 덮어쓰는 보기 전용 화면
#   <위치>/<프로젝트 이름>-data/  — flow.json · state.json · pages/ · logs/ · config.json · profile.md
DATA_FILES = ("flow.json", "flow.draft.json", "state.json", "config.json", "profile.md")


def data_dir_of(root: Path, place: Path) -> Path:
    return place / f"{root.name}-data"


def html_path_of(root: Path, place: Path) -> Path:
    return place / f"{root.name}.html"


def legacy_layout(place: Path) -> bool:
    """자료 파일이 위치 바로 아래에 흩어져 있던 예전 배치인가."""
    return (place / "flow.json").is_file() or (place / "flow.draft.json").is_file() \
        or ((place / "config.json").is_file() and (place / "profile.md").is_file())


def migrate_legacy(root: Path, place: Path) -> list[str]:
    """예전 배치면 flow-tutor가 만든 파일만 <이름>-data/ 로 옮긴다. 다른 파일(바탕화면 등)은 건드리지 않는다."""
    data = data_dir_of(root, place)
    if data.exists() or not legacy_layout(place):
        return []
    ids: set[str] = set()
    for name in ("flow.json", "flow.draft.json"):
        try:
            ids |= {n["id"] for n in json.loads((place / name).read_text(encoding="utf-8"))["nodes"]}
        except (OSError, ValueError, KeyError, TypeError):
            pass
    data.mkdir(parents=True)
    moved = []
    for name in DATA_FILES:
        if (place / name).is_file():
            replace_file(place / name, data / name)
            moved.append(name)
    rules = {"pages": lambda f: f.suffix == ".md" and f.stem in ids,
             "logs": lambda f: f.suffix == ".log" and (f.stem in ids or f.stem.startswith("analyze-"))}
    for sub, ok in rules.items():
        src = place / sub
        if not src.is_dir():
            continue
        files = [f for f in src.iterdir() if f.is_file() and ok(f)]
        if not files:
            continue
        (data / sub).mkdir(exist_ok=True)
        for f in files:
            replace_file(f, data / sub / f.name)
        moved.append(f"{sub}/ {len(files)}개")
        try:
            src.rmdir()   # 비었을 때만 지워진다
        except OSError:
            pass
    return moved


# 프로젝트 안에 둘 때의 폴더. Finder · 탐색기에서 바로 보이게 점 없이 쓴다 (예전 이름은 숨김 폴더 .flow-tutor)
IN_PROJECT = "flow-tutor"
OLD_IN_PROJECT = ".flow-tutor"
GITIGNORE_LINE = f"/{IN_PROJECT}/"


def in_project_dir(root: Path) -> Path:
    return root.resolve() / IN_PROJECT


def is_state_place(root: Path, place: Path) -> bool:
    """이 폴더가 flow-tutor 결과 폴더인가 (같은 이름의 다른 폴더와 구분하려고)."""
    root = root.resolve()
    return place.is_dir() and (data_dir_of(root, place).is_dir() or html_path_of(root, place).is_file()
                               or legacy_layout(place))


def ensure_gitignore(root: Path) -> bool:
    """프로젝트 .gitignore 에 /flow-tutor/ 를 넣는다 (이미 있으면 그대로). 넣었으면 True."""
    gi = root.resolve() / ".gitignore"
    try:
        text = gi.read_text(encoding="utf-8")
    except FileNotFoundError:
        text = ""
    if any(line.strip() in (GITIGNORE_LINE, IN_PROJECT, IN_PROJECT + "/", "/" + IN_PROJECT) for line in text.splitlines()):
        return False
    add = ("" if not text or text.endswith("\n") else "\n") + ("\n" if text else "") \
        + f"# flow-tutor 결과 (흐름도 · 정리 페이지)\n{GITIGNORE_LINE}\n"
    with gi.open("a", encoding="utf-8", newline="") as fh:
        fh.write(add)
    return True


def migrate_hidden(root: Path) -> Path | None:
    """예전 숨김 폴더 .flow-tutor/ 를 flow-tutor/ 로 옮긴다. 옮겼으면 새 경로."""
    root = root.resolve()
    old, new = root / OLD_IN_PROJECT, root / IN_PROJECT
    if not old.is_dir():
        return None
    if new.exists():
        log(f"주의: {old} 와 {new} 가 둘 다 있어 옮기지 않았어요. {old} 를 쓰고 있어요")
        return None
    replace_file(old, new)
    inner = new / ".gitignore"   # 예전에 폴더 안에 두던 git 제외 파일 — 이제 프로젝트 .gitignore 가 맡는다
    try:
        if inner.read_text(encoding="utf-8").startswith("# flow-tutor 상태 폴더"):
            inner.unlink()
    except OSError:
        pass
    if ensure_gitignore(root):
        log(f"프로젝트 .gitignore 에 {GITIGNORE_LINE} 를 넣었어요")
    data = _pointers()
    if data.get(str(root)) == str(old):
        remember_state_dir(root, new)
    log(f"결과 폴더를 보이는 폴더로 옮김: {old} → {new}")
    return new


def resolve_state_dir(root: Path, state_dir: str | None) -> tuple[str | None, bool]:
    """(상태 폴더, 정해졌나). --state-dir > 적어 둔 위치 > 프로젝트 안 flow-tutor/ 가 이미 있으면 그것.
    예전 숨김 폴더 .flow-tutor/ 는 watch 가 켤 때 옮긴다 (migrate_hidden). 그 전에는 그대로 읽는다."""
    if state_dir:
        return state_dir, True
    saved = _pointers().get(str(root.resolve()))
    if saved:
        return saved, True
    old = root.resolve() / OLD_IN_PROJECT   # 아직 안 옮겼거나, 둘 다 있어 못 옮긴 경우
    if old.is_dir() and is_state_place(root, old):
        return str(old), True
    return None, is_state_place(root, in_project_dir(root))


# ---------------------------------------------------------------- 저장소

class Store:
    def __init__(self, root: Path, state_dir: str | None = None):
        self.root = root.resolve()
        # 상태 폴더는 기본적으로 프로젝트 안. 손대면 안 되는 저장소면 --state-dir로 밖에 둔다
        self.lock = threading.RLock()
        self.version = 0
        self.extra = None   # 감시 프로그램이 화면에 더 보낼 것 (시작 화면 정보) — 함수
        self.set_dir(state_dir)

    def set_dir(self, state_dir: str | None) -> None:
        """상태 폴더를 (다시) 정한다. 시작 화면에서 위치를 고르면 바뀐다."""
        with self.lock:
            self.place = Path(state_dir).expanduser().resolve() if state_dir else self.root / IN_PROJECT
            data = data_dir_of(self.root, self.place)
            # 예전 배치(위치 바로 아래 flow.json)는 watch가 옮기기 전까지 그대로 읽는다
            self.dir = self.place if not data.exists() and legacy_layout(self.place) else data
            self.html_path = html_path_of(self.root, self.place)
            self.flow_path = self.dir / "flow.json"
            self.draft_path = self.dir / "flow.draft.json"
            self.state_path = self.dir / "state.json"
            self.profile_path = self.dir / "profile.md"
            self.config_path = self.dir / "config.json"
            self.pages_dir = self.dir / "pages"
            self.logs_dir = self.dir / "logs"
            self.flow: dict | None = None
            self.is_draft = False
            self.flow_error: str | None = None
            self.flow_mtime = 0.0
            self.state = self._load_state()
            self.version += 1

    def load_config(self) -> dict:
        try:
            return json.loads(self.config_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {}

    def save_config(self, cfg: dict) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        tmp = self.config_path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
        replace_file(tmp, self.config_path)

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
            replace_file(tmp, self.state_path)
            self.version += 1

    def reload_flow(self) -> bool:
        """flow.json(없으면 초안 flow.draft.json)이 바뀌었으면 다시 읽는다. 바뀌었으면 True."""
        path, draft = (self.flow_path, False) if self.flow_path.is_file() else (self.draft_path, True)
        try:
            mtime = path.stat().st_mtime
        except FileNotFoundError:
            with self.lock:
                if self.flow_error != "flow.json 없음" or self.flow is not None:
                    self.flow, self.is_draft, self.flow_error, self.flow_mtime = None, False, "flow.json 없음", 0.0
                    self.version += 1
                    return True
            return False
        if mtime == self.flow_mtime and draft == self.is_draft:
            return False
        self.flow_mtime = mtime
        try:
            flow = json.loads(path.read_text(encoding="utf-8"))
            errors = validate(flow)
        except (OSError, json.JSONDecodeError) as exc:
            flow, errors = None, [f"{path.name}을 읽지 못함: {exc}"]
        with self.lock:
            if errors:
                # 쓰는 중에 읽었을 수도 있으니 마지막 정상 흐름도는 그대로 두고 오류만 띄운다
                self.flow_error = "; ".join(errors)
            else:
                self.flow, self.is_draft, self.flow_error = flow, draft, None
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
            snap = {
                "version": self.version,
                "flow": flow,
                "draft": self.is_draft,
                "flow_error": None if self.flow_error == "flow.json 없음" else self.flow_error,
                "profile": profile_id(self.profile_text()),
                "profile_line": profile_line(self.profile_text()),
                "pages": pages,
                "understood": dict(self.state["understood"]),
                "progress": page_progress(self),
            }
            if self.extra:   # watch 화면에서만: 「HTML로 저장」 정보
                saved = self.state.get("saved") or {}
                snap["save"] = {"path": str(self.html_path), "at": saved.get("at"),
                                "dirty": bool(flow) and saved.get("sig") != self.content_sig(snap)}
        if self.extra:
            snap["setup"] = self.extra()
        return snap

    @staticmethod
    def content_sig(snap: dict) -> str:
        """저장본에 들어가는 내용(흐름도 · 정리 페이지 · 이해 표시 · 프로필)의 지문. 진행 중 표시는 뺀다."""
        pages = {k: {kk: vv for kk, vv in v.items() if kk != "job"} for k, v in snap["pages"].items()}
        body = json.dumps([snap["flow"], pages, snap["understood"], snap["profile_line"]], ensure_ascii=False, sort_keys=True)
        return hashlib.sha1(body.encode()).hexdigest()

    def save_html(self, out: Path | None = None) -> Path:
        """지금 상태를 보기 전용 HTML 한 장으로 저장한다 (기본: <위치>/<프로젝트 이름>.html, 덮어쓰기)."""
        with self.lock:
            extra, self.extra = self.extra, None
            try:
                snap = self.snapshot()
            finally:
                self.extra = extra
            snap["saved_at"] = now()
            snap["project"] = self.root.name
            payload = json.dumps(snap, ensure_ascii=False).replace("</", "<\\/")
            html = VIEWER.read_text(encoding="utf-8").replace("/*__FLOW_DATA__*/null", payload)
            out = out or self.html_path
            out.parent.mkdir(parents=True, exist_ok=True)
            tmp = out.with_name(out.name + ".tmp")
            tmp.write_text(html, encoding="utf-8")
            replace_file(tmp, out)
            if out == self.html_path:
                self.state["saved"] = {"at": snap["saved_at"], "sig": self.content_sig(snap)}
                self.save_state()
        return out


def profile_line(text: str) -> str:
    """머리말에 보여 줄 한 줄: 목표, 없으면 깊게 알고 싶은 것."""
    for head in ("목표", "깊게 알고 싶은 것"):
        m = re.search(rf"^##\s*{head}\s*\n+(.+?)\s*$", text, re.M)
        if m and not m.group(1).startswith("(예:"):
            return m.group(1).strip()[:80]
    return ""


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
    area = next((a.get("name") for a in flow.get("areas") or [] if a.get("id") == node.get("area")), None)
    # 이 노드가 맡거나 쓰는 표 (+ 그 표가 가리키는 표) 정의를 붙인다
    tables = {t["name"]: (n["id"], t) for n in flow.get("nodes", []) for t in n.get("tables") or []}
    want = [t["name"] for t in node.get("tables") or []] + [u["table"] for u in node.get("uses_tables") or []]
    for name in list(want):
        for c in (tables.get(name, (None, {}))[1].get("cols") or []):
            ref = (c.get("ref") or "").split(".")[0] if isinstance(c, dict) else ""   # 칸은 문자열일 수도 있다
            if ref and ref not in want:
                want.append(ref)
    table_txt = ""
    if want:
        mine = {t["name"] for t in node.get("tables") or []}
        how = {u["table"]: u.get("how") for u in node.get("uses_tables") or []}
        rows = []
        for name in want:
            owner, t = tables.get(name, (None, None))
            role = "이 노드가 맡음" if name in mine else (f"이 노드가 {'씀' if how.get(name) == 'write' else '읽음'}" if name in how else "가리키는 표")
            rows.append(f"- {name} ({role}, 맡은 노드: {labels.get(owner, owner) if owner else '없음'})"
                        + (f"\n  ```json\n  {json.dumps(t.get('cols'), ensure_ascii=False)}\n  ```" if t else ""))
        table_txt = "\n# 이 노드와 관련된 DB 표 (화면이 이것으로 ERD를 그린다)\n" + "\n".join(rows) + "\n"
    return f"""너는 flow-tutor의 **정리 세션**이다. 감시 프로그램이 자동으로 실행한 읽기 전용 작업이다.
다른 지침 노트나 문서를 찾지 말고, 아래 규칙과 자료만으로 일한다. 파일을 고치거나 만들지 않는다.
최종 출력은 정리 페이지 마크다운 **하나뿐**이어야 한다 (앞뒤 인사·설명 없이 `# `로 시작).

# 규칙
{rules}

# 흐름도 제목
{flow.get('title', '')}{f" (이 노드의 구역: {area})" if area else ""}

# 정리할 노드
```json
{json.dumps(node, ensure_ascii=False, indent=2)}
```

# 앞뒤 연결
{chr(10).join(ins + outs) or '(연결 없음)'}
{table_txt}
# 학습 프로필
{profile}
"""


def agent_command(args) -> list[str]:
    if args.agent_cmd:
        return split_cmd(args.agent_cmd)
    cmd = list(AGENT_CMDS[args.agent])
    model = args.model or DEFAULT_MODEL.get(args.agent)
    if model:
        # codex는 마지막 인자가 '-'(표준 입력)라서 그 앞에 넣는다
        pos = len(cmd) - 1 if args.agent == "codex" else len(cmd)
        cmd[pos:pos] = [MODEL_FLAG[args.agent], model]
    return cmd


def agy_settings(root: Path) -> str:
    """Antigravity 정리·분석 세션 권한: 프로젝트 읽기만, 쓰기 · 웹 · MCP 는 막는다 (Deny > Allow)."""
    return json.dumps({
        "enableTerminalSandbox": True,
        "toolPermission": "proceed-in-sandbox",
        "permissions": {
            "allow": [f"read_file({root})"],
            "deny": ["write_file(*)", "read_url(*)", "execute_url(*)", "download_url(*)", "mcp(*)"],
        },
    }, ensure_ascii=False)


class AgentRun:
    """정리 · 분석 세션 한 번의 결과. text 는 AI 가 낸 답(JSON 출력이면 그 안의 답만)."""
    def __init__(self, proc: subprocess.CompletedProcess, shown: str, agent: str | None, seconds: float):
        self.returncode, self.stdout, self.stderr, self.shown = proc.returncode, proc.stdout, proc.stderr, shown
        self.text, self.usage = parse_agent_output(agent, proc.stdout)
        if self.usage is not None:
            self.usage.setdefault("seconds", round(seconds, 1))
        if self.usage and self.usage.pop("is_error", False) and self.returncode == 0:
            self.returncode = 1
            self.stderr = (self.stderr + "\n" + (self.text or "")).strip()

    def log_text(self) -> str:
        u = f"[usage {json.dumps(self.usage, ensure_ascii=False)}]\n" if self.usage else ""
        return (f"$ {self.shown}\n[exit {self.returncode}]\n{u}--- 답 ---\n{self.text}\n"
                f"--- stdout ---\n{self.stdout}\n--- stderr ---\n{self.stderr}")


def parse_agent_output(agent: str | None, stdout: str) -> tuple[str, dict | None]:
    """claude · agy 의 --output-format json 출력에서 답과 사용량을 꺼낸다. 다른 출력은 그대로."""
    if agent not in ("claude", "antigravity"):
        return stdout, None
    try:
        d = json.loads(stdout)
    except json.JSONDecodeError:
        return stdout, None
    if not isinstance(d, dict):
        return stdout, None
    u = d.get("usage") or {}
    if agent == "claude":
        cache_w, cache_r = u.get("cache_creation_input_tokens") or 0, u.get("cache_read_input_tokens") or 0
        usage = {"input": (u.get("input_tokens") or 0) + cache_w + cache_r, "cache_read": cache_r,
                 "output": u.get("output_tokens") or 0, "cost_usd": d.get("total_cost_usd"),
                 "turns": d.get("num_turns"), "models": sorted(d.get("modelUsage") or {}),
                 "is_error": bool(d.get("is_error"))}
        if d.get("duration_ms"):
            usage["seconds"] = round(d["duration_ms"] / 1000, 1)
        return str(d.get("result") or ""), usage
    usage = {"input": u.get("input_tokens") or 0, "cache_read": u.get("cache_read_tokens") or 0,
             "output": (u.get("output_tokens") or 0) + (u.get("thinking_tokens") or 0),
             "turns": d.get("num_turns"), "is_error": d.get("status") not in (None, "SUCCESS")}
    if d.get("duration_seconds"):
        usage["seconds"] = round(d["duration_seconds"], 1)
    return str(d.get("response") or ""), usage


def record_usage(store: "Store", kind: str, node: str | None, args, run: AgentRun) -> None:
    """logs/usage.jsonl 에 한 줄 덧붙인다. `flow-tutor usage` 가 모아서 보여 준다."""
    if not run.usage:
        return
    row = {"at": now(), "kind": kind, "node": node, "agent": args.agent if not args.agent_cmd else "custom",
           "model": args.model or DEFAULT_MODEL.get(args.agent, ""), **run.usage}
    store.logs_dir.mkdir(parents=True, exist_ok=True)
    with (store.logs_dir / "usage.jsonl").open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(row, ensure_ascii=False) + "\n")


def usage_note(run: AgentRun) -> str:
    if not run.usage:
        return ""
    u = run.usage
    cost = f" · ${u['cost_usd']:.2f}" if u.get("cost_usd") is not None else ""
    return f" · 토큰 입력 {u['input']:,} / 출력 {u['output']:,}{cost}"


def run_agent(args, prompt: str, root: Path, timeout: int) -> AgentRun:
    """정리 · 분석 세션을 한 번 실행한다.
    FileNotFoundError · TimeoutExpired 는 부른 쪽이 처리한다."""
    cmd = agent_command(args)
    agent = None if args.agent_cmd else args.agent
    t0 = time.time()
    if args.agent_cmd or args.agent != "antigravity":
        proc = subprocess.run(resolve_cmd(cmd), input=prompt, capture_output=True, cwd=root, timeout=timeout,
                              **AGENT_IO)
        return AgentRun(proc, shlex.join(cmd), agent, time.time() - t0)
    tmp = Path(tempfile.mkdtemp(prefix="flow-tutor-agy-"))
    try:
        head = (f"# 프로젝트 폴더 (읽기 전용)\n{root}\n"
                "지금 실행 폴더는 빈 임시 폴더다. 코드는 위 프로젝트 폴더에서 읽는다. "
                "출력에 적는 파일 경로는 모두 프로젝트 폴더 기준 상대 경로로 적는다.\n\n")
        text = head + prompt
        # 윈도우는 명령줄 길이 제한(약 3만 2천 자)과 줄바꿈 문제가 있어 늘 파일로 넘긴다
        if IS_WINDOWS or len(text.encode("utf-8")) > AGY_PROMPT_ARG_MAX:
            (tmp / "prompt.md").write_text(text, encoding="utf-8")
            text = (f"{tmp / 'prompt.md'} 파일을 끝까지 읽고 그 안의 지시를 그대로 따른다. "
                    "최종 출력 형식도 그 파일에 적힌 대로 한다.")
        full = cmd + ["--settings", agy_settings(root), "--print", text]
        shown = shlex.join(cmd + ["--settings", "<읽기 전용 설정>", "--print", f"<프롬프트 {len(text)}자>"])
        proc = subprocess.run(resolve_cmd(full), capture_output=True, cwd=tmp, timeout=timeout,
                              stdin=subprocess.DEVNULL, **AGENT_IO)
        return AgentRun(proc, shown, agent, time.time() - t0)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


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
        if not node or node.get("status") != "done" or store.is_draft:
            store.state["jobs"].pop(nid, None)
            store.save_state()
            return
        fp = fingerprint(node)
        prompt = build_prompt(store, node)
        store.state["jobs"][nid] = {"status": "running", "fingerprint": fp, "started": now()}
        store.save_state()
    cmd = agent_command(args)
    t0 = time.time()
    log(f"정리 시작: {nid} ({AGENT_LABEL.get(args.agent, cmd[0]) if not args.agent_cmd else cmd[0]}) · {progress_line(store)}")
    store.logs_dir.mkdir(parents=True, exist_ok=True)
    error = None
    page = None
    run = None
    try:
        run = run_agent(args, prompt, store.root, args.timeout)
        (store.logs_dir / f"{nid}.log").write_text(run.log_text(), encoding="utf-8")
        record_usage(store, "page", nid, args, run)
        if run.returncode != 0:
            last = (run.stderr.strip().splitlines() or [""])[-1][:200]
            error = f"정리 세션 종료 코드 {run.returncode}: {last} (logs/{nid}.log)"
        else:
            page = extract_page(run.text)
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
        else:
            store.pages_dir.mkdir(parents=True, exist_ok=True)
            pid = profile_id(store.profile_text())
            front = (f"---\nnode: {nid}\nprofile: {pid}\nfingerprint: {fp}\n"
                     f"generated: {now()}\nagent: {cmd[0]}\n---\n\n")
            store.page_path(nid).write_text(front + page, encoding="utf-8")
            checks = check_evidence(store.root, page)
            store.state["pages"][nid] = {"fingerprint": fp, "updated": now(), "checks": checks}
            store.state["jobs"].pop(nid, None)
            store.save_state()
    if not error:
        bad = [c for c in checks if not c["ok"]]
        log(f"정리 완료: {nid} → pages/{nid}.md ({elapsed(t0)}, 근거 {len(checks) - len(bad)}/{len(checks)} 확인{usage_note(run)})")
    log(progress_line(store))
    out = autosave(store)
    if all_pages_done(store):
        with store.lock:
            p = page_progress(store)
        fail = f" · 실패 {p['failed']}개 (화면에서 다시 시도)" if p["failed"] else ""
        log(f"━━ 정리 모두 끝 {p['ready']}/{p['total']}{fail} · 자동 저장: {out or store.html_path} ━━")


def pending_nodes(store: Store) -> list[str]:
    """정리 페이지를 (다시) 만들어야 하는 done 노드."""
    out = []
    with store.lock:
        if not store.flow or store.is_draft:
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


def page_progress(store: Store) -> dict:
    """정리 진행률: 완료 노드 중 최신 정리 페이지가 있는 것 / 정리 중 / 대기 / 실패. (store.lock 안에서 불러도 됨)"""
    out = {"total": 0, "ready": 0, "running": 0, "queued": 0, "failed": 0}
    flow = store.flow
    if not flow or store.is_draft:
        return out
    for n in flow["nodes"]:
        if n.get("status") != "done":
            continue
        out["total"] += 1
        nid = n["id"]
        job = store.state["jobs"].get(nid) or {}
        page = store.state["pages"].get(nid)
        if job.get("status") in ("running", "queued"):
            out[job["status"]] += 1
        elif page and page.get("fingerprint") == fingerprint(n) and store.page_path(nid).is_file():
            out["ready"] += 1
        elif job.get("status") == "failed":
            out["failed"] += 1
        else:
            out["queued"] += 1   # 아직 대기열에 안 들어갔지만 곧 들어갈 것
    return out


def progress_line(store: Store) -> str:
    with store.lock:
        p = page_progress(store)
    left = p["running"] + p["queued"]
    tail = f" · 남은 {left}개" if left else (" · 남은 0개" if p["failed"] else " · 모두 끝")
    return f"정리 {p['ready']}/{p['total']}{tail}" + (f" · 실패 {p['failed']}개" if p["failed"] else "")


def autosave(store: Store, why: str = "") -> Path | None:
    """흐름도를 확정한 뒤로는 바뀐 내용이 있을 때 <위치>/<프로젝트 이름>.html 을 자동으로 덮어쓴다."""
    with store.lock:
        if not store.flow or store.is_draft:
            return None
        saved = store.state.get("saved") or {}
        extra, store.extra = store.extra, None
        try:
            sig = store.content_sig(store.snapshot())
        finally:
            store.extra = extra
        if saved.get("sig") == sig:
            return None
    try:
        out = store.save_html()
    except OSError as exc:
        log(f"자동 저장 실패: {exc}")
        return None
    if why:
        log(f"자동 저장{why}: {out}")
    return out


def all_pages_done(store: Store) -> bool:
    with store.lock:
        p = page_progress(store)
    return p["total"] > 0 and p["running"] + p["queued"] == 0


# ---------------------------------------------------------------- 프로젝트 살펴보기 (AI 아님)

def scan_project(root: Path, limit: int = 20000) -> dict:
    """기획 문서와 코드가 있는지 본다. 흐름도 만드는 방법(A·B·C)과 걸릴 시간을 짐작하는 데만 쓴다."""
    docs, code_files, seen = [], [], 0
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS and not d.startswith(".") and not d.startswith("Build")]
        rel_dir = Path(dirpath).relative_to(root)
        if not rel_dir.parts and IN_PROJECT in dirnames and is_state_place(root, root / IN_PROJECT):
            dirnames.remove(IN_PROJECT)
        depth = len(rel_dir.parts)
        in_doc_dir = any(p.lower() in DOC_DIRS for p in rel_dir.parts)
        for f in filenames:
            seen += 1
            if seen > limit:
                break
            rel = (rel_dir / f).as_posix()
            low = f.lower()
            ext = os.path.splitext(low)[1]
            if ext in (".md", ".txt", ".pdf") and (in_doc_dir or (low.startswith("readme") and depth <= 2)
                                                    or any(w in low for w in DOC_WORDS)):
                if not any(w in low for w in ("changelog", "license", "회의")):
                    docs.append(rel)
            elif ext in CODE_EXT:
                code_files.append(rel_dir / f)
        if seen > limit:
            break
    lines = 0
    for f in code_files[:4000]:
        try:
            fp = root / f
            if fp.stat().st_size < 1_000_000:
                with fp.open("rb") as fh:
                    lines += sum(1 for _ in fh)
        except OSError:
            pass
    if len(code_files) > 4000:
        lines = int(lines * len(code_files) / 4000)
    plan_docs = [d for d in docs if not d.lower().split("/")[-1].startswith("readme")]
    has_code = len(code_files) > 0
    mode = ("B" if has_code else "A") if (plan_docs or (docs and has_code)) else ("C" if has_code else "A")
    return {"docs": docs[:30], "doc_count": len(docs), "code_files": len(code_files), "code_lines": lines,
            "mode": mode, "minutes": max(2, round(lines / 1800)) if has_code else 2}


# ---------------------------------------------------------------- 학습 프로필 (시작 화면 값 → profile.md)

PROFILE_KEYS = {"goal": str, "deep": list, "light": list, "known": str, "length": str, "analogy": str, "code": str}


def clean_profile(data: dict) -> dict:
    out = {}
    for k, typ in PROFILE_KEYS.items():
        v = data.get(k)
        if typ is list:
            out[k] = [str(x).strip()[:40] for x in (v or []) if str(x).strip()][:12]
        else:
            out[k] = str(v or "").strip()[:400]
    out["length"] = out["length"] if out["length"] in ("짧게", "보통", "길게") else "보통"
    out["analogy"] = out["analogy"] if out["analogy"] in ("쓴다", "안 쓴다") else "쓴다"
    out["code"] = out["code"] if out["code"] in ("꼭 필요한 줄만", "자세히") else "꼭 필요한 줄만"
    return out


def render_profile(p: dict) -> str:
    body = (f"## 목표\n{p['goal'] or '(비어 있음)'}\n\n"
            f"## 깊게 알고 싶은 것\n{', '.join(p['deep']) or '(비어 있음)'}\n\n"
            f"## 간단히만 알면 되는 것\n{', '.join(p['light']) or '(비어 있음)'}\n\n"
            f"## 이미 아는 것\n{p['known'] or '(비어 있음)'}\n\n"
            f"## 설명 방식\n- 길이: {p['length']}\n- 비유: {p['analogy']}\n- 코드 인용: {p['code']}\n"
            f"- DB를 다루는 노드는 표 구조(ERD)를 함께 설명\n")
    pid = "p-" + hashlib.sha1(body.encode()).hexdigest()[:6]
    return f"---\nid: {pid}\n---\n\n{body}"


# ---------------------------------------------------------------- 분석 세션 (흐름도 초안 만들기)

def build_analyze_prompt(root: Path, scan: dict, note: str = "", previous: dict | None = None, errors: list | None = None) -> str:
    rules = ANALYZE_RULES.read_text(encoding="utf-8")
    schema = FLOW_SCHEMA.read_text(encoding="utf-8")
    docs = "\n".join(f"- {d}" for d in scan["docs"]) or "(찾지 못함)"
    extra = ""
    if previous:
        extra += f"\n# 지난 초안\n```json\n{json.dumps(previous, ensure_ascii=False)}\n```\n"
    if note:
        extra += f"\n# 사용자가 고쳐 달라고 한 것 (지난 초안 기준)\n{note}\n"
    if errors:
        extra += "\n# 지난 출력의 형식 오류 (고쳐서 다시 출력)\n" + "\n".join(f"- {e}" for e in errors) + "\n"
    return f"""너는 flow-tutor의 **분석 세션**이다. 감시 프로그램이 자동으로 실행한 읽기 전용 작업이다.
사용자에게 묻지 않는다 (대화 상대가 없다). 아래 「흐름도 만들기 규칙」의 「자동 분석 세션일 때」를 따른다.
파일을 고치거나 만들지 않는다. 다른 지침 노트나 문서를 찾지 않는다.
최종 출력은 flow.json 내용 **JSON 하나뿐**이어야 한다 (```json 코드 블록 하나, 앞뒤 설명 없이).

# 프로젝트
- 루트: {root} (모든 경로는 이 루트 기준 상대경로)
- 감시 프로그램이 찾은 문서 {scan['doc_count']}개:
{docs}
- 코드 파일 {scan['code_files']}개 · 약 {scan['code_lines']}줄
- 짐작한 방법: {scan['mode']} (규칙의 표를 보고 직접 판단해도 된다)

# 흐름도 만들기 규칙
{rules}

# flow.json 형식
{schema}
{extra}"""


def extract_json(stdout: str) -> dict | None:
    text = stdout.strip()
    m = re.search(r"```(?:json)?\s*\n(\{.*\})\s*\n```", text, re.S)
    cand = m.group(1) if m else text[text.find("{"): text.rfind("}") + 1] if "{" in text else ""
    try:
        data = json.loads(cand)
    except json.JSONDecodeError:
        return None
    return data if isinstance(data, dict) else None


def check_flow_evidence(root: Path, flow: dict) -> tuple[int, int]:
    """초안 done 노드의 근거 줄이 실제로 있는지 센다 (확인, 전체)."""
    ok = total = 0
    for n in flow.get("nodes", []):
        for ev in n.get("evidence") or []:
            total += 1
            ref = f"`{ev.get('file')}:{ev.get('lines') or 1}`"
            res = check_evidence(root, f"## 근거\n- {ref}\n")
            ok += all(r["ok"] for r in res)
    return ok, total


PICK_LOCK = threading.Lock()   # 폴더 선택 창은 한 번에 하나만
PICK_TIMEOUT = 600

_TK_PICK = r"""
import sys, tkinter as tk
from tkinter import filedialog
r = tk.Tk(); r.withdraw(); r.attributes("-topmost", True)
p = filedialog.askdirectory(initialdir=sys.argv[1] or None, title="정리 페이지를 둘 폴더 고르기", mustexist=True)
sys.stdout.write(p or "")
"""


def _pick_start(start: str) -> str:
    """선택 창이 처음 보여 줄 폴더: 입력 칸 경로에서 실제로 있는 가장 가까운 상위 폴더."""
    p = Path(start).expanduser() if start.strip() else Path.home()
    while not p.is_dir() and p != p.parent:
        p = p.parent
    return str(p if p.is_dir() else Path.home())


def pick_folder_dialog(start: str) -> tuple[str | None, str | None]:
    """(고른 경로 또는 취소면 None, 오류 문구 또는 None)"""
    first = _pick_start(start)
    try:
        if sys.platform == "darwin":
            script = ['activate',
                      'set p to POSIX path of (choose folder with prompt "정리 페이지를 둘 폴더 고르기" '
                      'default location (POSIX file (item 1 of argv)))',
                      'return p']
            # 경로는 스크립트에 끼워 넣지 않고 argv 로 넘긴다 (따옴표가 든 경로도 안전)
            cmd =["osascript", "-e", "on run argv", *sum((["-e", l] for l in script), []), "-e", "end run", first]
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=PICK_TIMEOUT)
            if r.returncode != 0:
                if "-128" in r.stderr:          # 사용자가 취소
                    return None, None
                return None, f"폴더 선택 창을 열지 못했어요 ({r.stderr.strip()[:200]}). 경로를 직접 입력해 주세요."
        else:
            r = subprocess.run([sys.executable, "-c", _TK_PICK, first], capture_output=True, timeout=PICK_TIMEOUT,
                               env={**os.environ, "PYTHONIOENCODING": "utf-8"}, **AGENT_IO)
            if r.returncode != 0:
                return None, "폴더 선택 창을 열지 못했어요 (tkinter를 쓸 수 없는 환경). 경로를 직접 입력해 주세요."
    except FileNotFoundError:
        return None, "폴더 선택 창을 열지 못했어요. 경로를 직접 입력해 주세요."
    except subprocess.TimeoutExpired:
        return None, "폴더 선택이 너무 오래 걸려 닫았어요. 다시 눌러 주세요."
    path = r.stdout.strip()
    if not path:
        return None, None
    return str(Path(path).expanduser().resolve()), None


class Controller:
    """시작 화면 · 분석 세션 · 초안 확인을 맡는다 (watch 안에서만)."""

    def __init__(self, store: "Store", args, decided: bool):
        self.store, self.args, self.decided = store, args, decided
        self.scan = scan_project(store.root)
        self.analysis: dict = {"status": "idle"}
        self.lock = threading.Lock()

    # 화면에 보낼 것
    def view(self) -> dict:
        st = self.store
        cfg = st.load_config() if self.decided else {}
        if st.flow and not st.is_draft:
            stage = "ready"
        elif self.analysis["status"] == "running":
            stage = "analyzing"
        elif self.analysis["status"] == "failed":
            stage = "failed"
        elif st.flow and st.is_draft:
            stage = "draft"
        else:
            stage = "setup"
        a = dict(self.analysis)
        if a.get("started_ts"):
            a["elapsed"] = int(time.time() - a.pop("started_ts"))
        info = {
            "stage": stage, "decided": self.decided, "root": str(st.root), "name": st.root.name,
            "state_dir": str(st.place), "state_in_project": st.place == st.root / IN_PROJECT,
            "default_out": str(Path.home() / "flow-tutor-state" / st.root.name),
            "scan": self.scan, "agents": {k: bool(shutil.which(v[0])) for k, v in AGENT_CMDS.items()},
            "agent": self.args.agent, "model": self.args.model or "", "custom_cmd": bool(self.args.agent_cmd),
            "profile": cfg.get("profile"), "analysis": a,
        }
        if stage == "draft":
            ok, total = check_flow_evidence(st.root, st.flow)
            info["draft_evidence"] = {"ok": ok, "total": total}
        return info

    def _apply_choice(self, data: dict) -> str | None:
        agent = data.get("agent")
        if agent not in AGENT_CMDS:
            return "정리 세션은 claude · codex · antigravity 중 하나"
        model = str(data.get("model") or "").strip()
        if model and not re.match(r"^[A-Za-z0-9._:\-\[\]]{1,60}$", model):
            return "모델 이름에 쓸 수 없는 글자가 있음"
        if not self.args.agent_cmd and not shutil.which(AGENT_CMDS[agent][0]):
            return f"'{AGENT_CMDS[agent][0]}' 명령을 찾지 못했어요. 설치했는지 확인하거나 다른 쪽을 골라 주세요."
        self.args.agent, self.args.model = agent, (model or None)
        return None

    def _save_profile_and_choice(self, data: dict) -> None:
        prof = clean_profile(data.get("profile") or {})
        st = self.store
        st.dir.mkdir(parents=True, exist_ok=True)
        st.profile_path.write_text(render_profile(prof), encoding="utf-8")
        cfg = st.load_config()
        cfg.update({"agent": self.args.agent, "model": self.args.model, "profile": prof})
        st.save_config(cfg)
        with st.lock:
            st.version += 1

    def setup(self, data: dict) -> tuple[int, dict]:
        """시작 화면 「흐름도 만들기」."""
        with self.lock:
            if self.analysis["status"] == "running":
                return 409, {"error": "이미 흐름도를 만드는 중이에요"}
            if self.store.flow and not self.store.is_draft:
                return 409, {"error": "흐름도가 이미 있어요"}
            err = self._apply_choice(data)
            if err:
                return 400, {"error": err}
            st = self.store
            if not self.decided:
                if data.get("where") == "out":
                    raw = str(data.get("state_dir") or "").strip()
                    target = Path(raw).expanduser()
                    if not raw or not target.is_absolute():
                        return 400, {"error": "프로젝트 밖 폴더는 절대 경로(/ 또는 ~ 로 시작)로 적어 주세요"}
                    target = target.resolve()
                    if target == st.root or st.root in target.parents and target.name != IN_PROJECT:
                        return 400, {"error": "「프로젝트 밖」인데 프로젝트 안 폴더예요"}
                else:
                    target = st.root / IN_PROJECT
                    if target.exists() and any(target.iterdir()) and not is_state_place(st.root, target):
                        return 400, {"error": f"프로젝트에 다른 용도의 {IN_PROJECT} 폴더가 이미 있어요. 「프로젝트 밖」을 골라 주세요"}
                target.mkdir(parents=True, exist_ok=True)
                if target == st.root / IN_PROJECT and data.get("gitignore", True):
                    try:   # 프로젝트 .gitignore 에 /flow-tutor/ 한 줄 (이미 있으면 그대로)
                        if ensure_gitignore(st.root):
                            log(f"프로젝트 .gitignore 에 {GITIGNORE_LINE} 를 넣었어요")
                    except OSError as exc:
                        log(f".gitignore 를 고치지 못함: {exc}")
                st.set_dir(str(target))
                remember_state_dir(st.root, target)
                self.decided = True
                log(f"상태 폴더: {target}")
            self._save_profile_and_choice(data)
            if not data.get("build", True):
                return 200, {"ok": True}
            self._start_analysis(note="")
            return 200, {"ok": True}

    def pick_folder(self, data: dict) -> tuple[int, dict]:
        """시작 화면 위치 칸 옆 「…」: 이 컴퓨터의 폴더 선택 창을 띄워 고른 경로를 돌려준다."""
        if not PICK_LOCK.acquire(blocking=False):
            return 409, {"error": "폴더 선택 창이 이미 열려 있어요"}
        try:
            path, err = pick_folder_dialog(str(data.get("start") or ""))
        finally:
            PICK_LOCK.release()
        if err:
            return 501, {"error": err}
        return 200, {"path": path}   # 취소하면 path 는 None

    def save_html(self, data: dict) -> tuple[int, dict]:
        """화면의 「HTML로 저장」: 지금 상태로 <위치>/<프로젝트 이름>.html 을 덮어쓴다."""
        st = self.store
        if not st.flow or st.is_draft:
            return 409, {"error": "흐름도를 확정한 뒤에 저장할 수 있어요"}
        out = st.save_html()
        log(f"HTML 저장: {out}")
        return 200, {"ok": True, "path": str(out)}

    def save_profile(self, data: dict) -> tuple[int, dict]:
        """흐름도 화면의 「학습 프로필 · 설정」 저장 (다음 정리부터 반영)."""
        if not self.decided:
            return 409, {"error": "상태 폴더를 먼저 정해 주세요"}
        err = self._apply_choice(data)
        if err:
            return 400, {"error": err}
        self._save_profile_and_choice(data)
        log(f"학습 프로필 저장 (정리 세션 {self.args.agent}{' · ' + self.args.model if self.args.model else ''})")
        return 200, {"ok": True}

    def draft_action(self, data: dict) -> tuple[int, dict]:
        st = self.store
        action = data.get("action")
        with self.lock:
            if action == "retry" and self.analysis["status"] == "failed":
                self._start_analysis(note=self.analysis.get("note", ""))
                return 200, {"ok": True}
            if action == "back" and self.analysis["status"] == "failed":
                self.analysis = {"status": "idle"}
                with st.lock:
                    st.version += 1
                return 200, {"ok": True}
            if not (st.flow and st.is_draft):
                return 409, {"error": "확인할 초안이 없어요"}
            if action == "accept":
                if st.flow_path.exists():
                    return 409, {"error": "flow.json이 이미 있어요"}
                flow = dict(st.flow)
                flow["updated"] = now()
                tmp = st.flow_path.with_suffix(".json.tmp")
                tmp.write_text(json.dumps(flow, ensure_ascii=False, indent=2), encoding="utf-8")
                replace_file(tmp, st.flow_path)
                st.draft_path.unlink(missing_ok=True)
                log("초안을 확인받아 flow.json으로 저장 → 끝난 노드 정리 시작")
                return 200, {"ok": True}
            if action == "redo":
                self._start_analysis(note=str(data.get("note") or "").strip()[:2000], previous=st.flow)
                return 200, {"ok": True}
        return 400, {"error": "알 수 없는 요청"}

    def _start_analysis(self, note: str, previous: dict | None = None) -> None:
        self.analysis = {"status": "running", "started": now(), "started_ts": time.time(), "note": note,
                         "agent": self.args.agent, "model": self.args.model or ""}
        with self.store.lock:
            self.store.version += 1
        threading.Thread(target=self._run_analysis, args=(note, previous), daemon=True).start()

    def _run_analysis(self, note: str, previous: dict | None) -> None:
        st, args = self.store, self.args
        cmd = agent_command(args)
        st.logs_dir.mkdir(parents=True, exist_ok=True)
        log(f"흐름도 만들기 시작 ({AGENT_LABEL.get(args.agent, cmd[0]) if not args.agent_cmd else cmd[0]}) — 코드 약 {self.scan['code_lines']}줄, {self.scan['minutes']}분쯤 걸릴 수 있음")
        stop = threading.Event()
        t0 = time.time()

        def ticker() -> None:   # 터미널에서도 아직 도는 중인지 알 수 있게 30초마다
            while not stop.wait(30):
                log(f"흐름도 만드는 중 · {elapsed(t0)} 지남 (예상 약 {self.scan['minutes']}분)")
        threading.Thread(target=ticker, daemon=True).start()
        try:
            flow, error = self._analysis_attempts(st, args, cmd, note, previous)
        finally:
            stop.set()
        self._finish_analysis(st, flow, error, note, t0)

    def _analysis_attempts(self, st, args, cmd, note, previous):
        errors: list[str] | None = None
        flow = None
        error = None
        for attempt in (1, 2):   # 형식 오류면 오류를 알려 주고 한 번 더
            prompt = build_analyze_prompt(st.root, self.scan, note, previous, errors)
            try:
                run = run_agent(args, prompt, st.root, args.analyze_timeout)
            except FileNotFoundError:
                error = f"명령을 찾지 못함: {cmd[0]}"
                break
            except subprocess.TimeoutExpired:
                error = f"{args.analyze_timeout}초 안에 끝나지 않음 (--analyze-timeout으로 늘릴 수 있음)"
                break
            (st.logs_dir / f"analyze-{attempt}.log").write_text(run.log_text(), encoding="utf-8")
            record_usage(st, "analyze", None, args, run)
            if run.usage:
                log(f"분석 세션 {attempt}회차 끝{usage_note(run)}")
            if run.returncode != 0:
                last = (run.stderr.strip().splitlines() or [""])[-1][:200]
                error = f"분석 세션 종료 코드 {run.returncode}: {last} (logs/analyze-{attempt}.log)"
                break
            flow = extract_json(run.text)
            errors = validate(flow) if flow else ["출력에서 JSON을 찾지 못함"]
            if not errors:
                break
            log(f"초안 형식 오류 {len(errors)}개 — {'한 번 더 시도' if attempt == 1 else '포기'}")
        else:
            error = "초안 형식 오류: " + "; ".join(errors[:5]) + " (logs/analyze-2.log)"
        if not error and errors:
            error = "초안 형식 오류: " + "; ".join(errors[:5])
        return flow, error

    def _finish_analysis(self, st, flow, error, note, t0) -> None:
        with self.lock:
            if error:
                self.analysis = {"status": "failed", "error": error, "note": note, "finished": now()}
                log(f"흐름도 만들기 실패: {error}")
            else:
                flow.setdefault("version", 1)
                flow["updated"] = now()
                tmp = st.draft_path.with_suffix(".json.tmp")
                tmp.write_text(json.dumps(flow, ensure_ascii=False, indent=2), encoding="utf-8")
                replace_file(tmp, st.draft_path)
                self.analysis = {"status": "idle"}
                done = sum(1 for n in flow["nodes"] if n.get("status") == "done")
                log(f"흐름도 초안 완성 ({elapsed(t0)}): 노드 {len(flow['nodes'])}개 (완료 {done}개) — 화면에서 확인하고 「이대로 시작」을 눌러 주세요")
        with st.lock:
            st.version += 1


# ---------------------------------------------------------------- 화면 서버

def make_handler(store: Store, ctl: "Controller | None" = None, port: int = 8765):
    viewer_html = VIEWER.read_text(encoding="utf-8")
    hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):  # 접속 로그는 찍지 않는다
            pass

        def _host_ok(self) -> bool:
            # 다른 사이트가 DNS 이름을 127.0.0.1로 돌려 이 서버에 붙는 것(DNS rebinding)을 막는다
            if self.headers.get("Host") in hosts:
                return True
            self._send(403, b"forbidden host", "text/plain")
            return False

        def _send(self, code: int, body: bytes, ctype: str) -> None:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if not self._host_ok():
                return
            if self.path in ("/", "/index.html"):
                self._send(200, viewer_html.encode(), "text/html; charset=utf-8")
            elif self.path == "/api/state":
                body = json.dumps(store.snapshot(), ensure_ascii=False).encode()
                self._send(200, body, "application/json; charset=utf-8")
            else:
                self._send(404, b"not found", "text/plain")

        def do_POST(self):
            # 다른 사이트에서 보내는 요청을 막기 위해 JSON 요청만 받는다 (교차 출처면 사전 요청에서 막힘)
            if not self._host_ok():
                return
            routes = {"/api/understood", "/api/setup", "/api/profile", "/api/draft", "/api/save", "/api/pick-folder"}
            if self.path not in routes or not self.headers.get("Content-Type", "").startswith("application/json"):
                self._send(400, b"bad request", "text/plain")
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
                data = json.loads(self.rfile.read(min(length, 50_000)))
                if not isinstance(data, dict):
                    raise TypeError
            except (ValueError, TypeError):
                self._send(400, b"bad json", "text/plain")
                return
            if self.path != "/api/understood":
                if not ctl:
                    self._send(404, b"no controller", "text/plain")
                    return
                fn = {"/api/setup": ctl.setup, "/api/profile": ctl.save_profile, "/api/draft": ctl.draft_action,
                      "/api/save": ctl.save_html, "/api/pick-folder": ctl.pick_folder}[self.path]
                try:
                    code, body = fn(data)
                except OSError as exc:
                    code, body = 500, {"error": f"파일을 쓰지 못함: {exc}"}
                self._send(code, json.dumps(body, ensure_ascii=False).encode(), "application/json; charset=utf-8")
                return
            try:
                nid, value = data["id"], bool(data["value"])
            except (KeyError, TypeError):
                self._send(400, b"bad json", "text/plain")
                return
            with store.lock:
                ids = {n["id"] for n in (store.flow or {}).get("nodes", [])}
                if nid not in ids or store.is_draft:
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
    store = Store(Path(args.root), resolve_state_dir(Path(args.root), args.state_dir)[0])
    store.pages_dir.mkdir(parents=True, exist_ok=True)
    made = []
    if not store.profile_path.exists():
        tpl = PROFILE_TEMPLATE.read_text(encoding="utf-8")
        m = re.search(r"```markdown\n(.*?)\n```", tpl, re.S)
        store.profile_path.write_text((m.group(1) if m else tpl) + "\n", encoding="utf-8")
        made.append("profile.md")
    print(f"{store.dir} 준비됨" + (f" (새로 만듦: {', '.join(made)})" if made else ""))
    return 0


# ---------------------------------------------------------------- 개발 세션용 짧은 명령
# 개발 세션이 flow.json 전체를 읽고 고치지 않아도 되게 한다 (노드 하나 기록에 수만 토큰 → 수백 토큰).

EV_ARG_RE = re.compile(r"^(?P<file>[^:]+):(?P<lines>\d+(?:-\d+)?)(?::(?P<note>.*))?$")


def _open_flow(args) -> tuple["Store", dict] | None:
    store = Store(Path(args.root), resolve_state_dir(Path(args.root), args.state_dir)[0])
    if not store.flow_path.is_file():
        print(f"flow.json이 아직 없어요 (상태 폴더: {store.dir}). `flow-tutor watch`로 먼저 만들어 주세요.", file=sys.stderr)
        return None
    try:
        flow = json.loads(store.flow_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        print(f"flow.json을 읽지 못함: {exc}", file=sys.stderr)
        return None
    return store, flow


def _node(flow: dict, nid: str) -> dict | None:
    node = next((n for n in flow.get("nodes", []) if n.get("id") == nid), None)
    if node is None:
        print(f"노드 '{nid}'가 없어요. `flow-tutor list`로 id를 확인해 주세요.", file=sys.stderr)
    return node


def _save_flow(store: "Store", flow: dict) -> bool:
    flow["updated"] = now()
    errors = validate(flow)
    if errors:
        print("저장하지 않았어요 — 형식 오류:", file=sys.stderr)
        for e in errors:
            print(f"  - {e}", file=sys.stderr)
        return False
    tmp = store.flow_path.with_suffix(".json.tmp")   # 감시 프로그램이 쓰는 도중의 파일을 읽지 않게 바꿔치기
    tmp.write_text(json.dumps(flow, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    replace_file(tmp, store.flow_path)
    return True


def _set_current(flow: dict, nid: str | None) -> str | None:
    """current 를 nid 로 바꾼다. 끝나지 않은 채 밀려난 노드는 todo 로 돌리고 그 id 를 돌려준다."""
    bumped = None
    for n in flow.get("nodes", []):
        if n.get("status") == "current" and n.get("id") != nid:
            n["status"] = "todo"
            bumped = n["id"]
    if nid:
        node = next(n for n in flow["nodes"] if n["id"] == nid)
        node["status"] = "current"
    flow["current"] = nid
    return bumped


def cmd_list(args) -> int:
    got = _open_flow(args)
    if not got:
        return 1
    store, flow = got
    nodes = flow.get("nodes", [])
    mark = {"done": "✓", "current": "▶", "todo": "·"}
    areas = {a.get("id"): a.get("name") for a in flow.get("areas") or []}
    print(f"{flow.get('title') or store.root.name} — 노드 {len(nodes)}개, current: {flow.get('current') or '없음'}")
    order = list(areas) + [None] if areas else [None]
    for aid in order:
        group = [n for n in nodes if (n.get("area") if areas else None) == aid]
        if not group:
            continue
        if areas:
            print(f"[{areas.get(aid) or '구역 없음'}]")
        for n in group:
            print(f"  {mark.get(n.get('status'), '?')} {n['id']}  {n.get('label', '')}")
    if args.edges:
        for e in flow.get("edges") or []:
            print(f"  {e.get('from')} → {e.get('to')}" + (f"  ({e['label']})" if e.get("label") else ""))
    return 0


def cmd_show(args) -> int:
    got = _open_flow(args)
    if not got:
        return 1
    node = _node(got[1], args.id)
    if node is None:
        return 1
    print(json.dumps(node, ensure_ascii=False, indent=2))
    return 0


def cmd_start(args) -> int:
    got = _open_flow(args)
    if not got:
        return 1
    store, flow = got
    node = _node(flow, args.id)
    if node is None:
        return 1
    reopened = node.get("status") == "done"
    bumped = _set_current(flow, args.id)
    if not _save_flow(store, flow):
        return 1
    msg = f"current: {args.id} ({node.get('label', '')})"
    if reopened:
        msg += " — 끝난 노드를 다시 열었어요. 끝나면 done으로 다시 기록하세요"
    if bumped:
        msg += f" · {bumped}는 끝나지 않아 todo로 돌렸어요"
    print(msg)
    return 0


def cmd_done(args) -> int:
    got = _open_flow(args)
    if not got:
        return 1
    store, flow = got
    node = _node(flow, args.id)
    if node is None:
        return 1
    if args.evidence:
        evidence = []
        for raw in args.evidence:
            m = EV_ARG_RE.match(raw.strip())
            if not m:
                print(f"근거 형식이 달라요: {raw!r} — `파일:줄` 또는 `파일:시작-끝:설명`", file=sys.stderr)
                return 1
            evidence.append({"file": m["file"], "lines": m["lines"], "note": (m["note"] or "").strip()})
    else:
        evidence = node.get("evidence") or []
    bad = []
    for ev in evidence:
        res = check_evidence(store.root, f"## 근거\n- `{ev['file']}:{ev.get('lines') or 1}`\n")
        bad += [f"{r['ref']}: {r['reason']}" for r in res if not r["ok"]]
    if bad:
        print("저장하지 않았어요 — 근거 줄을 확인하지 못함:", file=sys.stderr)
        for b in bad:
            print(f"  - {b}", file=sys.stderr)
        return 1
    if args.next and args.next != args.id and _node(flow, args.next) is None:
        return 1
    if args.what is not None:
        node["what"] = args.what.strip()
    if args.why is not None:
        node["why"] = args.why.strip()
    node["evidence"] = evidence
    node["status"] = "done"
    if args.next and args.next != args.id:
        _set_current(flow, args.next)
    elif flow.get("current") == args.id:
        flow["current"] = None
    if not _save_flow(store, flow):
        return 1
    print(f"done: {args.id} (근거 {len(evidence)}개 확인) · current: {flow.get('current') or '없음'}")
    return 0


def cmd_usage(args) -> int:
    store = Store(Path(args.root), resolve_state_dir(Path(args.root), args.state_dir)[0])
    path = store.logs_dir / "usage.jsonl"
    rows = []
    try:
        for line in path.read_text(encoding="utf-8").splitlines():
            try:
                rows.append(json.loads(line))
            except json.JSONDecodeError:
                pass
    except OSError:
        pass
    if not rows:
        print(f"사용량 기록이 아직 없어요 ({path}). 정리·분석 세션이 claude 또는 antigravity일 때 기록돼요.")
        return 0
    names = {"analyze": "흐름도 만들기", "page": "정리 페이지"}
    print(f"사용량 ({path})")
    tot = {"n": 0, "input": 0, "output": 0, "cost": 0.0, "has_cost": False}
    for kind in ("analyze", "page"):
        rs = [r for r in rows if r.get("kind") == kind]
        if not rs:
            continue
        inp, out = sum(r.get("input") or 0 for r in rs), sum(r.get("output") or 0 for r in rs)
        costs = [r["cost_usd"] for r in rs if r.get("cost_usd") is not None]
        cost = f" · ${sum(costs):.2f}" if costs else ""
        nodes = len({r.get("node") for r in rs}) if kind == "page" else 0
        per = f" · 한 번 평균 입력 {inp // len(rs):,} / 출력 {out // len(rs):,}"
        print(f"- {names[kind]}: {len(rs)}번" + (f" (노드 {nodes}개)" if nodes else "")
              + f" · 입력 {inp:,} / 출력 {out:,}{cost}{per}")
        tot["n"] += len(rs); tot["input"] += inp; tot["output"] += out
        if costs:
            tot["cost"] += sum(costs); tot["has_cost"] = True
    print(f"- 합계: {tot['n']}번 · 입력 {tot['input']:,} / 출력 {tot['output']:,}"
          + (f" · ${tot['cost']:.2f}" if tot["has_cost"] else ""))
    agents = sorted({f"{r.get('agent')}{' · ' + r['model'] if r.get('model') else ''}" for r in rows})
    print(f"  (세션: {', '.join(agents)}. 입력에는 캐시에서 다시 읽은 토큰도 들어 있어요)")
    return 0


def cmd_check(args) -> int:
    store = Store(Path(args.root), resolve_state_dir(Path(args.root), args.state_dir)[0])
    store.reload_flow()
    if store.flow_error == "flow.json 없음" or store.is_draft:
        print(f"flow.json이 아직 없어요 (상태 폴더: {store.dir}). "
              "`flow-tutor watch`를 켜서 시작 화면에서 흐름도를 만들어 주세요.", file=sys.stderr)
        return 1
    if store.flow_error:
        print("flow.json 형식 오류:", file=sys.stderr)
        for e in store.flow_error.split("; "):
            print(f"  - {e}", file=sys.stderr)
        return 1
    n = len(store.flow["nodes"])
    print(f"flow.json 정상 (노드 {n}개, current: {store.flow.get('current') or '없음'})")
    print(f"상태 폴더: {store.dir}")
    print(f"HTML 저장본: {store.html_path}")
    return 0


def cmd_render(args) -> int:
    store = Store(Path(args.root), resolve_state_dir(Path(args.root), args.state_dir)[0])
    store.reload_flow()
    if not store.flow:
        print(store.flow_error, file=sys.stderr)
        return 1
    out = store.save_html(Path(args.out).expanduser().resolve() if args.out else None)
    print(out)
    return 0


def cmd_watch(args) -> int:
    root = Path(args.root)
    state_dir, decided = resolve_state_dir(root, args.state_dir)
    if not args.once:
        try:   # 다른 감시 프로그램이 같은 폴더를 쓰는 중이면 파일을 옮기지 않도록 포트부터 확인
            with socket.socket() as probe:
                # 방금 끈 감시 프로그램의 연결이 남아 있는 동안(TIME_WAIT)에도 다시 켤 수 있게. 켜져 있는 것은 그대로 막힌다
                probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                probe.bind(("127.0.0.1", args.port))
        except OSError as exc:
            print(f"포트 {args.port}을(를) 열지 못함 ({exc.strerror}). 다른 감시 프로그램이 켜져 있거나 다른 프로그램이 쓰는 중. --port로 바꿔 주세요.", file=sys.stderr)
            return 1
    if not args.state_dir and migrate_hidden(root):
        state_dir, decided = resolve_state_dir(root, None)
    if decided:
        place = Path(state_dir).expanduser().resolve() if state_dir else in_project_dir(root)
        moved = migrate_legacy(root.resolve(), place)
        if moved:
            log(f"자료 파일을 {data_dir_of(root.resolve(), place)} 로 모음: {', '.join(moved)}")
    store = Store(root, state_dir)
    # 정리 세션 · 모델: 명령에 준 값 > 시작 화면에서 고른 값(config.json) > claude
    cfg = store.load_config() if decided else {}
    args.agent = args.agent or cfg.get("agent") or "claude"
    if args.model is None:
        args.model = cfg.get("model") or None
    if not args.agent_cmd and not shutil.which(AGENT_CMDS[args.agent][0]):
        log(f"주의: '{AGENT_CMDS[args.agent][0]}' 명령을 찾지 못함. 시작 화면에서 다른 쪽을 고르거나 설치해 주세요.")
    store.reload_flow()
    if store.flow_error and store.flow_error != "flow.json 없음":
        log(f"흐름도 오류: {store.flow_error}")
    ctl = None if args.once else Controller(store, args, decided)
    if ctl:
        store.extra = ctl.view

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
        server = ThreadingHTTPServer(("127.0.0.1", args.port), make_handler(store, ctl, args.port))
    except OSError as exc:
        print(f"포트 {args.port}을(를) 열지 못함 ({exc.strerror}). 다른 감시 프로그램이 켜져 있거나 다른 프로그램이 쓰는 중. --port로 바꿔 주세요.", file=sys.stderr)
        return 1
    threading.Thread(target=worker, daemon=True).start()
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{args.port}/"
    log(f"흐름도 화면: {url}  (끄려면 Ctrl+C)")
    if not store.flow:
        log("흐름도가 아직 없어요. 브라우저의 시작 화면에서 설정하고 「흐름도 만들기」를 눌러 주세요.")
    else:
        log(f"상태 폴더: {store.dir}")
    if not args.no_open:
        webbrowser.open(url)

    if store.flow and not store.is_draft:
        log(progress_line(store))
    last_auto = 0.0
    try:
        while True:
            if store.reload_flow():
                if store.flow_error and store.flow_error != "flow.json 없음":
                    log(f"흐름도 오류: {store.flow_error}")
                elif store.flow and not store.is_draft:
                    log(f"흐름도 갱신 (current: {store.flow.get('current') or '없음'})")
                    last_auto = 0.0   # 흐름도가 바뀌면 바로 저장
            enqueue_pending()
            if time.time() - last_auto >= 5:   # 이해 표시 등 작은 변경도 몇 초 안에 파일로
                last_auto = time.time()
                autosave(store)
            time.sleep(args.interval)
    except KeyboardInterrupt:
        out = autosave(store)
        log(f"감시 종료{f' · 마지막 상태 저장: {out}' if out else ''}")
        server.shutdown()
    return 0


def main() -> int:
    if IS_WINDOWS:
        # 출력을 파일 · 다른 프로그램으로 넘길 때 코드 페이지에 없는 글자(━ 등)로 멈추지 않게
        for stream in (sys.stdout, sys.stderr):
            try:
                stream.reconfigure(errors="replace")
            except (AttributeError, ValueError):
                pass
    ap = argparse.ArgumentParser(description="flow-tutor 감시 프로그램")
    sub = ap.add_subparsers(dest="cmd", required=True)

    def common(p):
        p.add_argument("--root", default=".", help="작업 중인 프로젝트 루트 (기본: 현재 폴더)")
        p.add_argument("--state-dir", help="결과를 둘 위치 (기본: <root>/flow-tutor). 그 안에 <프로젝트 이름>.html 과 <프로젝트 이름>-data/ 가 생김. 프로젝트에 파일을 만들면 안 될 때 밖으로")

    p = sub.add_parser("init", help="상태 폴더와 학습 프로필 양식 만들기")
    common(p)
    p = sub.add_parser("check", help="flow.json 형식 검사")
    common(p)
    p = sub.add_parser("render", help="지금 상태를 보기 전용 HTML 한 장으로 저장 (기본: <위치>/<프로젝트 이름>.html 덮어쓰기)")
    common(p)
    p.add_argument("--out")
    p = sub.add_parser("list", help="노드 목록을 짧게 (개발 세션용)")
    common(p)
    p.add_argument("--edges", action="store_true", help="연결도 같이 보기")
    p = sub.add_parser("show", help="노드 하나의 내용 보기")
    common(p)
    p.add_argument("id")
    p = sub.add_parser("start", help="노드 작업 시작 기록 (current로)")
    common(p)
    p.add_argument("id")
    p = sub.add_parser("done", help="노드 완료 기록 (what · why · 근거)")
    common(p)
    p.add_argument("id")
    p.add_argument("--what", help="무엇을 했나 (한두 문장, 사실만)")
    p.add_argument("--why", help="왜 그렇게 했나 (한두 문장)")
    p.add_argument("--evidence", "-e", action="append",
                   help="근거 코드 `파일:줄` 또는 `파일:시작-끝:설명` (여러 번 가능). 주면 기존 근거를 바꾼다")
    p.add_argument("--next", help="이어서 작업할 노드 id (current로)")
    p = sub.add_parser("usage", help="정리·분석 세션 토큰 사용량 합계")
    common(p)
    p = sub.add_parser("watch", help="감시 + 정리 세션 자동 실행 + 실시간 화면")
    common(p)
    p.add_argument("--agent", choices=sorted(AGENT_CMDS), help="정리·분석 세션 (기본: 시작 화면에서 고른 값, 없으면 claude)")
    p.add_argument("--model", help="정리·분석 세션 모델 (예: sonnet). 기본: 시작 화면에서 고른 값")
    p.add_argument("--agent-cmd", help="정리 세션 명령을 직접 지정 (프롬프트는 표준 입력으로 전달)")
    p.add_argument("--port", type=int, default=8765)
    p.add_argument("--interval", type=float, default=1.0, help="flow.json 확인 주기(초)")
    p.add_argument("--timeout", type=int, default=600, help="정리 세션 하나의 제한 시간(초)")
    p.add_argument("--analyze-timeout", type=int, default=1800, help="흐름도 만들기(분석 세션) 제한 시간(초)")
    p.add_argument("--once", action="store_true", help="밀린 정리만 하고 끝내기 (화면 없음)")
    p.add_argument("--no-open", action="store_true", help="브라우저를 자동으로 열지 않기")

    args = ap.parse_args()
    return {"init": cmd_init, "check": cmd_check, "render": cmd_render, "watch": cmd_watch, "list": cmd_list,
            "show": cmd_show, "start": cmd_start, "done": cmd_done, "usage": cmd_usage}[args.cmd](args)


if __name__ == "__main__":
    sys.exit(main())
