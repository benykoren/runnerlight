"""Job history and alerts in one SQLite file on this machine."""
import os
import sqlite3
import threading
import time

SCHEMA = 2
OPEN = ("pending", "running")

_TABLES = """
CREATE TABLE IF NOT EXISTS jobs (
  project_id INTEGER NOT NULL, job_id INTEGER NOT NULL,
  project TEXT NOT NULL, name TEXT NOT NULL, stage TEXT NOT NULL, ref TEXT NOT NULL,
  status TEXT NOT NULL, tags TEXT NOT NULL, runner TEXT NOT NULL, reason TEXT NOT NULL, url TEXT NOT NULL,
  waiting_since REAL, started_at REAL, finished_at REAL, waited REAL, ran REAL, updated_at REAL NOT NULL, note TEXT,
  PRIMARY KEY (project_id, job_id));
CREATE INDEX IF NOT EXISTS jobs_status ON jobs (status);
CREATE INDEX IF NOT EXISTS jobs_finished ON jobs (finished_at);
CREATE TABLE IF NOT EXISTS use (
  hour INTEGER PRIMARY KEY, seconds REAL NOT NULL, places REAL NOT NULL, busy REAL NOT NULL, machines REAL NOT NULL);
CREATE TABLE IF NOT EXISTS facts (name TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS alerts (
  id INTEGER PRIMARY KEY, key TEXT NOT NULL, kind TEXT NOT NULL, text TEXT NOT NULL, url TEXT NOT NULL,
  opened_at REAL NOT NULL, closed_at REAL, told_open INTEGER NOT NULL DEFAULT 0, told_close INTEGER NOT NULL DEFAULT 0);
CREATE UNIQUE INDEX IF NOT EXISTS alerts_open ON alerts (key) WHERE closed_at IS NULL;
"""

_COLUMNS = ("project_id", "job_id", "project", "name", "stage", "ref", "status", "tags", "runner", "reason",
            "url", "waiting_since", "started_at", "finished_at", "waited", "ran", "updated_at", "note")


class Store:
    def __init__(self, folder):
        os.makedirs(folder, exist_ok=True)
        self.path = os.path.join(folder, "history.db")
        self._lock = threading.RLock()
        self._db = self._connect()
        version = self._db.execute("PRAGMA user_version").fetchone()[0]
        if version > SCHEMA:
            # An older Runnerlight after a rollback. The newer history is set aside, never deleted.
            self._db.close()
            aside = "%s.newer-%d" % (self.path, int(time.time()))
            for end in ("", "-wal", "-shm"):
                if os.path.exists(self.path + end):
                    os.replace(self.path + end, aside + end)
            self._db = self._connect()
        with self._db:
            self._db.executescript(_TABLES)
            if version == 1:
                self._db.execute("ALTER TABLE jobs ADD COLUMN note TEXT")
            self._db.execute("PRAGMA user_version = %d" % SCHEMA)

    def _connect(self):
        db = sqlite3.connect(self.path, check_same_thread=False, timeout=15)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA journal_mode = WAL")
        return db

    def close(self):
        with self._lock:
            self._db.close()

    def _rows(self, sql, args=()):
        with self._lock:
            return [dict(row) for row in self._db.execute(sql, args)]

    def save_jobs(self, jobs):
        sql = "INSERT INTO jobs (%s) VALUES (%s) ON CONFLICT (project_id, job_id) DO UPDATE SET %s" % (
            ", ".join(_COLUMNS), ", ".join("?" * len(_COLUMNS)),
            # A note of None means "nothing new": what Kubernetes said earlier stays.
            ", ".join("%s = excluded.%s" % (c, c) for c in _COLUMNS[2:-1]) + ", note = COALESCE(excluded.note, note)")
        with self._lock, self._db:
            self._db.executemany(sql, [[job[c] for c in _COLUMNS] for job in jobs])

    def drop_job(self, project_id, job_id):
        with self._lock, self._db:
            self._db.execute("DELETE FROM jobs WHERE project_id = ? AND job_id = ?", (project_id, job_id))

    def job(self, project_id, job_id):
        rows = self._rows("SELECT * FROM jobs WHERE project_id = ? AND job_id = ?", (project_id, job_id))
        return rows[0] if rows else None

    def open_jobs(self):
        return self._rows("SELECT * FROM jobs WHERE status IN (?, ?) "
                          "ORDER BY status, COALESCE(started_at, waiting_since)", OPEN)

    def failed_since(self, since, limit=50):
        return self._rows("SELECT * FROM jobs WHERE status = 'failed' AND finished_at >= ? "
                          "ORDER BY finished_at DESC LIMIT ?", (since, limit))

    def totals(self, since, until=float("inf"), machinery=()):
        marks = ", ".join("?" * len(machinery)) or "NULL"
        row = self._rows("SELECT COUNT(*) AS jobs, COALESCE(SUM(status = 'failed'), 0) AS failed, "
                         "COALESCE(SUM(status = 'failed' AND reason IN (%s)), 0) AS machinery, "
                         "COALESCE(SUM(waited), 0) AS waited, COALESCE(SUM(ran), 0) AS ran "
                         "FROM jobs WHERE finished_at >= ? AND finished_at < ?" % marks,
                         tuple(machinery) + (since, until))[0]
        waits = [r["waited"] for r in self._rows(
            "SELECT waited FROM jobs WHERE finished_at >= ? AND finished_at < ? AND waited IS NOT NULL "
            "ORDER BY waited", (since, until))]
        row["wait_median"] = waits[(len(waits) - 1) // 2] if waits else None
        row["wait_p95"] = waits[max(0, -(-len(waits) * 95 // 100) - 1)] if waits else None
        return row

    def projects(self, since, until=float("inf"), limit=20):
        return self._rows("SELECT project_id, project, COUNT(*) AS jobs, SUM(status = 'failed') AS failed, "
                          "COALESCE(SUM(ran), 0) AS ran, AVG(waited) AS waited, COALESCE(SUM(waited), 0) AS waited_all "
                          "FROM jobs WHERE finished_at >= ? AND finished_at < ? "
                          "GROUP BY project_id ORDER BY ran DESC LIMIT ?", (since, until, limit))

    def ran_by_project(self, since, runners=()):
        """{project number: seconds its jobs ran}, on the named runners or on all."""
        where = " AND runner IN (%s)" % ", ".join("?" * len(runners)) if runners else ""
        return {r["project_id"]: r["ran"] for r in self._rows(
            "SELECT project_id, SUM(ran) AS ran FROM jobs WHERE finished_at >= ? AND ran IS NOT NULL%s GROUP BY project_id" % where,
            (since,) + tuple(runners))}

    def add_use(self, now, seconds, places, busy, machines):
        """For so many seconds the runners had this many places, busy places and cloud machines."""
        with self._lock, self._db:
            self._db.execute("INSERT INTO use VALUES (?, ?, ?, ?, ?) ON CONFLICT (hour) DO UPDATE SET seconds = seconds + excluded.seconds, "
                             "places = places + excluded.places, busy = busy + excluded.busy, machines = machines + excluded.machines",
                             (int(now // 3600), seconds, places * seconds, busy * seconds, machines * seconds))

    def use_since(self, since):
        return self._rows("SELECT COALESCE(SUM(seconds), 0) AS seconds, COALESCE(SUM(places), 0) AS places, COALESCE(SUM(busy), 0) AS busy, "
                          "COALESCE(SUM(machines), 0) AS machines FROM use WHERE hour >= ?", (int(since // 3600) + 1,))[0]

    def use_by_hour(self, first):
        return self._rows("SELECT * FROM use WHERE hour >= ?", (first,))

    def ran_since(self, since, now, runners=()):
        """(started_at, seconds) of the jobs that ran after a moment, with those that still run."""
        where = " AND runner IN (%s)" % ", ".join("?" * len(runners)) if runners else ""
        with self._lock:
            return [tuple(r) for r in self._db.execute(
                "SELECT started_at, COALESCE(ran, ? - started_at) FROM jobs WHERE started_at IS NOT NULL "
                "AND (finished_at >= ? OR status = 'running')%s" % where, (now, since) + tuple(runners))]

    def finished(self, since):
        """(started_at, waited, ran) of the jobs that ran, for playing them again."""
        with self._lock:
            return [tuple(r) for r in self._db.execute(
                "SELECT started_at, waited, ran FROM jobs WHERE finished_at >= ? AND started_at IS NOT NULL "
                "AND waited IS NOT NULL AND ran IS NOT NULL", (since,))]

    def oldest(self):
        return self._rows("SELECT MIN(finished_at) AS at FROM jobs")[0]["at"]

    def fact(self, name):
        rows = self._rows("SELECT value FROM facts WHERE name = ?", (name,))
        return rows[0]["value"] if rows else None

    def set_fact(self, name, value):
        with self._lock, self._db:
            self._db.execute("INSERT INTO facts VALUES (?, ?) ON CONFLICT (name) DO UPDATE SET value = excluded.value",
                             (name, str(value)))

    def open_alert(self, key, kind, text, url="", now=None):
        """Opens an alert once; while it stays open the same key does nothing."""
        with self._lock, self._db:
            self._db.execute("INSERT OR IGNORE INTO alerts (key, kind, text, url, opened_at) VALUES (?, ?, ?, ?, ?)",
                             (key, kind, text, url, now or time.time()))

    def close_alert(self, key, now=None):
        with self._lock, self._db:
            self._db.execute("UPDATE alerts SET closed_at = ? WHERE key = ? AND closed_at IS NULL",
                             (now or time.time(), key))

    def alert_known(self, key):
        return bool(self._rows("SELECT 1 FROM alerts WHERE key = ?", (key,)))

    def alerts_open(self):
        return self._rows("SELECT * FROM alerts WHERE closed_at IS NULL ORDER BY opened_at DESC")

    def alerts_untold(self):
        return self._rows("SELECT * FROM alerts WHERE told_open = 0 OR (closed_at IS NOT NULL AND told_close = 0) "
                          "ORDER BY id LIMIT 100")

    def mark_told(self, alert_id, closed):
        with self._lock, self._db:
            self._db.execute("UPDATE alerts SET told_open = 1, told_close = MAX(told_close, ?) WHERE id = ?",
                             (1 if closed else 0, alert_id))

    def forget_before(self, moment):
        with self._lock, self._db:
            self._db.execute("DELETE FROM jobs WHERE status NOT IN (?, ?) AND "
                             "COALESCE(finished_at, updated_at) < ?", OPEN + (moment,))
            self._db.execute("DELETE FROM alerts WHERE closed_at < ?", (moment,))
            self._db.execute("DELETE FROM use WHERE hour < ?", (int(moment // 3600),))
