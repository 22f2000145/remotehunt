"""Storage: SQLite file locally, Postgres when DATABASE_URL is set (on Vercel).

SQL is written once with `?` placeholders and syntax both engines accept
(ON CONFLICT ... DO NOTHING/UPDATE, RETURNING); the adapter swaps `?` for `%s` on Postgres.
"""
import json
import os
import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path

from .filters import normalize

DB_PATH = Path(__file__).resolve().parent.parent / "data" / "remotehunt.db"


def _pg_url():
    return os.environ.get("DATABASE_URL") or os.environ.get("POSTGRES_URL") or ""


SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
  id TEXT PRIMARY KEY,
  source TEXT, company TEXT, title TEXT, location TEXT, loc_tags TEXT,
  remote INTEGER, url TEXT, apply_url TEXT,
  posted_at TEXT, first_seen TEXT,
  description TEXT, salary_min REAL, salary_max REAL, salary_text TEXT,
  job_type TEXT, tags TEXT,
  score INTEGER, score_reasons TEXT, llm_scored INTEGER DEFAULT 0,
  status TEXT DEFAULT 'new', note TEXT DEFAULT '', logo TEXT DEFAULT ''
);
CREATE INDEX IF NOT EXISTS jobs_posted ON jobs(posted_at);
CREATE TABLE IF NOT EXISTS presets (
  id {serial},
  name TEXT NOT NULL, filters TEXT NOT NULL,
  webhook_url TEXT DEFAULT '', notify INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS notified (
  preset_id INTEGER, job_id TEXT, at TEXT, PRIMARY KEY (preset_id, job_id)
);
CREATE TABLE IF NOT EXISTS meta (k TEXT PRIMARY KEY, v TEXT)
"""


class _PG:
    """One shared Postgres connection per process (serverless instances are short-lived)."""
    conn = None
    lock = threading.Lock()


class _Cursor:
    def __init__(self, cur):
        self.cur = cur

    def fetchone(self):
        r = self.cur.fetchone()
        return dict(r) if r is not None else None

    def fetchall(self):
        return [dict(r) for r in self.cur.fetchall()]

    def __iter__(self):
        return iter(self.fetchall())


class _Conn:
    def __init__(self, raw, pg):
        self.raw, self.pg = raw, pg

    def _sql(self, q):
        return q.replace("?", "%s") if self.pg else q

    def execute(self, q, args=()):
        cur = self.raw.cursor()
        cur.execute(self._sql(q), tuple(args))
        return _Cursor(cur)

    def executemany(self, q, rows):
        rows = list(rows)
        if rows:
            self.raw.cursor().executemany(self._sql(q), rows)


@contextmanager
def conn():
    url = _pg_url()
    if url:
        import psycopg
        from psycopg.rows import dict_row
        with _PG.lock:
            if _PG.conn is None or _PG.conn.closed:
                _PG.conn = psycopg.connect(url, row_factory=dict_row, connect_timeout=15)
            c = _PG.conn
            try:
                yield _Conn(c, True)
                c.commit()
            except Exception:
                try:
                    c.rollback()
                except Exception:
                    _PG.conn = None
                raise
        return
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(DB_PATH, timeout=30)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA journal_mode=WAL")
    try:
        yield _Conn(c, False)
        c.commit()
    finally:
        c.close()


def init(default_preset=None):
    serial = "SERIAL PRIMARY KEY" if _pg_url() else "INTEGER PRIMARY KEY AUTOINCREMENT"
    with conn() as c:
        for stmt in SCHEMA.format(serial=serial).split(";"):
            if stmt.strip():
                c.execute(stmt)
        # upgrade databases created before a column existed
        cols = {"logo": "TEXT DEFAULT ''"}
        for col, typ in cols.items():
            try:
                c.execute(f"SELECT {col} FROM jobs LIMIT 1")
            except Exception:
                if c.pg:
                    c.raw.rollback()
                c.execute(f"ALTER TABLE jobs ADD COLUMN {col} {typ}")
        # config.yaml is the source of truth for its filters: create or update each by name
        if isinstance(default_preset, dict):
            default_preset = [default_preset]
        existing = {r["name"]: r["id"] for r in c.execute("SELECT id, name FROM presets").fetchall()}
        for i, pr in enumerate(p for p in (default_preset or []) if p):
            vals = (pr["name"], json.dumps(pr["filters"]), int(pr.get("notify", True)))
            if pr["name"] in existing:
                c.execute("UPDATE presets SET name=?, filters=?, notify=? WHERE id=?", (*vals, existing[pr["name"]]))
            elif i == 0 and existing:
                # first filter renamed in config: update the oldest filter rather than adding one
                first = c.execute("SELECT id FROM presets ORDER BY id LIMIT 1").fetchone()
                c.execute("UPDATE presets SET name=?, filters=?, notify=? WHERE id=?", (*vals, first["id"]))
            else:
                c.execute("INSERT INTO presets(name, filters, notify) VALUES (?,?,?)", vals)


def row_to_job(r):
    j = dict(r)
    j["loc_tags"] = (j.get("loc_tags") or "").split(",") if j.get("loc_tags") else []
    j["tags"] = json.loads(j["tags"]) if j.get("tags") else []
    j["score_reasons"] = json.loads(j["score_reasons"]) if j.get("score_reasons") else {}
    return j


def _in_chunks(c, q_prefix, ids, extra_args=()):
    """Run `q_prefix IN (...)` in chunks; returns all rows."""
    out = []
    ids = list(ids)
    for i in range(0, len(ids), 500):
        chunk = ids[i:i + 500]
        out += c.execute(f"{q_prefix} IN ({','.join('?' * len(chunk))})", (*extra_args, *chunk)).fetchall()
    return out


def existing_ids(ids):
    with conn() as c:
        return {r["id"] for r in _in_chunks(c, "SELECT id FROM jobs WHERE id", ids)}


def recent_title_keys(min_posted_iso):
    with conn() as c:
        return c.execute("SELECT company, title FROM jobs WHERE posted_at >= ?", (min_posted_iso,)).fetchall()


def insert_jobs(jobs, first_seen):
    with conn() as c:
        c.executemany("""INSERT INTO jobs
          (id, source, company, title, location, loc_tags, remote, url, apply_url, posted_at,
           first_seen, description, salary_min, salary_max, salary_text, job_type, tags,
           score, score_reasons, llm_scored, logo)
          VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT (id) DO NOTHING""",
          [(j["id"], j["source"], j["company"], j["title"], j["location"], ",".join(j["loc_tags"]),
            int(bool(j["remote"])), j["url"], j["apply_url"], j["posted_at"] or first_seen,
            first_seen, (j["description"] or "").replace("\x00", ""), j["salary_min"],
            j["salary_max"], j["salary_text"], j["job_type"],
            json.dumps([t for t in j["tags"] if t]), j.get("score"),
            json.dumps(j.get("score_reasons") or {}), int(j.get("llm_scored", 0)), j.get("logo") or "")
           for j in jobs])


def update_score(job_id, score, reasons, llm):
    with conn() as c:
        c.execute("UPDATE jobs SET score=?, score_reasons=?, llm_scored=? WHERE id=?",
                  (score, json.dumps(reasons), int(llm), job_id))


def get_job(job_id):
    with conn() as c:
        r = c.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
    return row_to_job(r) if r else None


def jobs_since(min_posted_iso, status=None):
    q, args = "SELECT * FROM jobs WHERE posted_at >= ?", [min_posted_iso]
    if status and status != "all":
        q += " AND status = ?"
        args.append(status)
    q += " ORDER BY posted_at DESC"
    with conn() as c:
        return [row_to_job(r) for r in c.execute(q, args).fetchall()]


def set_status(job_id, status):
    with conn() as c:
        c.execute("UPDATE jobs SET status=? WHERE id=?", (status, job_id))


def presets():
    with conn() as c:
        rows = c.execute("SELECT * FROM presets ORDER BY id").fetchall()
    return [dict(r, filters=normalize(json.loads(r["filters"]))) for r in rows]


def get_preset(pid):
    with conn() as c:
        r = c.execute("SELECT * FROM presets WHERE id=?", (pid,)).fetchone()
    return dict(r, filters=normalize(json.loads(r["filters"]))) if r else None


def save_preset(pid, name, filters, webhook_url, notify):
    with conn() as c:
        if pid:
            c.execute("UPDATE presets SET name=?, filters=?, webhook_url=?, notify=? WHERE id=?",
                      (name, json.dumps(filters), webhook_url, int(notify), pid))
            return pid
        r = c.execute("INSERT INTO presets(name, filters, webhook_url, notify) VALUES (?,?,?,?) RETURNING id",
                      (name, json.dumps(filters), webhook_url, int(notify))).fetchone()
        return r["id"]


def delete_preset(pid):
    with conn() as c:
        c.execute("DELETE FROM presets WHERE id=?", (pid,))
        c.execute("DELETE FROM notified WHERE preset_id=?", (pid,))


def notified_ids(pid, job_ids):
    with conn() as c:
        rows = _in_chunks(c, "SELECT job_id FROM notified WHERE preset_id=? AND job_id", job_ids, (pid,))
    return {r["job_id"] for r in rows}


def mark_notified(pid, job_ids, at):
    with conn() as c:
        c.executemany("INSERT INTO notified VALUES (?,?,?) ON CONFLICT (preset_id, job_id) DO NOTHING",
                      [(pid, j, at) for j in job_ids])


def set_meta(k, v):
    with conn() as c:
        c.execute("INSERT INTO meta VALUES (?,?) ON CONFLICT (k) DO UPDATE SET v = excluded.v",
                  (k, json.dumps(v)))


def get_meta(k, default=None):
    with conn() as c:
        r = c.execute("SELECT v FROM meta WHERE k=?", (k,)).fetchone()
    return json.loads(r["v"]) if r else default


def prune(before_iso):
    with conn() as c:
        c.execute("DELETE FROM jobs WHERE posted_at < ? AND status IN ('new','skipped')", (before_iso,))
        c.execute("DELETE FROM notified WHERE job_id NOT IN (SELECT id FROM jobs)")


def rescore_all(score_fn):
    """Re-run keyword scoring on stored jobs (AI-scored jobs keep their AI score)."""
    with conn() as c:
        rows = c.execute("SELECT * FROM jobs WHERE llm_scored = 0").fetchall()
        updates = []
        for r in rows:
            score, reasons = score_fn(row_to_job(r))
            updates.append((score, json.dumps(reasons), r["id"]))
        c.executemany("UPDATE jobs SET score=?, score_reasons=? WHERE id=?", updates)
    return len(updates)
