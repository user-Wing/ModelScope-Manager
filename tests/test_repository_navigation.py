import os
import unittest
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QLabel, QTreeWidget, QTreeWidgetItem

from modelscope_manager.app_widgets import RepositoryList, RepositoryTree
from modelscope_manager.main_remote_actions import RemoteActionsMixin
from modelscope_manager.main_repository_browser import RepositoryBrowserMixin
from modelscope_manager.service import RemoteEntry, Repository, parse_modelscope_repository_location


class BrowserHarness(RepositoryBrowserMixin):
    def __init__(self):
        self.repo_list = QTreeWidget()
        self.remote_tree = QTreeWidget()
        self.remote_detail_tree = RepositoryTree()
        self.remote_thumbnail_list = RepositoryList()
        self.repo_heading = QLabel()
        self.resource_path_label = Mock()
        self.resource_back_button = Mock()
        self.refresh_files_button = Mock()
        self.new_folder_button = Mock()
        self.folder_index = Mock()
        self.folder_index.cached_folder_size.return_value = None
        self.account_store = Mock()
        self.account_store.repository_entries.return_value = []
        self.settings = Mock()
        self.settings.value.return_value = "false"
        for method in (
            "_update_resource_upload_actions", "_update_upload_enabled",
            "_update_remote_selection_actions", "_reset_thumbnail_queue",
            "_schedule_visible_thumbnails", "_refresh_tag_filter", "_log",
        ):
            setattr(self, method, Mock())
        self.selected_repo = None
        self.selected_repo_public = False
        self.active_account_id = None
        self.service = None
        self.account_services = {}
        self.current_directory_path = ""
        self.directory_history = []
        self.pending_search_path = ""
        self.remote_entries = []
        self.remote_direct_cache = {}
        self.remote_archive_sources = {}
        self.remote_load_generation = 0
        self.resource_view_mode = "details"
        self.detail_sort_column = 0
        self.detail_sort_order = Qt.SortOrder.AscendingOrder
        self.requests = []
        self.repo_list.itemSelectionChanged.connect(self._repo_selected)
        self.remote_tree.itemSelectionChanged.connect(self._remote_selected)

    _t = staticmethod(lambda text: text)
    _tf = staticmethod(lambda text, **values: text.format(**values))

    def _run_task(self, action, success, _label):
        self.requests.append((action, success))

    def add_repository(self, account_id, repo, entries):
        service = Mock()
        service.list_entries.return_value = entries
        self.account_services[account_id] = service
        item = QTreeWidgetItem([repo.repo_id])
        item.setData(0, Qt.ItemDataRole.UserRole, (account_id, repo))
        self.repo_list.addTopLevelItem(item)
        self.repo_list.setCurrentItem(item)
        action, success = self.requests[-1]
        success(action())
        return item, service

    def visible_paths(self):
        return [
            self.remote_detail_tree.topLevelItem(index).data(0, Qt.ItemDataRole.UserRole).path
            for index in range(self.remote_detail_tree.topLevelItemCount())
        ]


class RepositoryNavigationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_folder_link_uses_tree_route_and_round_trips_nested_unicode_path(self):
        for repo_type, kind in (("dataset", "datasets"), ("model", "models")):
            with self.subTest(repo_type=repo_type):
                repo = Repository("ARXChem/Software-List", repo_type, "public")
                path = "VS-GUI/中文 # +%"
                url = RemoteActionsMixin._repository_web_url(repo, path)
                self.assertEqual(
                    url,
                    f"https://www.modelscope.cn/{kind}/ARXChem/Software-List/tree/master/"
                    "VS-GUI/%E4%B8%AD%E6%96%87%20%23%20%2B%25",
                )
                parsed_repo, parsed_path = parse_modelscope_repository_location(url)
                self.assertEqual(parsed_repo, repo)
                self.assertEqual(parsed_path, path)
        self.assertEqual(
            RemoteActionsMixin._repository_web_url(Repository("ARXChem/Software-List", "dataset"), "VS-GUI"),
            "https://www.modelscope.cn/datasets/ARXChem/Software-List/tree/master/VS-GUI",
        )

    def test_clicking_other_repository_folder_loads_owner_and_target_directly(self):
        for target_account in ("token-b", "web:b", "public"):
            for target_folder in ("", "shared", "other/nested"):
                with self.subTest(account=target_account, folder=target_folder):
                    harness = BrowserHarness()
                    target_repo = Repository("bob/target", "dataset", "public")
                    target_entries = [RemoteEntry("shared/new.txt", 2), RemoteEntry("other/nested/new.txt", 3)]
                    # Populate both sidebar subtrees as if both repositories had been visited.
                    target_item, target_service = harness.add_repository("token-b", target_repo, target_entries)
                    target_item.setData(0, Qt.ItemDataRole.UserRole, (target_account, target_repo))
                    harness.account_services[target_account] = target_service
                    harness.add_repository("token-a", Repository("alice/source", "dataset"), [RemoteEntry("shared/old.txt", 1)])
                    harness._go_to_directory("shared")
                    target = target_item.child(0)
                    if target_folder == "shared":
                        target = target.child(1)
                    elif target_folder:
                        target = target.child(0).child(0)
                    with patch("modelscope_manager.main_repository_browser.ModelScopeService", return_value=target_service):
                        harness.repo_list.setCurrentItem(target)
                    self.assertEqual(harness.selected_repo, target_repo)
                    self.assertIs(harness.service, target_service)
                    self.assertEqual(harness.current_directory_path, target_folder)
                    self.assertEqual(harness.visible_paths(), [])
                    action, success = harness.requests[-1]
                    success(action())
                    self.assertEqual(harness.current_directory_path, target_folder)
                    expected = [f"{target_folder}/new.txt"] if target_folder else ["other", "shared"]
                    self.assertEqual(harness.visible_paths(), expected)
                    selected = harness.repo_list.currentItem().data(0, Qt.ItemDataRole.UserRole)
                    self.assertEqual(selected.path, target_folder)
                    # A refresh must preserve the folder and must not recursively reload.
                    request_count = len(harness.requests)
                    harness._files_loaded(target_entries)
                    self.assertEqual(len(harness.requests), request_count)
                    self.assertEqual(harness.visible_paths(), expected)

    def test_old_background_response_cannot_overwrite_new_repository(self):
        harness = BrowserHarness()
        first, _ = harness.add_repository("a", Repository("alice/first", "dataset"), [RemoteEntry("first.txt", 1)])
        second, _ = harness.add_repository("b", Repository("bob/second", "dataset"), [RemoteEntry("second.txt", 2)])
        harness.repo_list.setCurrentItem(first)
        old_action, old_success = harness.requests[-1]
        harness.repo_list.setCurrentItem(second)
        new_action, new_success = harness.requests[-1]
        new_success(new_action())
        old_success(old_action())
        self.assertEqual(harness.selected_repo.repo_id, "bob/second")
        self.assertEqual(harness.visible_paths(), ["second.txt"])
        self.assertEqual(harness.remote_entries[0].path, "second.txt")

    def test_public_cached_folder_switches_without_network_or_root_detour(self):
        harness = BrowserHarness()
        target_repo = Repository("bob/cached", "dataset", "public")
        cached_entries = [RemoteEntry("shared/cached.txt", 2)]
        target_item, target_service = harness.add_repository("b", target_repo, cached_entries)
        target_item.setData(0, Qt.ItemDataRole.UserRole, ("public", target_repo))
        harness.add_repository("a", Repository("alice/source", "dataset"), [RemoteEntry("shared/old.txt", 1)])
        harness._go_to_directory("shared")
        harness.account_store.repository_entries.return_value = cached_entries
        request_count = len(harness.requests)
        with patch("modelscope_manager.main_repository_browser.ModelScopeService", return_value=target_service):
            harness.repo_list.setCurrentItem(target_item.child(0).child(0))
        self.assertEqual(len(harness.requests), request_count)
        self.assertEqual(harness.selected_repo, target_repo)
        self.assertTrue(harness.selected_repo_public)
        self.assertEqual(harness.current_directory_path, "shared")
        self.assertEqual(harness.visible_paths(), ["shared/cached.txt"])


if __name__ == "__main__":
    unittest.main()
