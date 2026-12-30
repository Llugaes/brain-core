"""Trusted host bridge. Models receive reviewed checks only, never a writer or handle."""

import json
import os
import re
import time
from contextlib import closing

import codex_dialogue as d
import semantic_index as si

RESTRICTED = (
    si.PRIVATE
    + "|仅本地|禁止转发|不外发|不参考|不用历史|不沿用|不要参考|不共享|只看本仓|仅本项目|不跨项目|不外传|先别按|别用历史"
)


def current(workspace):
    import codex_experience as engine
    import desktop_experience as desktop

    sid = os.environ.get("CODEX_THREAD_ID")
    if not sid:
        return
    if not any(desktop.HOME.glob("state_*.sqlite")):
        return
    with closing(d.host(desktop.HOME)) as state:
        row = state.execute(
            "SELECT rollout_path,cwd FROM threads WHERE id=? AND source='vscode'",
            (sid,),
        ).fetchone()
    if not row:
        return
    path, cwd = row
    loc = d.location(cwd, desktop.ROOT, desktop.HOME, vars(engine))
    if not loc or loc[0].parent.parent.name not in ("company", "personal"):
        return
    target = d.location(workspace, desktop.ROOT, desktop.HOME, vars(engine))
    if target != loc and not (
        loc[0].stem.startswith("workspace-")
        and workspace.is_relative_to(engine.native_path(cwd).resolve())
        and target
        and target[0].parent.parent.name == loc[0].parent.parent.name
    ):
        return
    src = d.transcript(desktop.HOME, path, sid, cwd, vars(engine))
    if not src or src.suffix == ".zst":
        return
    with closing(d.connect(loc)) as db, db:
        query, info = d.consume(
            db, loc, src, sid, cwd, vars(engine), live="current", limit=2
        )
        if (
            not d.clean(query)
            or not info.get("active_id")
            or re.search(RESTRICTED, query, re.IGNORECASE)
        ):
            return
    owner = d.ExperienceSession(loc, "codex", sid)
    owner.stream = d.digest(sid)
    return owner, info["active_id"]


def valid_refs(db, refs):
    return all(si.active_version(db, k) == v for k, v in refs.items())


class Job:
    """Controller-side object. Never serialized into the delegate prompt."""

    def __init__(self, loc, step, hint, offered):
        self.offered = offered
        self.loc, self.step, self.hint = loc, step, hint

    def binding(self):
        with closing(d.connect(self.loc)) as db:
            return db.execute(
                "SELECT scope FROM pool.jobs_v11 WHERE step=?", (self.step,)
            ).fetchone()[0]

    def valid(self):
        with closing(d.connect(self.loc)) as db:
            row = db.execute(
                "SELECT refs,status,turn FROM pool.jobs_v11 WHERE step=?", (self.step,)
            ).fetchone()
            return bool(
                row
                and row[1] != "stale"
                and not si.retired_v3(db, row[2])
                and valid_refs(db, json.loads(row[0]))
            )

    def finish(self, session, status, exits, artifacts):
        with closing(d.connect(self.loc)) as db, db:
            agent, refs, turn, old, prior = db.execute(
                "SELECT agent,refs,turn,status,session FROM pool.jobs_v11 WHERE step=?",
                (self.step,),
            ).fetchone()
            linked = d.digest(agent, session) if session else None
            if prior and linked != prior:
                raise ValueError("agent session changed")
            if not valid_refs(db, json.loads(refs)) or si.retired_v3(db, turn):
                status = "stale"
            elif old != "running":
                return old
            elif status not in ("done", "returned", "failed", "decision", "blocked"):
                status = "failed"
            if linked and status in ("done", "returned", "decision", "blocked"):
                for source in self.offered:
                    si.trace_use(db, turn, source, 1)
            blob = (
                si.sealed(json.dumps(artifacts).encode())
                if artifacts and os.name == "nt"
                else None
            )
            db.execute(
                """UPDATE pool.jobs_v11 SET session=?,status=?,failed=?,passed=?,artifacts=? WHERE step=?""",
                (
                    linked,
                    status,
                    sum(isinstance(v, int) and v != 0 for v in exits),
                    exits.count(0),
                    blob,
                    self.step,
                ),
            )
            return status


def delegate(owner, turn, agent, step, query, session=None, *, expected_scope=None):
    """A forwarded request has no user-event method. Only the trusted owner can bind it."""
    if not turn or not step or not re.fullmatch("[a-z0-9._-]{1,40}", agent):
        raise ValueError("missing delegation identity")
    loc = owner.loc
    uid = d.digest(owner.stream, turn)
    scope = d.digest(loc[0].parent.parent.name, d.project_identity(loc[2], loc[0].stem))
    if expected_scope and scope != expected_scope:
        raise ValueError("different experience scope")
    key = d.digest(scope, uid, agent, step)
    cid = d.digest(agent, session) if session else None
    now = int(time.time() * 1000)
    with closing(d.connect(loc)) as db, db:
        if (
            expected_scope
            and not db.execute(
                "SELECT 1 FROM pool.jobs_v11 WHERE agent=? AND session=? AND scope=?",
                (agent, cid, scope),
            ).fetchone()
        ):
            raise ValueError("missing previous experience record")
        refs = {}
        for scope0, raw, prior, status in db.execute(
            "SELECT scope,refs,turn,status FROM pool.jobs_v11 WHERE agent=? AND session=?",
            (agent, cid),
        ):
            if scope != scope0 or status == "stale" or si.retired_v3(db, prior):
                raise ValueError("stale or different agent scope")
            if not valid_refs(db, json.loads(raw)):
                raise ValueError("experience changed; use fresh session")
            refs.update(json.loads(raw))
        if refs and re.search(RESTRICTED, query, re.IGNORECASE):
            raise ValueError("session has prior experience; use fresh session")
        if not valid_refs(db, refs) or si.retired_v3(db, uid):
            raise ValueError("experience changed; use fresh session")
        project = db.execute("SELECT source_project(?)", (loc[0].stem,)).fetchone()[0]
        checks = {}
        offered = []
        if not re.search(RESTRICTED, query, re.IGNORECASE):
            rows = si.rank_v3(db, query, now, uid, project) + si.transferable_v8(
                db, project, query, uid, now
            )
            for row in rows:
                source = row[2]
                r = db.execute(
                    """SELECT card FROM pool.windows_v3 WHERE id=? AND shared=1 AND limited=0
                  AND state IN ('D','F') AND id<>?""",
                    (source, uid),
                ).fetchone()
                if (
                    not r
                    or not re.fullmatch("[一-龥，。、：；？！]{2,80}", r[0] or "")
                    or re.search(si.PRIVATE + "|" + si.LOCAL, r[0], re.IGNORECASE)
                ):
                    continue
                if r[0] in checks or si.environment_conflict(r[0], query):
                    continue
                v = si.active_version(db, source)
                if v:
                    refs[source] = v
                    offered.append(source)
                    checks[r[0]] = source[:10] + "@" + v[:10]
                if len(checks) >= 2:
                    break
        db.execute(
            """INSERT OR IGNORE INTO pool.jobs_v11(step,turn,agent,session,scope,refs,status)
            VALUES(?,?,?,?,?,?,'running')""",
            (key, uid, agent, cid, scope, json.dumps(refs, sort_keys=True)),
        )
        saved = db.execute(
            "SELECT refs FROM pool.jobs_v11 WHERE step=?", (key,)
        ).fetchone()
        if json.loads(saved[0]) != refs:
            raise ValueError("changed step references")
        hint = "\n".join(f"[{v}] {k}" for k, v in checks.items())
        return Job(loc, key, hint, offered)


def touched_paths(step, paths):
    if step.get("tool_name") not in (
        "write_to_file",
        "replace_file_content",
        "multi_replace_file_content",
        "edit_file",
        "write_file",
    ):
        return
    info = step.get("tool_info") or {}
    data = info.get("parameters") or info.get("input") or {}
    if isinstance(data, str):
        try:
            data = json.loads(data)
        except ValueError:
            return
    if isinstance(data, dict):
        for k in ("TargetFile", "target_file", "path", "file_path", "Path", "FilePath"):
            if isinstance(data.get(k), str):
                paths.add(data[k])


def artifacts(root, paths):
    import hashlib

    out = {}
    for name in sorted(paths)[:12]:
        p = root / name
        if (
            not p.is_relative_to(root)
            or not d.safe_file(p)
            or not p.is_file()
            or p.stat().st_size > 1000000
        ):
            continue
        if any(k.startswith(".") for k in p.relative_to(root).parts):
            continue
        out[str(p)] = hashlib.sha256(p.read_bytes()).hexdigest()
    return out
