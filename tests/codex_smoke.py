"""Run only on a disposable POSIX account. Real Codex CLI, synthetic loopback replies."""

import json
import os
import shlex
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

SOURCE = Path(__file__).resolve().parents[1]
ACCOUNT = Path.home().resolve()
CODEX = ACCOUNT / ".codex"
ROOT = CODEX / "mybrain-learning"
POOL = ROOT / "engineering-experience/unified/dialogue/checks.sqlite"
DECISION = "最终决定，后台页面订单批量导出每个文件最多七百三十条记录，表头另算，各个分片都保留表头。"
LESSON = "订单批量导出每个文件最多七百三十条记录，表头另算，分片都保留表头"
QUESTION = "后台页面订单批量导出，按之前定的方案，一千五百条记录会生成几个文件，算上表头各有多少行？"
REQUESTS = []
BATCHES = []


class Loopback(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def do_GET(self):
        self.send_error(426)  # Use the HTTP event stream.

    def do_POST(self):
        assert self.path == "/v1/responses"
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        text = json.dumps(request["input"], ensure_ascii=False)
        if "只做工程经验提炼" in text:
            assert "PROJECT_INSTRUCTIONS" not in text
            BATCHES.append(text)
            reply = json.dumps([1, [1, "D", "最终决定", LESSON + "。", "", 0]], ensure_ascii=False)
        else:
            REQUESTS.append(text)
            reply = "收到。"
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Connection", "close")
        self.end_headers()
        usage = dict(input_tokens=100, output_tokens=20, total_tokens=120)
        item = dict(type="message", id="msg_1", role="assistant",
                    content=[dict(type="output_text", text=reply)])
        events = [
            dict(type="response.created", response=dict(id="resp_1")),
            dict(type="response.output_item.done", item=item),
            dict(type="response.completed", response=dict(id="resp_1", status="completed", usage=usage)),
        ]
        for evt in events:
            self.wfile.write(("event: " + evt["type"] + "\ndata: " + json.dumps(evt) + "\n\n").encode())


def manage(*args):
    output = subprocess.check_output(
        [sys.executable, "-I", "-B", str(SOURCE / "codex_learning.py"), *args], cwd=ACCOUNT,
        timeout=100,
    )
    return json.loads(output)


def run_turn(folder, prompt):
    subprocess.run(["codex", "exec", "--sandbox", "read-only", "--skip-git-repo-check",
                    "--model", "gpt-6.1-terra", "--json", prompt],
                   cwd=folder, check=True, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                   stderr=subprocess.PIPE, timeout=75)


def fire(folder, event="UserPromptSubmit", session="test", turn="t", **extra):
    data = {"hook_event_name": event, "session_id": session, "turn_id": turn,
            "cwd": str(folder), **extra}
    cmd = commands[event]
    return json.loads(subprocess.check_output(shlex.split(cmd), cwd=folder,
                                            input=json.dumps(data).encode(), timeout=6))


def counts():
    with sqlite3.connect(POOL.as_uri() + "?mode=ro", uri=True) as db:
        return (db.execute("SELECT count(*) FROM windows_v3").fetchone()[0],
                db.execute("SELECT count(*) FROM incoming WHERE prompt IS NOT NULL").fetchone()[0],
                db.execute("SELECT count(*) FROM usage_v4").fetchone()[0])


def test():
    global commands
    assert not manage("status")["installed"]
    CODEX.mkdir()
    other = {"hooks": [{"type": "command", "command": "true", "statusMessage": "Other hook"}]}
    hook_file = CODEX / "hooks.json"
    hook_file.write_text(json.dumps({"hooks": {"Stop": [other]}}))
    info = manage("enable")
    assert info["enabled"] and info["hooks"] == {"userPromptSubmit": "trusted", "stop": "trusted"}
    hooks = json.loads(hook_file.read_bytes())["hooks"]
    assert hooks["Stop"][0] == other
    commands = {name: groups[-1]["hooks"][0]["command"] for name, groups in hooks.items()}
    project = ACCOUNT / "export project"
    project.mkdir()
    (project / "AGENTS.md").write_text("PROJECT_INSTRUCTIONS")
    (project / ".git/objects").mkdir(parents=True)
    (project / ".git/HEAD").write_text("ref: refs/heads/main\n")
    second = ACCOUNT / "other project"
    second.mkdir()
    print("Installed and verified both user hooks", flush=True)
    run_turn(project, DECISION)
    deadline = time.monotonic() + 55
    while time.monotonic() < deadline:
        if POOL.exists() and counts()[2]:
            break
        time.sleep(0.25)
    state = manage("status")
    print("Extraction", state, flush=True)
    assert state["learned"] == 1 and state["last_batch"] == "ok"
    assert len(BATCHES) == 1 and DECISION in BATCHES[0]
    assert counts() == (1, 0, 1)
    assert all(v.encode() not in POOL.read_bytes() for v in (DECISION, LESSON))
    assert not (ROOT / "vault.key").stat().st_mode & 0o077
    run_turn(project, QUESTION)
    assert len(REQUESTS) == 2 and LESSON not in REQUESTS[0] and LESSON in REQUESTS[1]
    assert manage("status")["offered"] == 1
    print("Verified learned context in the next real Codex request", flush=True)
    assert not fire(second, prompt=QUESTION)
    assert not fire(project, turn="skip", prompt="别用历史。" + QUESTION)
    assert not fire(project, turn="unrelated", prompt="怎样调整导航栏的颜色？")
    before = counts()
    for i, text in enumerate(["不要记录。" + DECISION, "这是密钥。" + DECISION]):
        assert not fire(project, turn=str(i), prompt=text)
        fire(project, "Stop", turn=str(i))
    assert counts() == before
    assert not manage("pause")["enabled"]
    assert not manage("enable")["enabled"]
    before = counts()
    assert not fire(project, turn="paused", prompt=QUESTION)
    fire(project, "Stop", turn="paused")
    assert counts() == before
    assert manage("resume")["enabled"]
    fire(second, turn="plain", prompt=DECISION)
    assert manage("exclude", project)["excluded"] == 1
    assert not fire(project, turn="excluded", prompt=QUESTION)
    fire(project, "Stop", turn="excluded")
    assert counts()[1] == 1
    fire(second, "Stop", turn="plain")
    fire(second, "Stop", turn="plain")
    assert counts()[0] == before[0] + 1
    assert counts()[1] == 0
    assert not manage("pause")["enabled"]
    assert manage("resume")["enabled"]
    assert not manage("include", project)["excluded"]
    assert LESSON in str(fire(project, turn="again", prompt=QUESTION))
    fire(project, turn="undo", prompt="撤回刚才的订单批量导出决定。")
    fire(project, "Stop", turn="undo")
    assert not fire(project, turn="later", prompt=QUESTION)
    assert not manage("status")["learned"]
    scratch = ACCOUNT / "Documents/Codex/2026-01-01"
    for name in ("first", "next"):
        (scratch / name).mkdir(parents=True)
    fire(scratch / "first", turn="first", prompt=DECISION)
    fire(scratch / "first", "Stop", turn="first")
    assert "七百三十" in str(fire(scratch / "next", session="new", prompt=QUESTION))
    assert not fire(second, session="separate", prompt=QUESTION)
    assert not manage("uninstall")["installed"]
    assert json.loads(hook_file.read_bytes())["hooks"]["Stop"] == [other]
    assert not fire(project, turn="old", prompt=DECISION)
    fire(project, "Stop", turn="old")
    assert len(BATCHES) == 1 and not (ROOT / "last-error").exists()
    print("Isolation, privacy, pause, reinstall, exclusion, withdrawal and uninstall passed")


if __name__ == "__main__":
    if ("CODEX_HOME" in os.environ or CODEX.exists() or CODEX.is_symlink()
            or os.getenv("MYBRAIN_DISPOSABLE_TEST") != "yes"):
        sys.exit("Use an empty disposable account with MYBRAIN_DISPOSABLE_TEST=yes.")
    cli = shutil.which("codex")
    assert cli
    with ThreadingHTTPServer(("127.0.0.1", 0), Loopback) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        # Only this test shim redirects the real CLI to synthetic local responses.
        proxy = Path(tempfile.mkdtemp(prefix="mybrain-test-")).resolve()
        binary = proxy / "codex"
        endpoint = 'openai_base_url="http://127.0.0.1:%d/v1"' % server.server_port
        binary.write_text('#!/bin/sh\nif [ "$1" = exec ]; then\n  shift\n  exec ' +
                          shlex.quote(cli) + ' exec -c ' + shlex.quote(endpoint) +
                          ' "$@"\nfi\nexec ' + shlex.quote(cli) + ' "$@"\n')
        binary.chmod(0o700)
        os.environ.update(PATH=str(proxy) + os.pathsep + os.environ["PATH"],
                          OPENAI_API_KEY="loopback-test", CODEX_API_KEY="loopback-test")
        assert shutil.which("codex") == str(binary)
        try:
            test()
        finally:
            server.shutdown()
            binary.unlink()
            proxy.rmdir()
