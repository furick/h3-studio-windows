"""Local project snapshots, versioned takes and stage telemetry."""
from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def encode(value) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


class History:
    def __init__(self, db: Path, projects: Path):
        self.db = db
        self.projects = projects

    @contextmanager
    def connect(self):
        connection = sqlite3.connect(self.db, timeout=10)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys=ON")
        try:
            with connection:
                yield connection
        finally:
            connection.close()

    def initialize(self):
        with self.connect() as db:
            db.executescript("""
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS projects (
                    id TEXT PRIMARY KEY, updated TEXT NOT NULL, snapshot TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS shots (
                    project TEXT NOT NULL REFERENCES projects(id), shot INTEGER NOT NULL,
                    route TEXT, status TEXT NOT NULL, snapshot TEXT NOT NULL,
                    PRIMARY KEY(project, shot)
                );
                CREATE TABLE IF NOT EXISTS takes (
                    id TEXT PRIMARY KEY, project TEXT NOT NULL, shot INTEGER NOT NULL,
                    status TEXT NOT NULL, snapshot TEXT NOT NULL,
                    FOREIGN KEY(project, shot) REFERENCES shots(project, shot)
                );
                CREATE TABLE IF NOT EXISTS spans (
                    id TEXT PRIMARY KEY, project TEXT NOT NULL REFERENCES projects(id),
                    shot INTEGER, take TEXT, stage TEXT NOT NULL, started TEXT NOT NULL,
                    finished TEXT, seconds REAL, error TEXT
                );
                CREATE INDEX IF NOT EXISTS spans_project ON spans(project, started);
                CREATE TABLE IF NOT EXISTS samples (
                    span TEXT NOT NULL REFERENCES spans(id),
                    elapsed REAL NOT NULL, snapshot TEXT NOT NULL,
                    PRIMARY KEY(span, elapsed)
                );
            """)
            db.execute("UPDATE spans SET finished=?, error=? WHERE finished IS NULL",
                       (utc_now(), "工作台进程已中断，耗时不完整"))
        for file in self.projects.glob("*/project.json"):
            try:
                project = json.loads(file.read_text(encoding="utf-8-sig"))
                if project["id"] != file.parent.name or self.get(project["id"]):
                    continue
                project["legacy"] = True
                for clip in project["clips"]:
                    clip.setdefault("route", "first_last")
                    if clip.get("file"):
                        take = {key: clip[key] for key in ("file", "prompt", "seed", "info") if key in clip}
                        take.update(id=f"{project['id']}-{clip['index']}-legacy", status="done", legacy=True)
                        clip["takes"] = [take]
                        clip["selected_take"] = take["id"]
                self.save(project)
            except (OSError, ValueError, KeyError):
                continue

    def save(self, project: dict):
        project["updated"] = utc_now()
        with self.connect() as db:
            db.execute("INSERT INTO projects VALUES (?,?,?) ON CONFLICT(id) DO UPDATE "
                       "SET updated=excluded.updated,snapshot=excluded.snapshot",
                       (project["id"], project["updated"], encode(project)))
            if project.get("project_type") == "agent":
                valid_indices = {clip["index"] for clip in project.get("clips", [])}
                existing_shots = [row[0] for row in db.execute("SELECT shot FROM shots WHERE project=?", (project["id"],))]
                for stale_shot in existing_shots:
                    if stale_shot not in valid_indices:
                        db.execute("DELETE FROM takes WHERE project=? AND shot=?", (project["id"], stale_shot))
                        db.execute("DELETE FROM shots WHERE project=? AND shot=?", (project["id"], stale_shot))
            for clip in project["clips"]:
                db.execute("INSERT INTO shots VALUES (?,?,?,?,?) ON CONFLICT(project,shot) DO UPDATE "
                           "SET route=excluded.route,status=excluded.status,snapshot=excluded.snapshot",
                           (project["id"], clip["index"], clip.get("route"), clip["status"], encode(clip)))
                db.executemany("INSERT INTO takes VALUES (?,?,?,?,?) ON CONFLICT(id) DO UPDATE "
                               "SET status=excluded.status,snapshot=excluded.snapshot",
                               [(take["id"], project["id"], clip["index"], take["status"], encode(take))
                                for take in clip.get("takes", [])])

    def get(self, key: str):
        with self.connect() as db:
            row = db.execute("SELECT snapshot FROM projects WHERE id=?", (key,)).fetchone()
        return json.loads(row[0]) if row else None

    def projects_list(self):
        with self.connect() as db:
            return [json.loads(row[0]) for row in db.execute("SELECT snapshot FROM projects ORDER BY updated DESC")]

    def delete(self, key: str) -> bool:
        with self.connect() as db:
            db.execute("DELETE FROM samples WHERE span IN (SELECT id FROM spans WHERE project=?)", (key,))
            db.execute("DELETE FROM spans WHERE project=?", (key,))
            db.execute("DELETE FROM takes WHERE project=?", (key,))
            db.execute("DELETE FROM shots WHERE project=?", (key,))
            cur = db.execute("DELETE FROM projects WHERE id=?", (key,))
            return cur.rowcount > 0

    def begin(self, pid, span, shot, take, stage):
        with self.connect() as db:
            db.execute("INSERT INTO spans(id,project,shot,take,stage,started) VALUES (?,?,?,?,?,?)",
                       (span, pid, shot, take, stage, utc_now()))

    def sample(self, span, elapsed, sample):
        with self.connect() as db:
            db.execute("INSERT OR REPLACE INTO samples VALUES (?,?,?)", (span, elapsed, encode(sample)))

    def finish(self, span, seconds, error=None):
        with self.connect() as db:
            db.execute("UPDATE spans SET finished=?,seconds=?,error=? WHERE id=?",
                       (utc_now(), seconds, error, span))

    def timeline(self, project, raw=False):
        with self.connect() as db:
            spans = [dict(row) for row in db.execute(
                "SELECT * FROM spans WHERE project=? ORDER BY started", (project,))]
            samples = db.execute("SELECT s.span,s.elapsed,s.snapshot FROM samples s JOIN spans p ON p.id=s.span "
                                 "WHERE p.project=? ORDER BY s.elapsed", (project,))
            indexed = {}
            for row in samples:
                indexed.setdefault(row[0], []).append(dict(json.loads(row[2]), elapsed=row[1]))
        for span in spans:
            values = indexed.get(span["id"], [])
            span["samples_count"] = len(values)
            span["baseline"] = values[0] if values else None
            for key in ("vram_mib", "ram_mib", "gpu_percent", "gpu_c"):
                span["peak_" + key] = max((v[key] for v in values if v.get(key) is not None), default=None)
            if raw:
                span["samples"] = values
        return spans
