"""Transfer-history filtering, tree rendering, locating, and retry actions."""

from __future__ import annotations

import time
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QProcess, Qt
from PySide6.QtWidgets import QMenu, QMessageBox, QTreeWidgetItem

from .app_helpers import PUBLIC_ACCOUNT_ID, format_eta
from .database import IndexedEntry, field_search_match
from .service import ModelScopeService, RemoteEntry, Repository
from .transfer_history import TransferRecord


class TransferHistoryMixin:
    def _refresh_transfer_history(self) -> None:
        if not hasattr(self, "transfer_history_tree"):
            return
        records = self.transfer_history_store.list()
        repo_filter = str(self.transfer_history_repo.currentData() or "")
        repositories = sorted({record.repo_id for record in records if record.repo_id}, key=str.casefold)
        self.transfer_history_repo.blockSignals(True)
        self.transfer_history_repo.clear()
        self.transfer_history_repo.addItem(self._t("全部仓库"), "")
        for repo_id in repositories:
            self.transfer_history_repo.addItem(repo_id, repo_id)
        selected_repo_index = self.transfer_history_repo.findData(repo_filter)
        self.transfer_history_repo.setCurrentIndex(max(0, selected_repo_index))
        self.transfer_history_repo.blockSignals(False)
        repo_filter = str(self.transfer_history_repo.currentData() or "")
        direction = str(self.transfer_history_direction.currentData() or "all")
        result = str(self.transfer_history_result.currentData() or "all")
        days = int(self.transfer_history_time.currentData() or 0)
        cutoff = int(time.time()) - days * 86400 if days else 0
        query = self.transfer_history_search.text().strip()
        filtered = [
            record for record in records
            if (direction == "all" or record.direction == direction)
            and (result == "all" or record.success == (result == "success"))
            and (not repo_filter or record.repo_id == repo_filter)
            and (not cutoff or record.completed_at >= cutoff)
        ]
        groups: dict[str, list[TransferRecord]] = {}
        for record in filtered:
            groups.setdefault(record.group_id or record.transfer_id, []).append(record)

        tree = self.transfer_history_tree
        tree.clear()
        shown_records = 0
        for group_records in groups.values():
            representative = group_records[0]
            matched = [record for record in group_records if self._transfer_history_matches(record, query)]
            if query and not matched:
                continue
            visible_records = group_records if not query else matched
            if representative.root_is_dir and representative.group_id:
                success = all(record.success for record in group_records)
                parent = QTreeWidgetItem([
                    self._t("上传" if representative.direction == "upload" else "下载"),
                    representative.root_source or representative.source,
                    representative.root_destination or representative.destination,
                    self._t("成功" if success else "失败"),
                    format_eta(max(record.completed_at for record in group_records) - min(record.started_at for record in group_records)),
                    datetime.fromtimestamp(max(record.completed_at for record in group_records)).strftime("%Y-%m-%d %H:%M:%S"),
                    self._tf("目录包含 {count} 条文件记录", count=len(group_records)),
                ])
                parent.setData(0, Qt.ItemDataRole.UserRole, representative)
                tree.addTopLevelItem(parent)
                for record in visible_records:
                    child = QTreeWidgetItem(self._transfer_history_values(record))
                    child.setData(0, Qt.ItemDataRole.UserRole, record)
                    parent.addChild(child)
                parent.setExpanded(bool(query))
                shown_records += len(visible_records)
            else:
                for record in visible_records:
                    item = QTreeWidgetItem(self._transfer_history_values(record))
                    item.setData(0, Qt.ItemDataRole.UserRole, record)
                    tree.addTopLevelItem(item)
                    shown_records += 1
        self.transfer_history_count.setText(
            self._tf("显示 {shown} / {total} 条记录", shown=shown_records, total=len(records))
        )

    def _transfer_history_values(self, record: TransferRecord) -> list[str]:
        return [
            self._t("上传" if record.direction == "upload" else "下载"),
            record.source, record.destination,
            self._t("成功" if record.success else "失败"),
            format_eta(record.duration),
            datetime.fromtimestamp(record.completed_at).strftime("%Y-%m-%d %H:%M:%S"),
            record.message,
        ]

    @staticmethod
    def _transfer_history_matches(record: TransferRecord, query: str) -> bool:
        local_path = record.source if record.direction == "upload" else record.destination
        remote_path = record.destination if record.direction == "upload" else record.source
        return field_search_match({
            "localpath": local_path,
            "remotepath": remote_path,
            "repo": record.repo_id,
            "direction": "upload 上传" if record.direction == "upload" else "download 下载",
            "result": "success 成功" if record.success else "failed 失败",
            "time": datetime.fromtimestamp(record.completed_at).strftime("%Y-%m-%d %H:%M:%S"),
            "message": record.message,
            "name": Path(record.source).name,
            "type": "folder" if record.root_is_dir else "file",
            "root": f"{record.root_source} {record.root_destination}",
        }, query)

    def _show_transfer_history_menu(self, position) -> None:
        item = self.transfer_history_tree.itemAt(position)
        record = item.data(0, Qt.ItemDataRole.UserRole) if item else None
        if not isinstance(record, TransferRecord):
            return
        menu = QMenu(self)
        locate_remote = menu.addAction(self._t("定位原始仓库"))
        locate_local = menu.addAction(self._t("定位本地文件"))
        retry = menu.addAction(self._t("重新下载" if record.direction == "download" else "重新加入上传队列"))
        chosen = menu.exec(self.transfer_history_tree.viewport().mapToGlobal(position))
        if chosen is locate_remote:
            self._locate_transfer_history_remote(record)
        elif chosen is locate_local:
            self._locate_transfer_history_local(record)
        elif chosen is retry:
            self._retry_transfer_history(record)

    def _history_repository(self, record: TransferRecord):
        if not record.repo_id or not record.repo_type:
            return None
        public = record.account_id == PUBLIC_ACCOUNT_ID
        service = ModelScopeService("", require_token=False) if public else self.account_services.get(record.account_id)
        if service is None:
            return None
        repo = next((
            candidate for candidate in self.account_repositories.get(record.account_id, [])
            if candidate.repo_type == record.repo_type and candidate.repo_id == record.repo_id
        ), None)
        if repo is None:
            if not public:
                return None
            repo = Repository(record.repo_id, record.repo_type, "public")
        entries = [
            RemoteEntry(value.path, value.size, value.sha256, value.is_dir)
            for value in self.account_store.repository_entries(record.account_id, record.repo_type, record.repo_id)
        ]
        return service, repo, entries

    def _locate_transfer_history_remote(self, record: TransferRecord) -> None:
        context = self._history_repository(record)
        if context is None:
            QMessageBox.information(self, self._t("无法定位"), self._t("原始文件已被删除。"))
            return
        if record.direction == "download":
            path = record.root_source if record.root_is_dir else record.source
            is_dir = record.root_is_dir
        else:
            path = (record.root_destination or record.destination).strip("/")
            is_dir = True
        indexed = next((value for value in self.account_store.repository_entries(
            record.account_id, record.repo_type, record.repo_id,
        ) if value.path == path), None)
        if path and indexed is None:
            QMessageBox.information(self, self._t("无法定位"), self._t("原始文件已被删除。"))
            return
        indexed = indexed or IndexedEntry(
            record.account_id, record.repo_type, record.repo_id, path,
            Path(path).name or record.repo_id, "", "folder", 0, "", is_dir,
        )
        holder = QTreeWidgetItem()
        holder.setData(0, Qt.ItemDataRole.UserRole, indexed)
        self._open_global_search_result(holder)

    def _locate_transfer_history_local(self, record: TransferRecord) -> None:
        raw = (
            record.root_source if record.direction == "upload" and record.root_is_dir
            else record.root_destination if record.direction == "download" and record.root_is_dir
            else record.source if record.direction == "upload" else record.destination
        )
        path = Path(raw)
        if not path.exists():
            QMessageBox.information(self, self._t("无法定位"), self._t("本机文件已被删除。"))
            return
        arguments = [str(path)] if path.is_dir() else ["/select,", str(path)]
        QProcess.startDetached("explorer.exe", arguments)

    def _retry_transfer_history(self, record: TransferRecord) -> None:
        context = self._history_repository(record)
        if record.direction == "download":
            if context is None:
                QMessageBox.information(self, self._t("无法重新下载"), self._t("原始文件已被删除。"))
                return
            service, repo, entries = context
            path = record.root_source if record.root_is_dir else record.source
            entry = next((value for value in entries if value.path == path), None)
            if entry is None:
                QMessageBox.information(self, self._t("无法重新下载"), self._t("原始文件已被删除。"))
                return
            original_local = Path(record.root_destination or record.destination)
            self.add_remote_download(
                entry, service, repo, entries, record.account_id, original_local.parent,
            )
            return
        local_path = Path(record.root_source or record.source)
        if not local_path.exists():
            QMessageBox.information(self, self._t("无法重新上传"), self._t("本机文件已被删除。"))
            return
        if context is None:
            QMessageBox.information(self, self._t("无法重新上传"), self._t("原始仓库已被删除。"))
            return
        service, repo, _entries = context
        if self.task and self.task.isRunning():
            QMessageBox.information(self, self._t("请稍候"), self._t("当前传输完成后再恢复历史任务。"))
            return
        target = (record.root_destination or record.destination).strip("/")
        if not self.add_paths([str(local_path)], target):
            return
        self.upload_session_service = service
        self.upload_session_repo = repo
        self.upload_session_account_id = record.account_id
        self.upload_ok = self.upload_failed = self.upload_cancelled = 0
        self.start_upload()
