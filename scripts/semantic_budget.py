"""Local admission control for unattended Codex memory jobs. No text or account data."""

import sqlite3
import time
from contextlib import closing
from pathlib import Path

LIMIT = 500000  # microdollars per rolling 24 hours, no cache discounts
VECTOR_MONTH = 5_000_000  # 31 rolling days covers every calendar month
VECTOR = "embedding-large-equivalent"


def vector_month(db, now):
    return db.execute(
        "SELECT coalesce(sum(amount),0) FROM calls WHERE model=? AND stamp>?",
        (VECTOR, now - 31 * 86400),
    ).fetchone()[0]


TERRA = "gpt-6.1-terra"
ASTRA = "gpt-6.3-astra"


class Deferred(RuntimeError):
    pass


def ledger(base, timeout=5):
    file = Path(base) / "inference-budget.sqlite"
    if (
        file.resolve() != file
        or file.is_symlink()
        or (file.exists() and file.stat().st_nlink != 1)
    ):
        raise ValueError("unsafe ledger")
    db = sqlite3.connect(file, timeout=timeout)
    db.execute("""CREATE TABLE IF NOT EXISTS calls(id INTEGER PRIMARY KEY,stamp INTEGER,
              model TEXT,purpose TEXT,amount INTEGER,settled INTEGER)""")
    return db


# Only explicitly identified development/acceptance work is non-recurring.
# Unlabelled usage stays charged, including legacy mixed vector traffic.
ONE_OFF = (
    "v11-test",
    "v16-exercise",
    "observation-normal",
    "observation-blank",
    "profile-replay",
    "development-exercise",
    "vector-exercise",
)


def split(db, now, days, model=None):
    total, extra, held = db.execute(
        """SELECT coalesce(sum(amount),0),
        coalesce(sum(CASE WHEN purpose IN ("""
        + ",".join("?" for _ in ONE_OFF)
        + """) THEN amount ELSE 0 END),0),coalesce(sum(1-settled),0)
        FROM calls WHERE stamp>? AND stamp<=? AND (? IS NULL OR model=?)""",
        (*ONE_OFF, now - days * 86400, now, model, model),
    ).fetchone()
    return total - extra, extra, held


def tracking_only(base):
    """Opt-in belongs to this account, never to the project or synced notes."""
    flag = Path(base) / "cost-policy"
    try:
        st = flag.lstat()
        return (st.st_size == 7 and st.st_nlink == 1 and flag.resolve() == flag
                and flag.is_file() and flag.read_bytes() == b"observe")
    except (OSError, RuntimeError):
        return False


def fits(db, now, purpose, reserve, *, vector=False):
    path = db.execute("PRAGMA database_list").fetchone()[2]
    if path and tracking_only(Path(path).parent):
        return True
    # Only the fixed exercise list gets a separate, also bounded allowance.
    bucket = int(purpose in ONE_OFF)
    return split(db, now, 1)[bucket] + reserve <= LIMIT and (
        not vector or split(db, now, 31, VECTOR)[bucket] + reserve <= VECTOR_MONTH
    )


def peaks(base, lo, hi):
    """Rolling peaks including the carry-in balance. Never rewrite reservations."""
    path = base / "inference-budget.sqlite"
    if not path.is_file() or path.resolve() != path or path.is_symlink() or path.stat().st_nlink != 1 or hi <= lo:
        return None
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        db.execute("BEGIN")
        if not db.execute(
            "SELECT 1 FROM calls WHERE stamp<? AND (stamp>? OR (model=? AND stamp>?)) LIMIT 1",
            (hi, lo - 86400, VECTOR, lo - 31 * 86400),
        ).fetchone():
            return None
        tags = ",".join("?" for _ in ONE_OFF)
        def peak(seconds, model):
            # Evaluate all three sums at the same instants, including the left edge.
            return db.execute(f"""WITH amounts AS (
                SELECT stamp,amount,CASE WHEN purpose IN ({tags}) THEN amount ELSE 0 END extra
                FROM calls WHERE stamp>? AND stamp<? AND (? IS NULL OR model=?)
                UNION ALL SELECT ?,0,0
            ), series AS (
                SELECT stamp,sum(amount-extra) OVER w daily,sum(extra) OVER w once_only,
                sum(amount) OVER w combined FROM amounts
                WINDOW w AS (ORDER BY stamp RANGE BETWEEN ? PRECEDING AND CURRENT ROW)
            ) SELECT max(daily),max(once_only),max(combined) FROM series WHERE stamp>=?""",
                (*ONE_OFF, lo-seconds, hi, model, model, lo, seconds-1, lo)).fetchone()
        data = {}
        for key, window, model in (("rolling_day", 86400, None), ("vector_31d", 31*86400, VECTOR)):
            for suffix, amount in zip(("_peak", "_once_peak", "_all_peak"), peak(window, model)):
                data[key+suffix] = amount / 1e6
        held, extra = db.execute(f"""SELECT count(*),count(*) FILTER(WHERE purpose IN ({tags}))
            FROM calls WHERE settled=0 AND stamp<? AND (stamp>? OR (model=? AND stamp>?))""",
            (*ONE_OFF, hi, lo-86400, VECTOR, lo-31*86400)).fetchone()
        return dict(data, unsettled=held-extra, unsettled_once=extra)


def spent(db, now):
    return db.execute(
        "SELECT coalesce(sum(amount),0) FROM calls WHERE stamp>?", (now - 86400,)
    ).fetchone()[0]


def measured(model, u):
    i, o = u.get("input_tokens"), u.get("output_tokens")
    if type(i) != int or type(o) != int or i <= 0 or o < 0:
        return None
    return (8 if model == ASTRA else 1) * (i + 5 * o)


def charged(base, model, purpose, invoke):
    reserve = {TERRA: 75000, ASTRA: 345000}[model]
    if purpose == "meaning-review":
        reserve = max(reserve, 110000)
    with closing(ledger(base)) as db:
        with db:
            db.execute("BEGIN IMMEDIATE")
            now = int(time.time())
            if not fits(db, now, purpose, reserve):
                raise Deferred()
            key = db.execute(
                "INSERT INTO calls(stamp,model,purpose,amount,settled) VALUES(?,?,?,?,0)",
                (now, model, purpose, reserve),
            ).lastrowid
        # Unknown usage or interrupted process keeps the entire reservation.
        value, u = invoke()
        amount = measured(model, u)
        if amount is not None:
            with db:
                db.execute(
                    "UPDATE calls SET amount=?,settled=1,stamp=? WHERE id=?",
                    (amount, int(time.time()), key),
                )
        return value, u


def vector_call(base, texts, invoke, *, exercise=False, profile=False):
    """Reserve before sending. Use an explicit Large-equivalent rate, not provider billing."""
    import math

    reserve = math.ceil(
        (sum(len(t.encode("utf8")) for t in texts) + 16 * len(texts)) * 0.13
    )
    with closing(ledger(base, timeout=0.06)) as db:
        with db:
            db.execute("BEGIN IMMEDIATE")
            now = int(time.time())
            purpose = "vector-exercise" if exercise else ("profile-vector" if profile else "neighbors")
            if not fits(db, now, purpose, reserve, vector=True):
                raise Deferred()
            key = db.execute(
                "INSERT INTO calls(stamp,model,purpose,amount,settled) VALUES(?,?,?,?,0)",
                (
                    now,
                    VECTOR,
                    purpose,
                    reserve,
                ),
            ).lastrowid
        result, usage = invoke()
        count = usage.get("input_tokens")
        if type(count) is int and count > 0:
            with db:
                db.execute(
                    "UPDATE calls SET amount=?,settled=1,stamp=? WHERE id=?",
                    (math.ceil(count * 0.13), int(time.time()), key),
                )
        return result, usage


def report(base, now=None):
    info = _usage_report(base, now)
    if tracking_only(base):
        info.update(limit_usd=None, vector_month_limit_usd=None)
    return info


def _usage_report(base, now=None):
    now = int(time.time()) if now is None else now
    if not (base / "inference-budget.sqlite").exists():
        return {
            "limit_usd": LIMIT / 1e6,
            "rolling_usd": 0,
            "week_usd": 0,
            "one_off_usd": 0,
            "week_one_off_usd": 0,
            "all_usd": 0,
            "week_all_usd": 0,
            "unsettled": 0,
            "vector_month_usd": 0,
            "vector_recurring_usd": 0,
            "vector_once_usd": 0,
            "vector_month_limit_usd": VECTOR_MONTH / 1e6,
        }
    path = base / "inference-budget.sqlite"
    if path.resolve() != path or path.is_symlink() or path.stat().st_nlink != 1:
        raise ValueError("unsafe ledger")
    with closing(
        sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=5)
    ) as db:
        db.execute("BEGIN")
        total, extra, n = split(db, now, 7)
        daily, once, _ = split(db, now, 1)
        vectors, tests, _ = split(db, now, 31, VECTOR)
        return {
            "limit_usd": LIMIT / 1e6,
            "vector_month_usd": (vectors + tests) / 1e6,
            "vector_recurring_usd": vectors / 1e6,
            "vector_once_usd": tests / 1e6,
            "vector_month_limit_usd": VECTOR_MONTH / 1e6,
            "rolling_usd": daily / 1e6,
            "one_off_usd": once / 1e6,
            "week_one_off_usd": extra / 1e6,
            "all_usd": (daily + once) / 1e6,
            "week_all_usd": (total + extra) / 1e6,
            "week_usd": total / 1e6,
            "unsettled": n,
        }


def charge_context(base, hint, *, exercise=False):
    # One upper-bound estimate for the added candidate packet. Never count it
    # as an observed model charge or an adoption.
    reserve = (len(hint.encode("utf8")) + 24) * 8
    with closing(ledger(base, timeout=0.08)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        now = int(time.time())
        if not fits(db, now, "development-exercise" if exercise else "profile-context", reserve):
            return False
        db.execute(
            "INSERT INTO calls(stamp,model,purpose,amount,settled) VALUES(?,?,?,?,1)",
            (
                now,
                "profile-context-bound",
                "development-exercise" if exercise else "profile-context",
                reserve,
            ),
        )
    return True
