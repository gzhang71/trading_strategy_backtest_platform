from __future__ import annotations

import json
import sqlite3
import uuid
from datetime import UTC, datetime
from pathlib import Path


class ExperimentStore:
    """Small reproducible run registry backed by SQLite."""

    def __init__(self, path: str | Path = "experiments.db"):
        self.path = str(path)
        self._init()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path)
        connection.row_factory = sqlite3.Row
        return connection

    def _init(self) -> None:
        with self._connect() as connection:
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS experiment_runs (
                    id TEXT PRIMARY KEY,
                    created_at TEXT NOT NULL,
                    name TEXT NOT NULL,
                    config_json TEXT NOT NULL,
                    metrics_json TEXT NOT NULL,
                    report_path TEXT,
                    status TEXT NOT NULL
                )
                """
            )

    def save(
        self,
        name: str,
        config: dict,
        metrics: dict,
        report_path: str | None = None,
        status: str = "completed",
    ) -> str:
        run_id = str(uuid.uuid4())
        with self._connect() as connection:
            connection.execute(
                """
                INSERT INTO experiment_runs
                (id, created_at, name, config_json, metrics_json, report_path, status)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run_id,
                    datetime.now(UTC).isoformat(),
                    name,
                    json.dumps(config, sort_keys=True, default=str),
                    json.dumps(metrics, sort_keys=True, default=str),
                    report_path,
                    status,
                ),
            )
        return run_id

    def list_runs(self, limit: int = 100) -> list[dict]:
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT * FROM experiment_runs
                ORDER BY created_at DESC LIMIT ?
                """,
                (limit,),
            ).fetchall()
        return [
            {
                **dict(row),
                "config": json.loads(row["config_json"]),
                "metrics": json.loads(row["metrics_json"]),
            }
            for row in rows
        ]
