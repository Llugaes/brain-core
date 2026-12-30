"""On-demand Windows reviewer. No raw input, network provider or persistent queries."""

import ctypes
import json
import os
import secrets
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

from profile_context import review_event, wake_review
from semantic_index import sealed

STATE = "profile-review-ready-v1.bin"
IDLE = 180
MIN_FREE = 6 * 1024**3


def enough_memory():
    mem = (ctypes.c_ulonglong * 8)()
    mem[0] = ctypes.sizeof(mem)
    return bool(
        ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(mem))
        and mem[2] >= MIN_FREE
    )


def supervise(base):
    """Run inside the existing single-owner desktop watcher, off its scan loop."""
    if os.name != "nt":
        return

    def wait():
        kernel = ctypes.windll.kernel32
        event = ctypes.c_void_p(review_event(base, create=True))
        if not event.value:
            return
        worker = None
        try:
            while kernel.WaitForSingleObject(event, -1) == 0:
                if worker and worker.poll() is None:
                    continue
                if (base / "pause").exists() or not enough_memory():
                    continue
                try:
                    worker = subprocess.Popen(
                        [
                            sys.executable,
                            "-E",
                            "-s",
                            "-B",
                            "-X",
                            "utf8",
                            str(Path(__file__).resolve()),
                        ],
                        stdin=subprocess.DEVNULL,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        creationflags=subprocess.CREATE_NO_WINDOW,
                    )
                except OSError:
                    continue
        finally:
            kernel.CloseHandle(event)

    threading.Thread(target=wait, daemon=True, name="review-wakeup").start()


def available_gpu():
    """Only opt into Vulkan on a single idle, well-provisioned adapter."""
    try:
        path = Path(os.environ["SystemRoot"]) / "System32" / "nvidia-smi.exe"
        data = subprocess.check_output(
            [
                str(path),
                "--query-gpu=memory.free,utilization.gpu",
                "--format=csv,noheader,nounits",
            ],
            timeout=1,
            creationflags=subprocess.CREATE_NO_WINDOW,
            stderr=subprocess.DEVNULL,
        ).strip()
        free, busy = map(int, data.split(b","))
        return free >= 5120 and busy < 25
    except (OSError, ValueError, KeyError, subprocess.SubprocessError, AttributeError):
        return False


def owner_alive(parent):
    if not parent:
        return False
    return ctypes.windll.kernel32.WaitForSingleObject(parent, 0) == 0x102


def contain():
    """Dedicated process only. Kernel tears down the model even on worker crash."""
    k = ctypes.windll.kernel32
    k.CreateJobObjectW.restype = ctypes.c_void_p
    job = ctypes.c_void_p(k.CreateJobObjectW(None, None))
    # JOBOBJECT_EXTENDED_LIMIT_INFORMATION, LimitFlags at byte 16 on Win64.
    limits = (ctypes.c_uint32 * 36)()
    limits[4] = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    if (
        ctypes.sizeof(ctypes.c_void_p) != 8
        or not job.value
        or not k.SetInformationJobObject(
            job, 9, ctypes.byref(limits), ctypes.sizeof(limits)
        )
        or not k.AssignProcessToJobObject(job, ctypes.c_void_p(-1))
    ):
        raise OSError("cannot supervise reviewer")
    # No inheritable handle. Keep the job open until this worker exits.


def send(conn, data):
    packet = sealed(json.dumps(data, ensure_ascii=False).encode())
    conn.sendall(len(packet).to_bytes(2, "big") + packet)


def receive(conn):
    with conn.makefile("rb") as f:
        n = int.from_bytes(f.read(2), "big")
        if not 0 < n <= 4096:
            raise ValueError("invalid frame")
        return json.loads(sealed(f.read(n), True))


def version(ps):
    return ps.digest(
        "review-v1",
        Path(__file__).with_name("observation_policy.py").read_text(encoding="utf8"),
        ps.AUDIT,
        Path(__file__).read_text(encoding="utf8"),
        Path(ps.privacy.__file__).read_text(encoding="utf8"),
        Path(ps.__file__).read_text(encoding="utf8"),
    )


def prime_reviewer(ps, fn):
    # Only the fixed public warm-up is allowed extra time for shader compilation.
    ps.review(lambda req: fn(req, prime=True), {0: "比较不同布局对阅读和操作的影响"})


def serve(base):
    import msvcrt

    import profile_semantic as ps

    lock = base / "profile-review.lock"
    if not ps.dialogue.safe_file(lock):
        return
    with lock.open("a+b") as f:
        msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        contain()
        kernel = ctypes.windll.kernel32
        kernel.OpenProcess.restype = ctypes.c_void_p
        parent = ctypes.c_void_p(kernel.OpenProcess(0x100000, False, os.getppid()))
        if not parent.value or not owner_alive(parent):
            return
        identity = ps.bv.fingerprint()
        if not ps.permitted(base, identity) or not enough_memory():
            return
        revision = version(ps)
        accelerated = available_gpu()
        with (
            ps.privacy.server(
                base, review=True, timeout=8, accelerate=accelerated
            ) as fn,
            socket.socket() as srv,
        ):
            if accelerated:
                # Prime only synthetic public input. Never cache a user prompt.
                prime_reviewer(ps, fn)
            if not owner_alive(parent) or not ps.permitted(base, identity):
                return
            srv.bind(("127.0.0.1", 0))
            srv.listen(2)
            srv.settimeout(1)
            generation = secrets.token_hex(16)
            ps.po.write(
                base,
                STATE,
                {
                    "port": srv.getsockname()[1],
                    "generation": generation,
                    "version": revision,
                    "identity": identity,
                    "pid": os.getpid(),
                    "accelerated": accelerated,
                },
            )
            try:
                last = time.monotonic()
                while (
                    time.monotonic() - last < IDLE
                    and owner_alive(parent)
                    and enough_memory()
                    and ps.permitted(base, identity)
                    and version(ps) == revision
                ):
                    try:
                        conn, _ = srv.accept()
                    except TimeoutError:
                        continue
                    with conn:
                        conn.settimeout(1)
                        try:
                            request = receive(conn)
                            if (
                                not isinstance(request, list)
                                or len(request) != 3
                                or request[0] != generation
                                or not isinstance(request[1], str)
                                or len(request[1]) != 32
                                or not ps.po.allowed(request[2])
                            ):
                                continue
                        except (OSError, ValueError, TypeError):
                            continue
                        _, nonce, summary = request
                        if not ps.permitted(base, identity):
                            break
                        verdict = bool(ps.review(fn, {0: summary}))
                        last = time.monotonic()
                        try:
                            send(conn, [generation, nonce, verdict])
                        except OSError:
                            pass
                        del request, summary
            finally:
                path = base / STATE
                if ps.dialogue.safe_file(path):
                    path.unlink(missing_ok=True)


def check(base, identity, summary, trace):
    """None means no supervisor. Refusal and failed IPC never authorize export."""
    import profile_semantic as ps

    if os.name != "nt" or base != ps.BASE:
        return None
    if (
        not ps.po.allowed(summary)
        or not ps.permitted(base, identity)
        or not enough_memory()
    ):
        return False
    revision = version(ps)
    deadline = time.monotonic() + 4.0
    stale = None
    signalled = False
    while True:
        state = ps.po.read(base, STATE)
        if (
            state
            and state.get("generation") != stale
            and state.get("version") == revision
            and state.get("identity") == identity
        ):
            try:
                conn = socket.create_connection(
                    ("127.0.0.1", int(state["port"])), timeout=0.25
                )
            except OSError:
                stale = state.get("generation")
            else:
                with conn:
                    nonce = secrets.token_hex(16)
                    generation = state["generation"]
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        return False
                    conn.settimeout(remaining)
                    send(conn, [generation, nonce, summary])
                    result = receive(conn)
                    if trace is not None:
                        trace.update(
                            review_mode="joined" if signalled else "warm",
                            review_pid=state["pid"],
                        )
                    return (
                        result == [generation, nonce, True]
                        and result[2] is True
                        and ps.permitted(base, identity)
                    )
        if not signalled:
            if not wake_review(base):
                return None
            signalled = True
        if time.monotonic() >= deadline or not ps.permitted(base, identity):
            return False
        time.sleep(0.08)


if __name__ == "__main__":
    import profile_semantic as ps

    serve(ps.BASE)
