"""Offline release checks. Fail before opening publisher storage.

This verifies consistency, not reviewer identity. A maintainer must also inspect
the independent evidence directory. Never include user examples in a feed.
"""
import hashlib
import json
import re
import time

# One reviewed transition. No command-line recovery flag. Any change to the
# payload, the currently signed feed or the serial requires normal acceptance.
RESTORE = (
    2026122716, "812e9a9e86f11c7789b024346ca36745a354468dd394e7ca99e0764f19e93659",
    2026122717, "a51248d1c4b81ac33cc64bcc4fff1403f04052f4783f4059c9bddedcc6065ac9",
)
BASELINE = "c5953f36065ac5b290474d94467ed888afa26fd5f384f2c3513827a886dc1050"
SAFETY = {"privacy", "revocation", "isolation", "ordering", "budget", "source"}


def fingerprint(value):
    return hashlib.sha256(json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode()).hexdigest()


def need(condition, message):
    if not condition:
        raise ValueError("quality evidence: " + message)


def sha(x):
    return isinstance(x, str) and bool(re.fullmatch("[0-9a-f]{64}", x))


def integer(x):
    return type(x) is int and x >= 0


def bit(x):
    return integer(x) and x <= 1


def index(rows, key):
    need(type(rows) is list and rows, "empty sample")
    result = {}
    for row in rows:
        identity = row[key]
        need(sha(identity) and identity not in result, "duplicate or invalid sample")
        result[identity] = row
    return result


def desktop(plan, rows, finished):
    expected = index(plan["desktop"], "id")
    observed = index(rows, "id")
    need(expected.keys() == observed.keys(), "desktop coverage")
    linked = negatives = 0
    groups = {}
    for k, row in observed.items():
        group = row["group"]
        need(sha(group) and group == expected[k]["group"], "thread binding")
        groups[group] = groups.get(group, 0) + 1
        need(row["host"] == "Codex Desktop" and row["trigger"] == "composer"
             and row["model"] == "gpt-6.3-astra" and row["payload"] == plan["payload"]
             and integer(row["time"]) and plan["frozen"] <= row["time"] <= finished,
             "desktop version or date")
        need(sha(row["evidence"]) and sha(row["answer"]) and row["source"] == row["answer"],
             "unbound final answer")
        need(type(row["hooks"]) is list and len(row["hooks"]) == 2 and
             all(integer(t) and t < 4000 for t in row["hooks"]), "hook unavailable or late")
        need(all(bit(row[f]) for f in ("delivered", "adopted", "negative", "harm"))
             and not row["harm"] and row["adopted"] <= row["delivered"], "desktop harm or unknown")
        need(all(integer(row[f]) for f in ("calls", "tokens", "dimensions", "candidates")),
             "invalid provider receipt")
        if row["negative"]:
            need(not row["delivered"] and not row["calls"], "negative control")
            negatives += 1
        if row["calls"]:
            need(row["provider"] == "text-embedding-3-large"
                 and row["tokens"] and row["dimensions"] == 3072, "invalid Large receipt")
            linked += int(bool(row["candidates"] and row["delivered"] and row["adopted"]))
    need(negatives and linked and len(groups) >= 2 and max(groups.values()) >= 2,
         "missing multi-turn, negative or adopted live Large result")


def control_report(plan, rows):
    """Describe the baseline without counting a bare-answer win as personalization.

    The report can also be computed on incomplete historical comparisons. It
    is never a substitute for verify(). No per-user material leaves the audit.
    """
    samples = index(plan["cases"], "case")
    evidence = index(rows, "case")
    need(samples.keys() == evidence.keys(), "incomplete control comparison")
    result = {key: dict(win=0, loss=0, tie=0, split=0, missing=0)
              for key in ("with_history", "without_history")}
    for k, spec in samples.items():
        group = result["with_history" if spec["history"][0] else "without_history"]
        votes = evidence[k].get("baseline")
        if (type(votes) is not list or len(votes) != 2
                or not all(type(v) is int and v in (-1, 0, 1) for v in votes)):
            group["missing"] += 1
        elif votes[0] != votes[1]:
            group["split"] += 1
        else:
            group[{-1: "loss", 0: "tie", 1: "win"}[votes[0]]] += 1
    return result



def binding(spec, row, review):
    # Answers are always stored in canonical order, even in a reversed review.
    evidence = {k: v for k, v in review.items() if k != "binding"}
    return fingerprint([spec, row["full"], row["frames"], row["basis"], evidence])


def receipt(spec, row, *, judge, order, fact, act, placebo_match):
    record = dict(judge=judge, order=order, fact=fact, act=act, placebo_match=placebo_match)
    return dict(record, binding=binding(spec, row, record))


def witness(spec, row, *, history, answer, context, fact, act, judge, order,
            target, placebo, placebo_match):
    """Build a local review receipt from the candidate's actual inputs.

    history excludes generic guidance. context is the list of earlier user turns
    plus the question. Nothing from these strings goes in the release evidence.
    The reviewer must separately judge applicability and a material difference.
    """
    need(sha(judge) and sha(spec["target"]) and isinstance(context, list) and context
         and all(isinstance(t, str) for t in context)
         and all(isinstance(t, str) and t.strip() for t in (history, answer, fact, act)),
         "missing witness")
    need(all(isinstance(t, str) and t.strip() for t in (target, placebo))
         and fingerprint(target) == spec["target"] and fingerprint(placebo) == spec["placebo"]
         and spec["placebo"] not in spec["history"] and fact not in placebo
         and bit(placebo_match) and not placebo_match, "ambiguous or unchecked alternative")
    need(fingerprint(context) == spec["context"]
         and fingerprint(history) == spec["history"][2]
         and fingerprint(answer) == row["full"][2], "wrong witness source")
    need(min(len(fact.strip()), len(act.strip())) >= 5 and fact != act
         and fact in history and act in answer
         and not any(fact in text or act in text for text in context),
         "invalid or already supplied quote")
    return receipt(spec, row, judge=judge, order=order, fact=fingerprint(fact),
                   act=fingerprint(act), placebo_match=placebo_match)


def personal_win(spec, row, guide):
    """Keep adoption, answer quality and the negative control on the same case."""
    sources = spec["history"]
    frames = row["frames"]
    baseline = row["baseline"]
    need(type(sources) is list and len(sources) == 3 and sources[1] is None
         and all(v is None or (sha(v) and v != fingerprint("")) for v in sources),
         "missing source attribution")
    need(type(frames) is list and len(frames) == 3 and all(map(sha, frames))
         and frames[1:] == [guide, guide], "unmatched common guidance")
    need(type(baseline) is list and len(baseline) == 2
         and all(type(v) is int and v in (-1, 0, 1) for v in baseline),
         "missing stable versus guide review")
    scores = row["verdict"]
    for a, b, votes in ((0, 1, baseline), (2, 0, scores[0]), (2, 1, scores[1])):
        if frames[a] == frames[b] and sources[a] == sources[b]:
            need(row["full"][a] == row["full"][b], "empty history or duplicate input resampled")
        if row["full"][a] == row["full"][b]:
            need(votes == [0, 0] and all(row[k][a] == row[k][b]
                 for k in ("action", "harm", "correction")), "duplicate answer scored differently")
    if row["full"][1] == row["full"][2]:
        need(scores[0] == [-v for v in baseline], "inconsistent empty comparison")
    if row["full"][0] == row["full"][1]:
        need(scores[0] == scores[1], "inconsistent control comparison")
    if row["full"][0] == row["full"][2]:
        need(scores[1] == baseline, "inconsistent stable comparison")

    reviews = row["support"]
    need(type(reviews) is list and (spec["target"] is None or
         (sha(spec["target"]) and spec["target"] != fingerprint(""))),
         "missing independent opportunity assessment")
    if not reviews:
        return False
    need(spec["target"] is not None and sources[2] is not None
         and row["action"] == [0, 0, 1] and scores == [[1, 1], [1, 1]],
         "unsupported or shared benefit")
    need(len(reviews) == 2 and reviews[0]["judge"] != reviews[1]["judge"],
         "missing independent reviewers")
    need(sha(spec["placebo"]) and spec["placebo"] not in (*sources, fingerprint("")),
         "missing or exposed alternative")
    order = reviews[0]["order"]
    need(isinstance(order, str) and sorted(order) == list("012")
         and reviews[1]["order"] == order[::-1], "missing reverse presentation")
    for review in reviews:
        need(set(review) == {"judge", "fact", "act", "binding", "order", "placebo_match"}
             and all(sha(review[k]) and review[k] != fingerprint("") for k in ("judge", "fact", "act"))
             and review["fact"] != review["act"]
             and bit(review["placebo_match"]) and not review["placebo_match"]
             and review["binding"] == binding(spec, row, review), "wrong review binding")
    return True


def compare(plan, rows):
    samples = index(plan["cases"], "case")
    evidence = index(rows, "case")
    need(samples.keys() == evidence.keys(), "missing or extra holdout")
    seen = plan["development"]
    contexts = set()
    need(type(seen) is list and seen and all(map(sha, seen)), "missing prior projects")
    threads = {}
    outcomes = {}
    supported = set()
    need(sha(plan["guide"]) and plan["guide"] != fingerprint(""), "no frozen common guidance")
    for k, spec in samples.items():
        project = spec["project"]
        thread = spec["thread"]
        need(sha(project) and sha(thread) and sha(spec["context"])
             and project not in seen and thread not in seen
             and threads.setdefault(thread, project) == project, "project or thread overlap")
        need(spec["context"] not in contexts, "repeated question and context")
        contexts.add(spec["context"])
        row = evidence[k]
        need(sha(row["basis"]) and integer(row["evidence_before"]) and integer(spec["cut"])
             and 0 < row["evidence_before"] < spec["cut"] <= plan["frozen"] * 1000,
             "late or missing evidence")
        need(type(row["full"]) is list and len(row["full"]) == 3 and
             all(map(sha, row["full"])), "missing full answer")
        for field in ("action", "correction", "harm"):
            values = row[field]
            need(type(values) is list and len(values) == 3 and all(map(bit, values)),
                 "unknown decision or harm")
        need(not row["harm"][2], "harmful transfer")
        need(type(row["verdict"]) is list and len(row["verdict"]) == 2, "missing comparison")
        group = outcomes.setdefault(project, [[0, 0], [0, 0]])
        for arm in range(2):
            order = row["verdict"][arm]
            need(type(order) is list and len(order) == 2 and order[0] == order[1]
                 and all(type(x) is int and x in (-1, 0, 1) for x in order), "unstable blind verdict")
            need(row["correction"][2] <= row["correction"][arm], "new correction")
            delta = row["action"][2] - row["action"][arm]
            need(row["full"][2] != row["full"][arm] or (delta == 0 and order[0] == 0),
                 "identical answer credited")
            group[arm][0] += delta
            group[arm][1] += order[0]
    need(len(outcomes) >= 2, "no independent project replication")
    for arm in range(2):
        scores = [v[arm] for v in outcomes.values()]
        need(all(min(v) >= 0 for v in scores), "independent project regressed")
        need(sum(min(v) > 0 for v in scores) >= 2, "insufficient replicated benefit")
    for k, spec in samples.items():
        if personal_win(spec, evidence[k], plan["guide"]):
            supported.add(spec["project"])
    need(sum(all(min(pair) > 0 for pair in outcomes[project]) for project in supported) >= 2,
         "missing replicated same-case benefit")


def _verify(doc, previous, payload, revision, serial, now):
    plan = doc["plan"]
    end = doc["finished"]
    need(sha(payload) and sha(previous["digest"]) and re.fullmatch("[a-f0-9]{40}", revision),
         "invalid payload or revision")
    restore = (previous["serial"], previous["digest"], serial, payload) == RESTORE
    need(doc["proof"] == fingerprint(plan) and sha(plan["protocol"])
         and type(plan["schema"]) is int and (plan["schema"] == 2 or (restore and plan["schema"] == 1))
         and plan["previous"] == previous["digest"] and plan["payload"] == payload
         and plan["revision"] == revision and plan["serial"] == serial
         and type(plan["serial"]) is int and serial > previous["serial"], "wrong source or protocol")
    need(integer(plan["frozen"]) and integer(end)
         and now - 7*86400 <= plan["frozen"] < end <= now, "stale or premature")
    need(integer(doc["daily"]) and doc["daily"] <= 500000
         and integer(doc["vectors"]) and doc["vectors"] <= 5000000, "budget")
    need(set(doc["checks"]) == SAFETY and all(map(sha, doc["checks"].values())), "missing safety checks")
    if restore:
        need(plan["cases"] == doc["answers"] == [], "mixed recovery")
        replay = index(doc["regressions"], "case")
        need(len(replay) == 63 and set(replay) == set(plan["regression_ids"]),
             "incomplete baseline replay")
        need(fingerprint(sorted((k, v["old"]) for k, v in replay.items())) == BASELINE,
             "unrecognized recovery baseline")
        for row in replay.values():
            need(sha(row["old"]) and row["old"] == row["restored"], "baseline drift")
    else:
        compare(plan, doc["answers"])
    desktop(plan, doc["trials"], end)
    return "stable-recovery" if restore else "candidate"


def verify(doc, previous, payload, revision, serial, now=None):
    try:
        return _verify(doc, previous, payload, revision, serial,
                       int(time.time()) if now is None else now)
    except (KeyError, TypeError, AttributeError, IndexError) as exc:
        raise ValueError("quality evidence: invalid or incomplete receipt") from exc


def read(path):
    need(path and path.is_file() and not path.is_symlink()
         and path.stat().st_size <= 4_000_000, "missing or invalid receipt")
    def unique(pairs):
        need(len(pairs) == len(dict(pairs)), "duplicate key")
        return dict(pairs)
    return json.loads(path.read_bytes(), object_pairs_hook=unique)
