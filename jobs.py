"""Durable storage and state transitions for Rose's background jobs."""
import json
import os
import sqlite3
import uuid
from datetime import datetime, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.getenv("ROSE_JOBS_DB", os.path.join(HERE, "jobs.db"))
MAX_GEMINI_REQUESTS = 30
STATUSES = {"queued", "running", "done", "failed", "needs_you", "cancelled"}
JOB_FIELDS = {"title", "request", "status", "steps_json", "result", "error",
              "attempts", "gemini_requests", "created", "updated", "heartbeat"}


class JobNotFound(KeyError):
    pass


class JobCancelled(RuntimeError):
    pass


class JobRequestLimit(RuntimeError):
    pass


def utc_now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _connect(path=None):
    conn = sqlite3.connect(path or DB_PATH, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=30000")
    conn.execute("PRAGMA journal_mode=WAL")
    return conn


def init_db(path=None):
    with _connect(path) as conn:
        conn.execute("""CREATE TABLE IF NOT EXISTS jobs (
            id TEXT PRIMARY KEY,
            title TEXT NOT NULL,
            request TEXT NOT NULL,
            status TEXT NOT NULL CHECK(status IN ('queued','running','done','failed','needs_you','cancelled')),
            steps_json TEXT NOT NULL DEFAULT '[]',
            result TEXT NOT NULL DEFAULT '',
            error TEXT NOT NULL DEFAULT '',
            attempts INTEGER NOT NULL DEFAULT 0,
            gemini_requests INTEGER NOT NULL DEFAULT 0,
            created TEXT NOT NULL,
            updated TEXT NOT NULL,
            heartbeat TEXT
        )""")
        # Retry timing is durable without changing the requested jobs table shape.
        conn.execute("""CREATE TABLE IF NOT EXISTS job_schedule (
            job_id TEXT PRIMARY KEY REFERENCES jobs(id) ON DELETE CASCADE,
            available_at REAL NOT NULL
        )""")


def _decode(row):
    if row is None:
        return None
    item = dict(row)
    try:
        item["steps_json"] = json.loads(item["steps_json"] or "[]")
    except (TypeError, ValueError):
        item["steps_json"] = []
    return item


def create_job(title, request_text, path=None):
    request_text = " ".join(str(request_text).split())[:12000]
    if not request_text:
        raise ValueError("A job request is required.")
    title = " ".join(str(title or request_text).split())[:120] or "Background task"
    now, job_id = utc_now(), uuid.uuid4().hex
    with _connect(path) as conn:
        conn.execute("""INSERT INTO jobs
            (id,title,request,status,steps_json,result,error,attempts,gemini_requests,created,updated,heartbeat)
            VALUES (?,?,?,'queued','[]','','',0,0,?,?,NULL)""",
                     (job_id, title, request_text, now, now))
    return get_job(job_id, path)


def get_job(job_id, path=None):
    with _connect(path) as conn:
        row = conn.execute("SELECT * FROM jobs WHERE id=?", (str(job_id),)).fetchone()
    return _decode(row)


def list_jobs(limit=100, path=None):
    with _connect(path) as conn:
        rows = conn.execute("SELECT * FROM jobs ORDER BY created DESC LIMIT ?",
                            (max(1, min(int(limit), 500)),)).fetchall()
    return [_decode(row) for row in rows]


def _dump_steps(steps):
    return json.dumps(steps if isinstance(steps, list) else [], ensure_ascii=False, separators=(",", ":"))


def update_job(job_id, path=None, **fields):
    unknown = set(fields) - JOB_FIELDS
    if unknown:
        raise ValueError("Unsupported job fields: " + ", ".join(sorted(unknown)))
    if "status" in fields and fields["status"] not in STATUSES:
        raise ValueError("Invalid job status.")
    if "steps_json" in fields and not isinstance(fields["steps_json"], str):
        fields["steps_json"] = _dump_steps(fields["steps_json"])
    fields.setdefault("updated", utc_now())
    assignments = ",".join(f"{name}=?" for name in fields)
    with _connect(path) as conn:
        cur = conn.execute(f"UPDATE jobs SET {assignments} WHERE id=?",
                           (*fields.values(), str(job_id)))
        if not cur.rowcount:
            raise JobNotFound(str(job_id))
    return get_job(job_id, path)


def save_progress(job_id, steps, result, path=None):
    """Persist step state and the partial result only while this worker owns a running job."""
    now = utc_now()
    with _connect(path) as conn:
        cur = conn.execute("""UPDATE jobs SET steps_json=?,result=?,updated=?,heartbeat=?
            WHERE id=? AND status='running'""",
                           (_dump_steps(steps), result, now, now, str(job_id)))
        if not cur.rowcount:
            job = conn.execute("SELECT status FROM jobs WHERE id=?", (str(job_id),)).fetchone()
            if job is None:
                raise JobNotFound(str(job_id))
            if job["status"] == "cancelled":
                raise JobCancelled(str(job_id))
            raise RuntimeError(f"Job {job_id} is no longer running.")
    return get_job(job_id, path)


def heartbeat(job_id, path=None):
    now = utc_now()
    with _connect(path) as conn:
        conn.execute("UPDATE jobs SET heartbeat=?,updated=? WHERE id=? AND status='running'",
                     (now, now, str(job_id)))


def assert_running(job_id, path=None):
    job = get_job(job_id, path)
    if job is None:
        raise JobNotFound(str(job_id))
    if job["status"] == "cancelled":
        raise JobCancelled("Job was cancelled by the user.")
    if job["status"] != "running":
        raise RuntimeError(f"Job is {job['status']} and cannot continue.")
    return job


def record_gemini_request(job_id, path=None):
    now = utc_now()
    with _connect(path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT status,gemini_requests FROM jobs WHERE id=?", (str(job_id),)).fetchone()
        if row is None:
            conn.rollback()
            raise JobNotFound(str(job_id))
        if row["status"] not in {"running", "cancelled"}:
            conn.rollback()
            raise RuntimeError(f"Job is {row['status']} and cannot continue.")
        if row["gemini_requests"] >= MAX_GEMINI_REQUESTS:
            conn.rollback()
            raise JobRequestLimit(f"This job reached its limit of {MAX_GEMINI_REQUESTS} Gemini requests.")
        conn.execute("UPDATE jobs SET gemini_requests=gemini_requests+1,updated=? WHERE id=?",
                     (now, str(job_id)))
        conn.commit()


def ensure_request_available(job_id, path=None):
    job = assert_running(job_id, path)
    if job["gemini_requests"] >= MAX_GEMINI_REQUESTS:
        raise JobRequestLimit(
            f"This job reached its limit of {MAX_GEMINI_REQUESTS} Gemini requests. "
            "Start a new job with a narrower request to continue.")


def claim_next(path=None):
    """Atomically claim the oldest queued job whose retry delay has elapsed."""
    import time
    now, stamp = time.time(), utc_now()
    with _connect(path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("""SELECT j.id FROM jobs j LEFT JOIN job_schedule s ON s.job_id=j.id
            WHERE j.status='queued' AND COALESCE(s.available_at,0)<=?
            ORDER BY j.created LIMIT 1""", (now,)).fetchone()
        if row is None:
            conn.commit()
            return None
        job_id = row["id"]
        conn.execute("UPDATE jobs SET status='running',attempts=attempts+1,updated=?,heartbeat=? WHERE id=?",
                     (stamp, stamp, job_id))
        conn.execute("DELETE FROM job_schedule WHERE job_id=?", (job_id,))
        conn.commit()
    return get_job(job_id, path)


def recover_running(path=None):
    """Requeue work left running by a process restart, keeping completed step results."""
    now = utc_now()
    recovered = 0
    with _connect(path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        rows = conn.execute("SELECT id,steps_json FROM jobs WHERE status='running'").fetchall()
        for row in rows:
            try:
                steps = json.loads(row["steps_json"] or "[]")
            except ValueError:
                steps = []
            for step in steps:
                if step.get("status") == "running":
                    step["status"] = "pending"
            conn.execute("""UPDATE jobs SET status='queued',steps_json=?,error=?,updated=?,heartbeat=NULL
                WHERE id=?""", (_dump_steps(steps), "Recovered after worker restart; resuming saved steps.", now, row["id"]))
            conn.execute("DELETE FROM job_schedule WHERE job_id=?", (row["id"],))
            recovered += 1
        conn.commit()
    return recovered


def requeue_stalled(stale_seconds=60, path=None):
    """Requeue jobs whose heartbeat has been absent for at least the stall window."""
    from datetime import timedelta
    cutoff = (datetime.now(timezone.utc) - timedelta(seconds=stale_seconds)).isoformat(timespec="seconds")
    now, recovered = utc_now(), 0
    with _connect(path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        rows = conn.execute("SELECT id,steps_json FROM jobs WHERE status='running' AND (heartbeat IS NULL OR heartbeat<?)",
                            (cutoff,)).fetchall()
        for row in rows:
            try:
                steps = json.loads(row["steps_json"] or "[]")
            except ValueError:
                steps = []
            for step in steps:
                if step.get("status") == "running":
                    step["status"] = "pending"
            conn.execute("UPDATE jobs SET status='queued',steps_json=?,error=?,updated=?,heartbeat=NULL WHERE id=?",
                         (_dump_steps(steps), "Worker heartbeat stalled for over 60 seconds; resuming saved steps.", now, row["id"]))
            recovered += 1
        conn.commit()
    return recovered


def schedule_retry(job_id, error, delay_seconds, path=None):
    """Queue a retry after a durable backoff delay. Returns the job's current attempt count."""
    import time
    now = utc_now()
    with _connect(path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT attempts,steps_json,status FROM jobs WHERE id=?", (str(job_id),)).fetchone()
        if row is None:
            conn.rollback()
            raise JobNotFound(str(job_id))
        if row["status"] == "cancelled":
            conn.rollback()
            return row["attempts"]
        try:
            steps = json.loads(row["steps_json"] or "[]")
        except ValueError:
            steps = []
        for step in steps:
            if step.get("status") == "running":
                step["status"] = "pending"
        conn.execute("""UPDATE jobs SET status='queued',steps_json=?,error=?,updated=?,heartbeat=NULL
            WHERE id=? AND status='running'""", (_dump_steps(steps), str(error)[:2000], now, str(job_id)))
        conn.execute("INSERT OR REPLACE INTO job_schedule(job_id,available_at) VALUES(?,?)",
                     (str(job_id), time.time() + max(0, delay_seconds)))
        conn.commit()
        return row["attempts"]


def finish(job_id, status, result, error="", path=None):
    if status not in {"done", "failed", "needs_you", "cancelled"}:
        raise ValueError("Invalid terminal job status.")
    now = utc_now()
    with _connect(path) as conn:
        cur = conn.execute("""UPDATE jobs SET status=?,result=?,error=?,updated=?,heartbeat=NULL
            WHERE id=? AND status='running'""",
                           (status, str(result or "")[:100000], str(error or "")[:4000], now, str(job_id)))
        if not cur.rowcount:
            job = conn.execute("SELECT status FROM jobs WHERE id=?", (str(job_id),)).fetchone()
            if job is None:
                raise JobNotFound(str(job_id))
            if job["status"] == "cancelled":
                return get_job(job_id, path)
            raise RuntimeError(f"Job {job_id} is no longer running.")
        conn.execute("DELETE FROM job_schedule WHERE job_id=?", (str(job_id),))
    return get_job(job_id, path)


def retry(job_id, path=None):
    now = utc_now()
    with _connect(path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT status,steps_json,gemini_requests FROM jobs WHERE id=?", (str(job_id),)).fetchone()
        if row is None:
            conn.rollback()
            raise JobNotFound(str(job_id))
        if row["status"] not in {"failed", "needs_you"}:
            conn.rollback()
            raise ValueError("Only failed or needs-you jobs can be retried.")
        if row["gemini_requests"] >= MAX_GEMINI_REQUESTS:
            conn.rollback()
            raise ValueError(f"This job reached its limit of {MAX_GEMINI_REQUESTS} Gemini requests.")
        try:
            steps = json.loads(row["steps_json"] or "[]")
        except ValueError:
            steps = []
        for step in steps:
            if row["status"] == "needs_you" or step.get("status") in {"running", "failed"}:
                step["status"] = "pending"
        result = "" if row["status"] == "needs_you" else None
        conn.execute("""UPDATE jobs SET status='queued',steps_json=?,result=COALESCE(?,result),error='',attempts=0,updated=?,heartbeat=NULL
            WHERE id=?""", (_dump_steps(steps), result, now, str(job_id)))
        conn.execute("DELETE FROM job_schedule WHERE job_id=?", (str(job_id),))
        conn.commit()
    return get_job(job_id, path)


def cancel(job_id, path=None):
    now = utc_now()
    with _connect(path) as conn:
        cur = conn.execute("""UPDATE jobs SET status='cancelled',error='Cancelled by you.',updated=?,heartbeat=NULL
            WHERE id=? AND status IN ('queued','running')""", (now, str(job_id)))
        if not cur.rowcount:
            row = conn.execute("SELECT status FROM jobs WHERE id=?", (str(job_id),)).fetchone()
            if row is None:
                raise JobNotFound(str(job_id))
            raise ValueError(f"This job is already {row['status']}.")
        conn.execute("DELETE FROM job_schedule WHERE job_id=?", (str(job_id),))
    return get_job(job_id, path)
