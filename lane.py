#!/usr/bin/env python3
"""Codex chat lane for the local 70B. Audits and repetitive checks run here.
Codex keeps owner decisions. The runner yields so local work stays at 80%."""

from __future__ import annotations

import json
import re
import sys
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DATA = ROOT / "data"
STATIC = ROOT / "static"
SESSIONS = Path("/Users/edgardelacruz/.codex/sessions/2026/12/11")
OPEN_TASKS = Path(
    "/Users/edgardelacruz/Desktop/master-task-list/cerg-master-task-list-20261210/OPEN-TASKS.md"
)
OLLAMA = "http://127.0.0.1:11434/api/generate"
MODEL = "llama3.3:70b-32k"
HOST = "127.0.0.1"
PORT = 18771
LOCAL_SHARE = 0.80
CODEX_STATUSES = frozenset(
    {"blocked", "awaiting-approval", "awaiting-edgar", "held"}
)
SECRET_RE = re.compile(
    r"(?i)(api[_-]?key|token|password|secret|BEGIN [A-Z ]*PRIVATE KEY)[=:\s]+\S+"
)

STATE_LOCK = threading.Lock()
RUN_LOCK = threading.Lock()
STATE: dict = {
    "phase": "idle",
    "detail": "",
    "dump": None,
    "audit_text": "",
    "audit": None,
    "local_seconds": 0.0,
    "yield_seconds": 0.0,
}


def now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def scrub(text: str) -> str:
    return SECRET_RE.sub("[redacted]", text)


def message_text(payload: dict) -> str:
    content = payload.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for piece in content:
            if isinstance(piece, str):
                parts.append(piece)
            elif isinstance(piece, dict):
                parts.append(str(piece.get("text") or ""))
        return "\n".join(parts)
    return ""


def harvest_sessions() -> list[dict]:
    sessions: list[dict] = []
    if not SESSIONS.is_dir():
        return sessions
    for path in sorted(SESSIONS.glob("*.jsonl"), key=lambda item: item.stat().st_mtime):
        nickname = ""
        cwd = ""
        session_id = path.stem
        turns: list[str] = []
        with path.open(encoding="utf-8", errors="replace") as handle:
            for line in handle:
                try:
                    record = json.loads(line)
                except json.JSONDecodeError:
                    continue
                payload = record.get("payload") or {}
                if record.get("type") == "session_meta":
                    cwd = str(payload.get("cwd") or cwd)
                    session_id = str(payload.get("id") or session_id)
                    if payload.get("agent_nickname"):
                        nickname = str(payload["agent_nickname"])
                if record.get("type") != "response_item":
                    continue
                if payload.get("type") != "message" or payload.get("role") != "user":
                    continue
                text = " ".join(scrub(message_text(payload)).split())
                if not text or text.startswith("<"):
                    continue
                turns.append(text[:2000])
        if not turns:
            continue
        sessions.append(
            {
                "id": session_id,
                "file": path.name,
                "cwd": cwd,
                "nickname": nickname,
                "user_turns": turns,
                "modified": datetime.fromtimestamp(
                    path.stat().st_mtime
                ).astimezone().isoformat(timespec="seconds"),
            }
        )
    return sessions


def parse_open_tasks() -> list[dict]:
    tasks: list[dict] = []
    if not OPEN_TASKS.is_file():
        return tasks
    for line in OPEN_TASKS.read_text(encoding="utf-8").splitlines():
        if not line.startswith("|"):
            continue
        cells = [cell.strip() for cell in line.strip("|").split("|")]
        if len(cells) < 5 or not cells[0].isdigit():
            continue
        status = cells[3]
        title = cells[4]
        owner = "codex" if status in CODEX_STATUSES else "local"
        reason = (
            "Owner decision, hold, or blocker. Codex keeps it."
            if owner == "codex"
            else "Repetitive evidence check or audit. Local model takes it."
        )
        tasks.append(
            {
                "rank": int(cells[0]),
                "id": cells[1],
                "lane": cells[2],
                "status": status,
                "title": title,
                "owner": owner,
                "reason": reason,
            }
        )
    return tasks


def build_dump() -> dict:
    tasks = parse_open_tasks()
    local = [task for task in tasks if task["owner"] == "local"]
    codex = [task for task in tasks if task["owner"] == "codex"]
    return {
        "generated_at": now_iso(),
        "model": MODEL,
        "bandwidth": {"local": LOCAL_SHARE, "codex": round(1 - LOCAL_SHARE, 2)},
        "rule": (
            "Local model audits repetitive and in-progress rows. "
            "Codex keeps blocked, held, awaiting-approval, and awaiting-edgar rows. "
            "The runner idles after each local job so local compute is 80% of the cycle."
        ),
        "sessions": harvest_sessions(),
        "tasks": tasks,
        "counts": {
            "sessions": 0,
            "tasks": len(tasks),
            "local": len(local),
            "codex": len(codex),
            "local_share_of_tasks": round(len(local) / len(tasks), 3) if tasks else 0,
        },
    }


def write_dump(dump: dict) -> Path:
    DATA.mkdir(exist_ok=True)
    dump["counts"]["sessions"] = len(dump["sessions"])
    target = DATA / "context-dump.json"
    target.write_text(json.dumps(dump, indent=2, ensure_ascii=False), encoding="utf-8")
    index = DATA / "CONTEXT-INDEX.md"
    lines = [
        "# Context index",
        "",
        f"Generated {dump['generated_at']}. Model `{dump['model']}`.",
        "",
        f"Tasks: {dump['counts']['local']} local, {dump['counts']['codex']} Codex, "
        f"task share local {dump['counts']['local_share_of_tasks']}.",
        "",
        "## Codex chats",
        "",
    ]
    for session in dump["sessions"]:
        last = session["user_turns"][-1][:240]
        lines.append(f"- {session['nickname'] or session['id']}: {last}")
    lines.extend(["", "## Codex keeps", ""])
    for task in dump["tasks"]:
        if task["owner"] == "codex":
            lines.append(f"- {task['id']} [{task['status']}] {task['title']}")
    index.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return target


def set_state(**fields: object) -> None:
    with STATE_LOCK:
        STATE.update(fields)


def snapshot() -> dict:
    with STATE_LOCK:
        return json.loads(json.dumps(STATE))


def ollama_audit(dump: dict) -> dict:
    local = [
        {"id": task["id"], "status": task["status"], "title": task["title"]}
        for task in dump["tasks"]
        if task["owner"] == "local"
    ]
    codex = [
        {"id": task["id"], "status": task["status"], "title": task["title"]}
        for task in dump["tasks"]
        if task["owner"] == "codex"
    ]
    chats = [
        {
            "nickname": session["nickname"] or session["id"],
            "last_user": session["user_turns"][-1][:400],
        }
        for session in dump["sessions"]
    ]
    prompt = (
        "You are the local auditor helping live Codex chats. "
        "You do repetitive checks only. You do not approve, post, push, delete, pay, "
        "or change credentials. Codex keeps the reserved rows.\n"
        "Reply with JSON only: "
        '{"summary": str, "local_checks": [{"id": str, "check": str}], '
        '"codex_keep_confirm": [str], "do_not_do": [str]}\n'
        "Local rows to audit:\n"
        + json.dumps(local, ensure_ascii=False)
        + "\nReserved for Codex:\n"
        + json.dumps(codex, ensure_ascii=False)
        + "\nLive Codex chats, last user turn:\n"
        + json.dumps(chats, ensure_ascii=False)
    )
    body = json.dumps(
        {
            "model": MODEL,
            "prompt": prompt,
            "stream": False,
            "format": "json",
            "keep_alive": "30m",
            "options": {"temperature": 0, "num_ctx": 32768, "num_predict": 1200},
        }
    ).encode()
    request = urllib.request.Request(
        OLLAMA, data=body, headers={"Content-Type": "application/json"}
    )
    started = time.time()
    with urllib.request.urlopen(request, timeout=900) as response:
        payload = json.loads(response.read().decode())
    elapsed = round(time.time() - started, 1)
    text = payload.get("response") or ""
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError:
        parsed = {"unparsed": text[:4000]}
    return {
        "model": MODEL,
        "seconds": elapsed,
        "eval_count": payload.get("eval_count"),
        "answer": parsed,
        "finished_at": now_iso(),
    }


def yield_for_codex(elapsed: float) -> float:
    idle = round(elapsed * (1 - LOCAL_SHARE) / LOCAL_SHARE, 1)
    set_state(phase="yielding", detail=f"Leaving the 70B idle {idle}s so Codex keeps 20%.")
    time.sleep(idle)
    return idle


def run_once() -> dict:
    if not RUN_LOCK.acquire(blocking=False):
        return snapshot()
    try:
        set_state(phase="running", detail=f"Auditing on {MODEL}.")
        print(f"local audit start {MODEL}", flush=True)
        dump = build_dump()
        write_dump(dump)
        set_state(dump=dump)
        try:
            audit = ollama_audit(dump)
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
            set_state(phase="error", detail=str(exc))
            return snapshot()
        text = json.dumps(audit["answer"], indent=2, ensure_ascii=False)
        DATA.mkdir(exist_ok=True)
        (DATA / "last-audit.json").write_text(
            json.dumps(audit, indent=2, ensure_ascii=False), encoding="utf-8"
        )
        set_state(audit=audit, audit_text=text, phase="running", detail="Audit filed.")
        with STATE_LOCK:
            STATE["local_seconds"] = round(float(STATE["local_seconds"]) + audit["seconds"], 1)
        idle = yield_for_codex(float(audit["seconds"]))
        with STATE_LOCK:
            STATE["yield_seconds"] = round(float(STATE["yield_seconds"]) + idle, 1)
        detail = f"Local {audit['seconds']}s, yielded {idle}s."
        set_state(phase="idle", detail=detail)
        print(detail, flush=True)
        return snapshot()
    finally:
        RUN_LOCK.release()


def self_check() -> None:
    dump = build_dump()
    tasks = dump["tasks"]
    if len(tasks) < 60:
        raise SystemExit(f"expected about 64 open tasks, got {len(tasks)}")
    owners = {task["owner"] for task in tasks}
    if owners != {"local", "codex"}:
        raise SystemExit(f"unexpected owners {owners}")
    codex_bad = [
        task for task in tasks if task["owner"] == "codex" and task["status"] not in CODEX_STATUSES
    ]
    if codex_bad:
        raise SystemExit("a non-reserved status was given to Codex")
    local_bad = [
        task for task in tasks if task["owner"] == "local" and task["status"] in CODEX_STATUSES
    ]
    if local_bad:
        raise SystemExit("a reserved status was given to the local model")
    share = dump["counts"]["local_share_of_tasks"]
    if not 0.7 <= share <= 0.9:
        raise SystemExit(f"local task share {share} is outside 70-90%")
    print(
        f"self-check ok tasks={len(tasks)} local={dump['counts']['local']} "
        f"codex={dump['counts']['codex']} share={share} sessions={len(dump['sessions'])}"
    )


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt: str, *args: object) -> None:
        print(f"[{now_iso()}] {self.address_string()} {fmt % args}", flush=True)

    def send_json(self, payload: dict, status: int = 200) -> None:
        raw = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self) -> None:
        if self.path == "/api/state":
            self.send_json(snapshot())
            return
        if self.path in ("/", "/index.html"):
            body = (STATIC / "index.html").read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        self.send_error(404)

    def do_POST(self) -> None:
        if self.path != "/api/run":
            self.send_error(404)
            return
        if RUN_LOCK.locked():
            self.send_json(snapshot(), 202)
            return
        threading.Thread(target=run_once, daemon=True).start()
        self.send_json({"started": True}, 202)


def serve() -> None:
    dump = build_dump()
    write_dump(dump)
    set_state(dump=dump, phase="idle", detail="Context dump filed. Local audit is ready.")
    server = ThreadingHTTPServer((HOST, PORT), Handler)
    print(f"Codex Ollama lane at http://{HOST}:{PORT}", flush=True)
    server.serve_forever()


def main() -> None:
    command = "serve"
    if len(sys.argv) > 1:
        command = sys.argv[1]
    if command == "check":
        self_check()
        return
    if command == "harvest":
        dump = build_dump()
        path = write_dump(dump)
        print(path)
        print(json.dumps(dump["counts"]))
        return
    if command == "run":
        result = run_once()
        print(result.get("detail"))
        print(result.get("audit_text", "")[:2000])
        return
    if command == "serve":
        serve()
        return
    raise SystemExit("use check, harvest, run, or serve")


if __name__ == "__main__":
    main()
