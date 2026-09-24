from __future__ import annotations

import sqlite3
import time
import uuid
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class TransferRecord:
    transfer_id: str
    direction: str
    source: str
    destination: str
    success: bool
    message: str
    started_at: int
    completed_at: int
    account_id: str = ""
    repo_type: str = ""
    repo_id: str = ""
    group_id: str = ""
    root_source: str = ""
    root_destination: str = ""
    root_is_dir: bool = False

    @property
    def duration(self) -> int:
        return max(0, self.completed_at - self.started_at)


class TransferHistoryStore:
    def __init__(self, database: Path):
        self.database = database

    def add(
        self, direction: str, source: str, destination: str, success: bool,
        message: str = "", started_at: float | None = None, *,
        account_id: str = "", repo_type: str = "", repo_id: str = "",
        group_id: str = "", root_source: str = "", root_destination: str = "",
        root_is_dir: bool = False,
    ) -> None:
        completed = int(time.time())
        started = int(started_at or completed)
        connection = sqlite3.connect(self.database)
        try:
            connection.execute(
                """INSERT INTO transfer_history
                   (transfer_id, direction, source, destination, success, message, started_at, completed_at,
                    account_id, repo_type, repo_id, group_id, root_source, root_destination, root_is_dir)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    uuid.uuid4().hex, direction, source, destination, int(success), message,
                    started, completed, account_id, repo_type, repo_id, group_id,
                    root_source, root_destination, int(root_is_dir),
                ),
            )
            connection.commit()
        finally:
            connection.close()

    def list(self, limit: int = 5000) -> list[TransferRecord]:
        connection = sqlite3.connect(self.database)
        try:
            rows = connection.execute(
                """SELECT transfer_id, direction, source, destination, success, message, started_at, completed_at,
                          account_id, repo_type, repo_id, group_id, root_source, root_destination, root_is_dir
                   FROM transfer_history ORDER BY completed_at DESC LIMIT ?""", (max(1, limit),),
            ).fetchall()
        finally:
            connection.close()
        return [TransferRecord(
            row[0], row[1], row[2], row[3], bool(row[4]), row[5], row[6], row[7],
            row[8], row[9], row[10], row[11], row[12], row[13], bool(row[14]),
        ) for row in rows]
