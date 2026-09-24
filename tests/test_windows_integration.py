from __future__ import annotations

import unittest
from pathlib import Path
from unittest.mock import patch

from modelscope_manager.windows_integration import start_user_vfs_mount


class WindowsIntegrationTests(unittest.TestCase):
    def test_user_vfs_mount_rejects_elevated_process_that_explorer_cannot_see(self):
        with patch("modelscope_manager.windows_integration.current_privilege_level", return_value="admin"):
            with self.assertRaisesRegex(RuntimeError, "普通权限"):
                start_user_vfs_mount(
                    "Y", "127.0.0.1", 9867, "user", "pass", "/dav", Path("C:/app"),
                )


if __name__ == "__main__":
    unittest.main()
