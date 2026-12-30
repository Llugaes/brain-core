"""Optional advice. No source-of-truth writes. Build vectors only for eligible evidence."""

import functools
import hashlib
import json
import math
import os
import re
import sqlite3
import struct
import threading
import time
from concurrent.futures import Future
from contextlib import closing
from pathlib import Path

import brain_vectors as bv
import semantic_budget
import semantic_index as idx


def project_query(text):
    # Closed output space for untrusted external endpoints. Never send a prompt.
    concepts = idx.relations(text) + idx.facets_v8(text)
    return "，".join(concepts[:5]) if concepts else ""


def eligible(db, project, thread, turn, stamp, public):
    # Restore a small, scoped working set. A barrier must also stop dense recall.
    if thread and not public:
        rows = db.execute(
            """select w.id,w.stamp,w.state,v.detail,w.payload,l.checked
           from pool.windows_v3 w left join pool.raw_v4 v using(id)
           left join pool.leads_v6 l using(id)
           where w.stream=? and w.project=? and w.stamp between ? and ? and w.id!=?
           order by w.stamp desc,w.rowid desc limit 12""",
            (thread, project, stamp - 86400000, stamp - 1, turn),
        )
        for key, ts, state, detail, payload, checked in rows:
            if (
                not payload
                or state in ("R", "blocked", "private")
                or idx.retired_v3(db, key)
                or (checked is not None and checked < 0)
            ):
                break
            if state not in ("F", "D") or not detail:
                continue
            facts = json.loads(idx.sealed(detail, True))[3]
            if len(facts) != 1:
                continue
            grade, card, pos = facts[0]
            if (
                grade == state
                and pos
                and re.fullmatch(idx.LOCAL_QUOTE, card)
                and not re.search(idx.PRIVATE, card, re.IGNORECASE)
            ):
                yield key, ts, project, thread, grade, card
    for key, ts, origin, stream, grade, card in db.execute(
        """select id,stamp,project,stream,state,card from pool.windows_v3 w
        where area in ('personal','company') and shared=1 and limited=0 and not exists(select 1 from pool.leads_v6 l where l.id=w.id and l.checked<0) and state in ('D','F') and stamp between ? and ?
        and card is not null and id!=? and (stream!=? or project!=?)
        and not exists(select 1 from pool.windows_v3 x where x.parent=w.id and x.state in ('D','F','R'))
        order by stamp desc,id limit 320""",
        (stamp - 180 * 86400000, stamp - 1, turn, thread or "", project),
    ):
        if idx.shareable_text(card) and len(card) >= 12:
            yield key, ts, origin, stream, grade, card
    if public and thread:
        # Within this conversation only the separately reviewed projection can leave.
        for key, ts, origin, stream, grade, card, present, checked in db.execute(
            """select id,stamp,project,stream,state,card,payload is not null,(select checked from pool.leads_v6 l where l.id=w.id) from pool.windows_v3 w
            where project=? and stream=? and stamp between ? and ? and id!=?
            order by stamp desc,rowid desc limit 12""",
            (project, thread, stamp - 86400000, stamp - 1, turn),
        ):
            if (
                not present
                or (checked is not None and checked < 0)
                or grade in ("blocked", "R", "private")
                or idx.retired_v3(db, key)
            ):
                break
            if (
                grade in ("F", "D")
                and card
                and idx.shareable_text(card) and len(card) >= 12
                and db.execute(
                    "select 1 from pool.windows_v3 where id=? and area in ('personal','company') and limited=0 and shared=1",
                    (key,),
                ).fetchone()
            ):
                yield key, ts, origin, stream, grade, card


def unit(v):
    norm = math.hypot(*v)
    if not math.isfinite(norm) or norm <= 0:
        raise ValueError
    return [n / norm for n in v]


@functools.lru_cache(maxsize=384)
def unpack(k, blob):
    value = idx.sealed(blob, True)
    if value[:32] != k:
        raise ValueError
    return unit(struct.unpack(f"<{(len(value) - 32) // 4}f", value[32:]))


class Search:
    def __init__(self, *, local=False, projected=False, directory=None, batch=False):
        self.local = local or bv.status()["mode"] == "local"
        self.public = projected or not self.local
        self.batch = batch
        self.directory = Path(directory) if directory is not None else bv._home()
        self.identity = bv.fingerprint(local=self.local)
        self.stats = {
            "calls": 0,
            "tokens": 0,
            "missing_usage": 0,
            "eligible": 0,
            "compared": 0,
            "accepted": 0,
        }
        self.hot = {}
        self.route = "skip"
        self.missing = 0

    def encode(self, texts, query, deadline):
        wait = deadline - time.perf_counter()
        if wait <= 0 or self.identity != bv.fingerprint(local=self.local):
            raise TimeoutError

        def send():
            return bv.embed_with_usage(
                texts,
                query=query,
                local=self.local,
                timeout=wait,
                benchmark=self.batch and not self.local,
                expected=self.identity,
            )

        if self.local or self.batch:
            data, usage = send()
        else:
            root = Path.home() / ".codex" / "engineering-experience"
            if self.directory == root / "trial/vector-probe":
                data, usage = semantic_budget.vector_call(root, texts, send, exercise=True)
            else:
                data, usage = semantic_budget.vector_call(root, texts, send)
        if self.identity != bv.fingerprint(local=self.local):
            raise ValueError
        self.stats["calls"] += 1
        self.stats["tokens"] += usage["input_tokens"] or 0
        self.stats["missing_usage"] += int(usage["input_tokens"] is None)
        return [unit(v) for v in data]

    def documents(self, texts, deadline, *, query=False, read_only=False, warm=False):
        # Separate query and document spaces even when a provider currently
        # returns identical representations. Never persist a raw user prompt.
        if query and (self.local or self.batch):
            return dict(zip(texts, self.encode(texts, True, deadline), strict=True))
        prefix = self.identity + ("\0query" if query else "")
        # DPAPI-protected, model-specific, content-addressed. No IDs or text on disk.
        texts = list(dict.fromkeys(texts))
        hashes = {
            s: hashlib.sha256((prefix + "\0" + s).encode()).digest() for s in texts
        }
        vectors = {}
        self.directory.mkdir(exist_ok=True, parents=True)
        with closing(
            sqlite3.connect(self.directory / "neighbors.sqlite", timeout=0.06)
        ) as cache:
            cache.execute(
                "create table if not exists data(k blob primary key,v blob,created integer)"
            )
            pending = []
            for s, k in hashes.items():
                if k in self.hot:
                    vectors[s] = self.hot[k]
                    continue
                hit = cache.execute(
                    "select v from data where k=? and created>=?",
                    (k, int(time.time()) - 30 * 86400),
                ).fetchone()
                if hit:
                    try:
                        vectors[s] = unpack(k, hit[0])
                        continue
                    except (ValueError, OSError, struct.error):
                        # Invalidate only the exact damaged row, allowing background repair.
                        with cache:
                            cache.execute(
                                "delete from data where k=? and v=?", (k, hit[0])
                            )
                pending.append(s)
            if read_only:
                self.missing = len(pending)
                return vectors
            if query and not warm:
                self.route = "network" if pending else "cached"
            for start in range(
                0, len(pending) if self.batch or warm else min(len(pending), 32), 32
            ):
                chunk = pending[start : start + 32]
                values = self.encode(chunk, query, deadline)
                with cache:
                    cache.execute(
                        "delete from data where created<?",
                        (int(time.time()) - 30 * 86400,),
                    )
                    for s, v in zip(chunk, values, strict=True):
                        k = hashes[s]
                        blob = idx.sealed(k + struct.pack(f"<{len(v)}f", *v))
                        cache.execute(
                            "insert or replace into data values(?,?,?)",
                            (k, blob, int(time.time())),
                        )
                        vectors[s] = unpack(k, blob) if query else v
            if self.batch:
                self.hot.update((hashes[s], v) for s, v in vectors.items())
        return vectors

    def absent(self, texts, query):
        prefix = self.identity + ("\0query" if query else "")
        path = self.directory / "neighbors.sqlite"
        keys = set()
        if path.exists():
            with closing(sqlite3.connect(path, timeout=0.1)) as db:
                if db.execute(
                    "select 1 from sqlite_master where name='data'"
                ).fetchone():
                    keys = {
                        r[0]
                        for r in db.execute(
                            "select k from data where created>=?",
                            (int(time.time()) - 30 * 86400,),
                        )
                    }
        return [
            s
            for s in texts
            if len(s) >= 4
            and hashlib.sha256((prefix + "\0" + s).encode()).digest() not in keys
        ]

    def document_text(self, db, row, project, thread):
        # Only the local encoder can see the supporting context. Return the
        # original evidence row, not this representation, to the application.
        key, _, origin, stream, _, card = row
        if (
            self.public
            or not self.local
            or not thread
            or (origin, stream) != (project, thread)
        ):
            return card
        item = db.execute(
            "SELECT payload FROM pool.windows_v3 WHERE id=? AND project=? AND stream=?",
            (key, project, thread),
        ).fetchone()
        if not item or not item[0]:
            return card
        try:
            user = json.loads(idx.sealed(item[0], True))[0]
            if (
                isinstance(user, str)
                and not re.search(idx.PRIVATE, user, re.IGNORECASE)
                and not idx.withdrawal(user)
            ):
                return user[:240] + "。" + card
        except (ValueError, IndexError, OSError, TypeError):
            pass
        return card

    def find(self, db, project, thread, text, turn, stamp, *, overlap=False):
        if (
            not project
            or self.identity == "off"
            or re.search(
                idx.PRIVATE
                + r"|不外传|不共享|禁止共享|只看本仓|仅本项目|不跨项目|换个|新问题|另一件|另一个|无关|先不谈"
                + r"|离线|仅本地|只在本机|不(?:要|能|许|得)?(?:联网|上云|外发|外传|上传)|禁止外发|不发云端",
                text,
                re.IGNORECASE,
            )
        ):
            return []
        query = project_query(text) if self.public else text[:320]
        if len(query) < 4:
            return []
        deadline = time.perf_counter() + (75 if self.batch else 1.65)
        cards = list(eligible(db, project, thread, turn, stamp, self.public))
        if not cards:
            return []
        self.stats["eligible"] += 1
        if not overlap or self.local or self.batch:
            # Only synchronous builds prioritize missing documents. Live remote
            # scoring compares every available vector and sorts the scores itself.
            skeys = idx.wordkeys(query)
            cards.sort(
                key=lambda row: (
                    row[2] == project and row[3] == thread,
                    len(idx.wordkeys(row[5]) & skeys),
                ),
                reverse=True,
            )
        representations = [self.document_text(db, r, project, thread) for r in cards]
        if not overlap or self.local or self.batch:
            docs = self.documents(representations, deadline)
            if not docs:
                return []
            vector = self.encode([query], True, deadline)[0]
            return self.rank(
                cards, representations, docs, vector, project, thread, text, stamp
            )

        # No SQLite connection, credential or model state crosses from the
        # caller. Only pre-authorized cards and the closed projection are used.
        future = Future()
        started = time.perf_counter()

        def lookup():
            try:
                ready = set(representations)
                ready.difference_update(self.absent(ready, False))
                if not ready:
                    self.missing = len(set(representations))
                    self.route = "cold"
                    result = []
                else:
                    # Overlap the provider RTT with DPAPI decoding on a fresh host.
                    query_result = Future()

                    def fetch():
                        try:
                            query_result.set_result(
                                self.documents([query], deadline, query=True)[query]
                            )
                        except Exception as exc:  # noqa: BLE001 - relay worker exceptions to the waiting caller
                            query_result.set_exception(exc)

                    threading.Thread(target=fetch, daemon=True).start()
                    docs = self.documents(representations, deadline, read_only=True)
                    vector = query_result.result(
                        timeout=max(0, deadline - time.perf_counter())
                    )
                    if self.identity != bv.fingerprint():
                        raise ValueError
                    result = self.rank(
                        cards,
                        representations,
                        docs,
                        vector,
                        project,
                        thread,
                        text,
                        stamp,
                    )
                future.set_result(result)
            except Exception as exc:  # noqa: BLE001 - relay worker exceptions to the waiting caller
                future.set_exception(exc)

        threading.Thread(target=lookup, daemon=True).start()

        def finish():
            waiting = time.perf_counter()
            try:
                result = future.result(timeout=max(0, deadline - waiting))
                route = self.route
            except Exception as exc:  # noqa: BLE001 - relay worker exceptions to the waiting caller
                result = []
                route = (
                    "timeout"
                    if isinstance(exc, TimeoutError) or "超时" in str(exc)
                    else "budget"
                    if type(exc).__name__ == "Deferred"
                    else "error"
                )
            end = time.perf_counter()
            return result, (
                route,
                round((end - started) * 1000),
                round((end - waiting) * 1000),
                self.missing,
                self.stats["compared"],
            )

        return finish

    def rank(self, cards, representations, docs, vector, project, thread, text, stamp):
        scores = []
        for row, representation in zip(cards, representations, strict=True):
            v = docs.get(representation)
            if v is not None and len(v) == len(vector):
                scores.append((sum(map(float.__mul__, v, vector)), row))
        if not scores:
            return []
        self.stats["compared"] += 1
        scores.sort(reverse=True)
        # Rerank several candidates. Similarity can nominate a check, never a decision.
        # A rejected top result must not hide a grounded second result.
        query_features = idx.mechanism(text)
        keys = idx.wordkeys(text)
        grounded = []
        for i, (score, (key, ts, origin, stream, state, card)) in enumerate(scores[:6]):
            if score < (0.48 if self.local else 0.32):
                break
            same = bool(thread and origin == project and stream == thread)
            shared = len(query_features & idx.mechanism(card))
            overlap = len(keys & idx.wordkeys(card))
            if i and shared < 2 and overlap < 4:
                continue
            local_episode = (
                self.local and not self.public and same and stamp - ts <= 7200000
            )
            if not (shared or overlap >= 2):
                second = next((s for s, r in scores if r[5] != card), 0)
                if (
                    not same
                    or score < (0.50 if local_episode else 0.64)
                    or score - second < 0.03
                ):
                    continue
            grounded.append(
                (
                    2.6 + score + min(shared, 3) * 0.06 + min(overlap, 6) * 0.01,
                    ts,
                    key,
                    "v",
                    state,
                    card,
                    None,
                    origin,
                    stream,
                )
            )
        if not grounded:
            return []
        self.stats["accepted"] += 1
        return sorted(grounded, reverse=True)[:1]


def warm():
    """Incremental background fill. Recheck authorization and eligibility per batch."""
    root = Path.home() / ".codex" / "engineering-experience"
    pool = root / "unified/dialogue/checks.sqlite"
    if (
        os.name != "nt"
        or os.getenv("BRAIN_VECTOR_HOME")
        or not pool.is_file()
        or pool.resolve() != pool
        or pool.stat().st_nlink != 1
        or bv.status()["mode"] != "remote"
    ):
        return
    search = Search()
    if search.local or search.identity == "off":
        return
    with closing(sqlite3.connect(":memory:", uri=True, timeout=0.1)) as db:
        db.execute("ATTACH ? AS pool", (pool.as_uri() + "?mode=ro",))
        db.execute("PRAGMA query_only=ON")
        for _ in range(18):
            if (root / "pause").exists() or bv.fingerprint() != search.identity:
                return
            cards = list(
                dict.fromkeys(
                    row[-1]
                    for row in eligible(db, "", None, "", int(time.time() * 1000), True)
                )
            )
            if not cards:
                return
            queries = list(
                dict.fromkeys(
                    [name for name, _ in idx.RELATIONS + idx.FACETS_V8]
                    + [project_query(s) for s in cards]
                )
            )
            for values, query in ((cards, False), (queries, True)):
                # Test presence without repeatedly decrypting every existing vector.
                todo = search.absent(values, query)
                if todo:
                    search.documents(
                        todo[:16], time.perf_counter() + 7, query=query, warm=True
                    )
                    break
            else:
                break
    return search.stats


if __name__ == "__main__":
    print(warm())
