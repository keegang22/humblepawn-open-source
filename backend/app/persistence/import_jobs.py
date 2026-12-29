"""Per-account import lease and atomic game checkpoints."""
import json
import time
from contextlib import closing
from datetime import datetime, timezone
from uuid import uuid4

from backend.app.contracts.stats import ArchiveSelection
from backend.app.db import get_connection


def initial(selection):
    until = int(time.time() * 1000)
    if selection.to_date:
        end = datetime.combine(selection.to_date, datetime.max.time(), timezone.utc)
        until = min(until, int(end.timestamp() * 1000))
    return {"snapshot": int(time.time()), "fetched": 0, "imported": 0, "analyzed": 0, "skipped": 0,
            "failed": 0, "total": 0,
            "chesscom": {}, "lichess": {"until": until}}


def current(path, owner):
    with closing(get_connection(path)) as conn:
        row = conn.execute("SELECT * FROM archive_jobs WHERE owner=?", (owner,)).fetchone()
        if row and row["paused"] != 2:
            return {"id": row["job_id"],
                    "selection": ArchiveSelection.model_validate_json(row["selection"]).model_dump(mode="json"),
                    "running": row["lease_until"] > time.time(),
                    **counts(json.loads(row["checkpoint"]))}
    return None


def counts(state):
    # Jobs saved by earlier versions have no imported or total count.
    return {key: state.get(key, 0) for key in
            ("fetched", "imported", "analyzed", "skipped", "failed", "total")}


def claim(path, owner, selection, job_id):
    worker = uuid4().hex
    now = int(time.time())
    with closing(get_connection(path)) as conn, conn:
        conn.execute("DELETE FROM archive_jobs WHERE owner=? AND paused=2 AND lease_until<=?", (owner, now))
        if not job_id:
            job_id = uuid4().hex
            conn.execute("""INSERT INTO archive_jobs(owner,job_id,selection,checkpoint,lease_until,worker)
                         VALUES(?,?,?,?,0,'') ON CONFLICT(owner) DO NOTHING""",
                         (owner, job_id, selection.model_dump_json(), json.dumps(initial(selection))))
        # Compare parsed selections, so fields added since the job was saved take their defaults.
        saved = conn.execute("SELECT selection FROM archive_jobs WHERE owner=? AND job_id=?",
                             (owner, job_id)).fetchone()
        if not saved or ArchiveSelection.model_validate_json(saved["selection"]) != selection:
            return None
        changed = conn.execute("""UPDATE archive_jobs SET worker=?,lease_until=?,paused=0
            WHERE owner=? AND job_id=? AND paused<>2 AND lease_until<=?""",
            (worker, now + 300, owner, job_id, now))
        if not changed.rowcount:
            return None
        state = conn.execute("SELECT checkpoint FROM archive_jobs WHERE job_id=?", (job_id,)).fetchone()
        return job_id, worker, json.loads(state["checkpoint"])


def save(path, job_id, worker, state, key=None, outcome=None, release=False, outcomes=None):
    with closing(get_connection(path)) as conn, conn:
        changed = conn.execute("""UPDATE archive_jobs SET checkpoint=?,lease_until=?
            WHERE job_id=? AND worker=?""",
            (json.dumps(state), 0 if release else int(time.time()) + 300, job_id, worker))
        if not changed.rowcount:
            raise InterruptedError
        if release:
            conn.execute("DELETE FROM archive_jobs WHERE job_id=? AND worker=? AND paused=2", (job_id, worker))
        for identity, result in (outcomes or ({key: outcome} if key else {})).items():
            conn.execute("INSERT INTO archive_outcomes(job_id,identity,outcome) VALUES(?,?,?)",
                         (job_id, identity, result))


def pause(path, owner, job_id):
    with closing(get_connection(path)) as conn, conn:
        conn.execute("UPDATE archive_jobs SET paused=1 WHERE owner=? AND job_id=? AND paused<>2", (owner, job_id))


def cancel(path, owner, job_id):
    with closing(get_connection(path)) as conn, conn:
        conn.execute("""UPDATE archive_jobs SET paused=2
                        WHERE owner=? AND job_id=?""", (owner, job_id))
        conn.execute("""DELETE FROM archive_jobs WHERE owner=? AND job_id=?
                        AND paused=2 AND lease_until<=?""", (owner, job_id, time.time()))


def check_running(conn, job_id, worker):
    row = conn.execute("SELECT paused FROM archive_jobs WHERE job_id=? AND worker=?",
                       (job_id, worker)).fetchone()
    if not row or row["paused"]:
        raise InterruptedError


def finished_keys(conn, job_id):
    return {row["identity"] for row in
            conn.execute("SELECT identity FROM archive_outcomes WHERE job_id=?", (job_id,)).fetchall()}


def pending(conn, job_id, worker, key):
    check_running(conn, job_id, worker)
    return conn.execute("SELECT 1 FROM archive_outcomes WHERE job_id=? AND identity=?",
                        (job_id, key)).fetchone() is None


def discard(path, owner, job_id):
    with closing(get_connection(path)) as conn, conn:
        conn.execute("DELETE FROM archive_jobs WHERE owner=? AND job_id=?", (owner, job_id))
