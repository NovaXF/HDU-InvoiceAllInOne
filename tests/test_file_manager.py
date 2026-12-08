import os
import shutil
import stat
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from core.file_manager import (_validate_output_duplicates, create_new_batch, load_batch,
                               load_date_groups_from_parent, materialize_batch)
from models.invoice import Batch, Invoice, OrderScreenshot, Stack


class FileManagerTests(unittest.TestCase):
    def test_missing_number_blocks_output_before_any_files_are_written(self):
        output = self.root / "blocked"
        stacks = [Stack(1, [Invoice(self.root / "source.pdf", amount=17.2)])]
        with self.assertRaisesRegex(ValueError, "未识别发票号码"):
            create_new_batch(stacks, output, "2026年10月26日")
        self.assertFalse(output.exists())

    def test_old_empty_number_is_reread_and_duplicate_blocks_output(self):
        import json
        from core.pdf_parser import InvoiceParseResult
        folder = self.root / "2026年10月26日报销第3叠"
        (folder / "发票").mkdir(parents=True)
        local = folder / "发票" / "old.pdf"
        local.write_bytes(b"fixture")
        old = Batch("2026年10月26日", self.root,
                    [Stack(3, [Invoice(Path("other-computer/old.pdf"), amount=17.2)])])
        state = folder / "invoices.json"
        state.write_text(json.dumps(old.to_dict()), encoding="utf-8")
        before = state.read_bytes()
        incoming = Batch("2026年10月26日", self.root,
                         [Stack(13, [Invoice(Path("new.pdf"), amount=17.2,
                                            invoice_number="26372000001816365241")])])
        with patch("core.file_manager.extract_invoice_data",
                   return_value=InvoiceParseResult(17.2, invoice_number="26372000001816365241")) as parse:
            with self.assertRaisesRegex(ValueError, "已有发票重复"):
                materialize_batch(incoming)
            parse.assert_called_once_with(local)
        self.assertEqual(state.read_bytes(), before)
        self.assertFalse((self.root / incoming.stacks[0].folder_name(incoming.date_str)).exists())

    def test_unreadable_old_number_warns_on_load_and_blocks_output(self):
        import json
        folder = self.root / "2026年10月26日报销第3叠"
        folder.mkdir()
        old = Batch("2026年10月26日", self.root,
                    [Stack(3, [Invoice(Path("missing.pdf"), amount=17.2)])])
        (folder / "invoices.json").write_text(json.dumps(old.to_dict()), encoding="utf-8")
        with patch("core.file_manager.extract_invoice_data", side_effect=ValueError("bad PDF")):
            groups, warnings = load_date_groups_from_parent(self.root)
            self.assertEqual(len(groups), 1)
            self.assertTrue(any("未识别发票号码" in w for w in warnings))
            incoming = Batch("2026年10月26日", self.root,
                             [Stack(13, [Invoice(Path("new.pdf"), amount=17.2, invoice_number="12345678")])])
            with self.assertRaisesRegex(ValueError, "票号缺失"):
                materialize_batch(incoming)

    def test_load_matches_directory_numbers_dates_and_local_filenames(self):
        import json
        before = {}
        for index in (1, 2, 9, 10, 13):
            folder = self.root / f"2026年10月26日报销第{index}叠"
            (folder / "发票").mkdir(parents=True)
            (folder / "订单截图").mkdir()
            invoice = Invoice(Path("old-computer/original.pdf"), amount=index,
                              display_name=f"1、{index}.00.pdf", invoice_number=f"number-{index}")
            invoice.output_path = Path("missing-computer") / invoice.filename
            (folder / '发票' / invoice.filename).write_bytes(b'local PDF')
            shot = OrderScreenshot(Path('old-computer/original.png'), display_name='1.png',
                                   matched_invoice_id=invoice.invoice_id)
            (folder / '订单截图' / shot.filename).write_bytes(b'local image')
            batch = Batch("2026年10月20日" if index == 13 else "2026年10月26日", self.root,
                          [Stack(2 if index == 13 else index, [invoice])], screenshots=[shot])
            path = folder/'invoices.json'
            path.write_text(json.dumps(batch.to_dict()), encoding='utf-8')
            before[path] = path.read_bytes()
        groups, warnings = load_date_groups_from_parent(self.root)
        self.assertEqual(len(groups), 1)
        group = groups[0]
        self.assertEqual(group.date_str, "2026年10月26日")
        self.assertEqual([s.index for s in group.stacks], [1, 2, 9, 10, 13])
        self.assertEqual([s.total for s in group.stacks], [1, 2, 9, 10, 13])
        self.assertEqual([p.parent.name for p in group.source_state_files],
                         [f"2026年10月26日报销第{i}叠" for i in (1, 2, 9, 10, 13)])
        for stack in group.stacks:
            inv = stack.invoices[0]
            self.assertEqual(inv.source_path.parent.parent.name, stack.folder_name(group.date_str))
            self.assertEqual(inv.source_path.name, inv.filename)
            self.assertEqual(inv.stack_index, stack.index)
        self.assertEqual([shot.matched_stack_index for shot in group.screenshots], [1, 2, 9, 10, 13])
        self.assertTrue(all(shot.source_path.is_file() for shot in group.screenshots))
        self.assertTrue(any("目录与旧记录不一致" in w for w in warnings))
        self.assertEqual(before, {p: p.read_bytes() for p in before})

    def test_output_rejects_same_number_with_different_ids_before_writing(self):
        stacks = [Stack(i, [Invoice(self.root / f"{i}.pdf", amount=10, invoice_number="12345678")])
                  for i in (1, 2)]
        output = self.root / "blocked"
        with self.assertRaisesRegex(ValueError, "重复发票"):
            create_new_batch(stacks, output, "2026年10月26日")
        self.assertFalse(output.exists())

    def test_new_session_checks_old_output_but_allows_replacing_own_target(self):
        import json
        output = self.root / "output"
        batch = Batch("2026年10月26日", output,
                      [Stack(1, [Invoice(self.root / "source.pdf", amount=10, invoice_number="12345678")])])
        invoice = batch.stacks[0].invoices[0]
        target = output / batch.stacks[0].folder_name(batch.date_str)
        target.mkdir(parents=True)
        (target / 'invoices.json').write_text(json.dumps(batch.to_dict()), encoding='utf-8')
        _validate_output_duplicates(batch, batch.stacks)  # Updating the same target is allowed.
        before = {p: p.read_bytes() for p in batch.output_dir.rglob('*') if p.is_file()}
        new_batch = Batch("2026年10月20日", batch.output_dir,
                          [Stack(2, [Invoice(invoice.source_path, amount=10,
                                             invoice_number="１２３４ ５６７８")])])
        with self.assertRaisesRegex(ValueError, "已有发票重复"):
            materialize_batch(new_batch)
        self.assertEqual(before, {p: p.read_bytes() for p in batch.output_dir.rglob('*') if p.is_file()})

    def test_load_reports_duplicate_numbers_across_dates_without_deleting_files(self):
        import json
        for day in ("2026年10月20日", "2026年10月26日"):
            folder = self.root / f"{day}报销第1叠"
            folder.mkdir()
            batch = Batch(day, self.root, [Stack(1, [Invoice(folder/'invoice.pdf', amount=10,
                                                             invoice_number="12345678")])])
            (folder/'invoices.json').write_text(json.dumps(batch.to_dict()), encoding='utf-8')
        groups, warnings = load_date_groups_from_parent(self.root)
        self.assertEqual(sum(len(g.all_invoices()) for g in groups), 2)
        self.assertEqual(len(warnings), 1)
        self.assertIn("重复发票号码：12345678", warnings[0])
        self.assertIn("2026年10月20日", warnings[0])
        self.assertIn("2026年10月26日", warnings[0])
        self.assertEqual(len(list(self.root.rglob('invoices.json'))), 2)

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
        stacks = [Stack(i, [Invoice(source, amount=10 * i, invoice_number=f"1234567{i}")]) for i in range(1, count + 1)]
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
