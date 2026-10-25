import os
import shutil
import stat
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from core.file_manager import create_new_batch, load_batch, materialize_batch
from models.invoice import Invoice, OrderScreenshot, Stack


class FileManagerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="hdu-file-manager-test-")
        self.root = Path(self.temp.name)
        self.addCleanup(self.cleanup)

    def cleanup(self):
        for path in self.root.rglob("*"):
            os.chmod(path, path.stat().st_mode | stat.S_IWRITE)
        self.temp.cleanup()

    def create_batch(self, *, readonly=False, count=1):
        source = self.root / "source.pdf"
        source.write_bytes(b"invoice fixture")
        screenshot = self.root / "source.png"
        screenshot.write_bytes(b"screenshot fixture")
        if readonly:
            source.chmod(stat.S_IREAD)
            screenshot.chmod(stat.S_IREAD)
        stacks = [Stack(i, [Invoice(source, amount=10 * i)]) for i in range(1, count + 1)]
        shots = [OrderScreenshot(screenshot, matched_invoice_id=s.invoices[0].invoice_id) for s in stacks]
        batch, _ = create_new_batch(stacks, self.root / "output", "2026-10-16", shots)
        return batch

    def assert_no_temporary_folders(self, batch):
        self.assertEqual(list(batch.output_dir.glob(".*.backup-*")), [])
        self.assertEqual(list(batch.output_dir.glob(".*.tmp-*")), [])

    def test_repeated_updates_remove_backups_including_readonly_files(self):
        for readonly in (False, True):
            with self.subTest(readonly=readonly):
                batch = self.create_batch(readonly=readonly)
                for revision in range(3):
                    batch = load_batch(batch.stack_dir)
                    batch.stacks[0].invoices[0].remark = f"revision {revision}"
                    results = materialize_batch(batch)
                    self.assertNotIn("cleanup_warning", results[0])
                    self.assert_no_temporary_folders(batch)
                    saved = load_batch(batch.stack_dir)
                    self.assertEqual(saved.stacks[0].invoices[0].remark, f"revision {revision}")
                    self.assertEqual(saved.stacks[0].invoices[0].output_path.read_bytes(), b"invoice fixture")
                    self.assertEqual(saved.screenshots[0].output_path.read_bytes(), b"screenshot fixture")

    def test_cleanup_failure_keeps_new_content_for_all_stacks_and_reports_path(self):
        batch = self.create_batch(count=2)
        for stack in batch.stacks:
            stack.invoices[0].remark = "saved revision"
        original = shutil.rmtree
        attempts = []

        def fail_first_backup(path, *args, **kwargs):
            if "1\u53e0.backup-" in str(path):
                attempts.append(path)
                raise PermissionError("file is in use")
            return original(path, *args, **kwargs)

        with patch("core.file_manager.shutil.rmtree", side_effect=fail_first_backup), \
                patch("core.file_manager.time.sleep"):
            results = materialize_batch(batch)
        self.assertEqual(len(attempts), 3)
        self.assertIn(str(attempts[0]), results[0]["cleanup_warning"])
        self.assertNotIn("cleanup_warning", results[1])
        for stack in batch.stacks:
            saved = load_batch(batch.output_dir / stack.folder_name(batch.date_str))
            self.assertEqual(saved.stacks[0].invoices[0].remark, "saved revision")

    def test_replacement_failure_restores_readonly_originals(self):
        batch = self.create_batch(readonly=True, count=2)
        for stack in batch.stacks:
            stack.invoices[0].remark = "unsaved revision"
        original = Path.rename

        def fail_second_replacement(path, target):
            if ".tmp-" in path.name and Path(target).name.endswith("2\u53e0"):
                raise PermissionError("replacement blocked")
            return original(path, target)

        with patch.object(Path, "rename", fail_second_replacement):
            with self.assertRaisesRegex(PermissionError, "replacement blocked"):
                materialize_batch(batch)
        self.assert_no_temporary_folders(batch)
        for stack in batch.stacks:
            saved = load_batch(batch.output_dir / stack.folder_name(batch.date_str))
            self.assertEqual(saved.stacks[0].invoices[0].remark, "")
            self.assertEqual(saved.stacks[0].invoices[0].output_path.read_bytes(), b"invoice fixture")


if __name__ == "__main__":
    unittest.main()
