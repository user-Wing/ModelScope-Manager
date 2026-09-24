from __future__ import annotations

import sqlite3
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from modelscope_manager.database import initialize_database
from modelscope_manager.transfer_history import TransferHistoryStore
from modelscope_manager.main_transfer_history import TransferHistoryMixin
from modelscope_manager.transfer_history import TransferRecord


class TransferHistoryTests(unittest.TestCase):
    def test_deleted_private_repository_is_not_reconstructed_for_retry(self):
        record = TransferRecord(
            "id", "upload", r"C:\image.png", "images/image.png", False,
            "failed", 1, 2, "account", "dataset", "alice/deleted",
        )
        window = SimpleNamespace(
            account_services={"account": object()},
            account_repositories={"account": []},
        )
        self.assertIsNone(TransferHistoryMixin._history_repository(window, record))

    def test_history_search_matches_local_remote_repository_and_directory_child(self):
        record = TransferRecord(
            "id", "download", "models/weights/model.bin", r"D:\models\pack\model.bin",
            False, "network error", 1, 2, "account", "model", "alice/demo", "batch",
            "models/weights", r"D:\models\pack", True,
        )
        self.assertTrue(TransferHistoryMixin._transfer_history_matches(record, "localpath:model.bin repo:alice"))
        self.assertTrue(TransferHistoryMixin._transfer_history_matches(record, "root:weights result:失败"))
        self.assertFalse(TransferHistoryMixin._transfer_history_matches(record, "direction:上传"))

    def test_repository_and_directory_metadata_is_persisted(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "manager.sqlite3"
            initialize_database(path)
            store = TransferHistoryStore(path)
            store.add(
                "download", "folder/one.bin", r"C:\Downloads\folder\one.bin", True,
                "ok", 100, account_id="account", repo_type="dataset",
                repo_id="alice/demo", group_id="batch", root_source="folder",
                root_destination=r"C:\Downloads\folder", root_is_dir=True,
            )

            record = store.list()[0]
            self.assertEqual(record.repo_id, "alice/demo")
            self.assertEqual(record.group_id, "batch")
            self.assertEqual(record.root_source, "folder")
            self.assertTrue(record.root_is_dir)

    def test_existing_history_schema_is_migrated_without_data_loss(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "manager.sqlite3"
            connection = sqlite3.connect(path)
            connection.execute(
                "CREATE TABLE transfer_history (transfer_id TEXT PRIMARY KEY, direction TEXT, "
                "source TEXT, destination TEXT, success INTEGER, message TEXT, started_at INTEGER, completed_at INTEGER)"
            )
            connection.execute(
                "INSERT INTO transfer_history VALUES ('old', 'download', 'a.bin', 'a.bin', 1, '', 1, 2)"
            )
            connection.commit()
            connection.close()

            initialize_database(path)
            record = TransferHistoryStore(path).list()[0]
            self.assertEqual(record.transfer_id, "old")
            self.assertEqual(record.repo_id, "")


if __name__ == "__main__":
    unittest.main()
