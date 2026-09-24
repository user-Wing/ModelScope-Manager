from __future__ import annotations

from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime
from io import StringIO
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from modelscope_manager.image_bed import ImageRecord
from modelscope_manager.image_upload import upload_image_file
from modelscope_manager.service import Repository
from modelscope_manager.typora_uploader import build_typora_command, main


class TyporaUploaderTests(unittest.TestCase):
    def test_command_uses_bundled_python_and_selected_target(self):
        app_dir = Path(r"C:\Program Files\ModelScope Manager")
        repo = Repository("alice/pictures", "dataset", "public")
        command = build_typora_command(
            "account 1", repo, "notes/images", app_dir,
            convert_avif=True, avif_quality=82,
        )
        self.assertIn(r'"C:\Program Files\ModelScope Manager\runtime\python.exe"', command)
        self.assertIn(r'"C:\Program Files\ModelScope Manager\modelscope_manager\typora_upload.py"', command)
        self.assertIn('--account-id "account 1"', command)
        self.assertIn("--repo-id alice/pictures", command)
        self.assertIn("--destination notes/images", command)
        self.assertIn("--convert-avif", command)
        self.assertIn("--avif-quality 82", command)

    def test_command_can_pin_original_format(self):
        command = build_typora_command(
            "account", Repository("alice/pictures", "dataset"), "images",
            Path(r"C:\ModelScope"), convert_avif=False,
        )
        self.assertIn("--no-convert-avif", command)

    def test_shared_upload_keeps_month_directory_and_random_prefix(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "screen shot.png"
            source.write_bytes(b"png")
            service = MagicMock()
            service.token = "token"
            repo = Repository("alice/pictures", "dataset", "public")
            store = MagicMock()
            expected = ImageRecord(
                "id", "account", "dataset", repo.repo_id, "remote", "https://example/image", "cache", 3, 0,
            )
            store.add.return_value = expected
            result = upload_image_file(
                store,
                "account",
                service,
                repo,
                source,
                "notes/images",
                uploaded_at=datetime(2026, 9, 24),
            )
        remote_path = service.upload_file_as.call_args.args[2]
        self.assertRegex(remote_path, r"^notes/images/2026/09/[0-9a-f]{8}_screen shot\.png$")
        self.assertEqual(result, expected)

    def test_stdout_ends_with_one_url_per_image(self):
        output = StringIO()
        errors = StringIO()
        urls = ["https://example.test/one.png", "https://example.test/two.png"]
        with patch("modelscope_manager.typora_uploader.run", return_value=urls):
            with redirect_stdout(output), redirect_stderr(errors):
                code = main(["ignored"])
        self.assertEqual(code, 0)
        self.assertEqual(output.getvalue().splitlines(), urls)
        self.assertEqual(errors.getvalue(), "")


if __name__ == "__main__":
    unittest.main()
