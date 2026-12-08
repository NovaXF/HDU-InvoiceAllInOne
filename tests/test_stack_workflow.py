import os
import unittest
from pathlib import Path
from unittest.mock import patch
from tempfile import TemporaryDirectory

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt, QTimer, QPointF
from PySide6.QtGui import QColor, QFontMetrics, QDropEvent, QPalette
from PySide6.QtWidgets import QApplication, QLabel, QMessageBox, QStyleOptionViewItem, QTreeWidgetItemIterator
from PySide6.QtTest import QTest

from models.invoice import Invoice, OrderScreenshot, Stack, DateGroup
from ui.main_window import MainWindow, ParseWorker
from ui.main_window import QMessageBox as ThemedMessageBox, THEMES
from core.pdf_parser import InvoiceParseResult, _parse_invoice_number
from core.app_updates import Release
from app_version import APP_VERSION


class TestWindow(MainWindow):
    def _load_settings(self):
        return {}

    def _save_settings(self):
        pass


class StackWorkflowTests(unittest.TestCase):
    def test_missing_number_warns_after_parse_and_blocks_save(self):
        invoice = self.add_invoices([17.2])[0]
        worker = ParseWorker([invoice])
        worker.result.connect(self.window._on_result)
        with patch("ui.main_window.extract_invoice_data", return_value=InvoiceParseResult(17.2)):
            worker.run()
        self.assertIn("禁止输出", invoice.error)
        with patch("ui.main_window.QMessageBox.warning") as warning:
            self.window._on_parse_done()
        self.assertIn("发票号码缺失", warning.call_args.args[1])
        self.window._split_left_invoices_into_stacks()
        child = self.window.tree.topLevelItem(0).child(0).child(0)
        self.assertEqual(child.text(2), "票号缺失，禁止输出")
        with patch("ui.main_window.QMessageBox.warning") as warning, \
                patch("ui.main_window.materialize_selected_stacks") as write:
            self.window._save_output()
        write.assert_not_called()
        self.assertIn("未识别发票号码", warning.call_args.args[2])

    def test_save_summary_displays_backup_cleanup_failure(self):
        warning = "新内容已保存，但旧备份未能清理：example.backup-123"
        result = {"stack_index": 1, "count": 1, "screenshot_count": 0,
                  "total": 10, "folder": "output", "cleanup_warning": warning}
        message = self.window._format_results([result], "已保存并输出")
        self.assertIn(warning, message)

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setStyle("Fusion")

    def setUp(self):
        self.window = TestWindow()
        self.window.show()
        self.app.processEvents()

    def tearDown(self):
        self.window.close()
        self.window.deleteLater()
        self.app.processEvents()

    def add_invoices(self, amounts):
        invoices = [Invoice(Path(f"{i}.pdf"), amount=amount) for i, amount in enumerate(amounts)]
        self.window.invoices.extend(invoices)
        return invoices

    def test_add_empty_stack_preserves_collapsed_stacks_scroll_and_selection(self):
        invoices = self.add_invoices([10] * 24)
        day = self.window.date_edit.date().toString("yyyy年MM月dd日")
        group = DateGroup(day, Path("unused"), [Stack(i + 1, [invoice])
                                               for i, invoice in enumerate(invoices)], locked=False)
        self.window.date_groups = [group]
        self.window.mode = "workspace"
        self.window._render_all()
        date_item = self.window.tree.topLevelItem(0)
        for i in range(date_item.childCount()):
            date_item.child(i).setExpanded(False)
        self.window.tree.setCurrentItem(date_item.child(12))
        self.window.tree.setFixedHeight(240)
        self.app.processEvents()
        scrollbar = self.window.tree.verticalScrollBar()
        self.assertGreater(scrollbar.maximum(), 0)
        scrollbar.setValue(scrollbar.maximum() // 2)
        previous_scroll = scrollbar.value()
        previous_selection = self.window.tree.currentItem().data(0, Qt.UserRole)
        self.window._add_empty_stack()
        self.app.processEvents()
        date_item = self.window.tree.topLevelItem(0)
        self.assertEqual(date_item.childCount(), 25)
        self.assertTrue(all(not date_item.child(i).isExpanded() for i in range(24)))
        self.assertEqual(scrollbar.value(), previous_scroll)
        self.assertEqual(self.window.tree.currentItem().data(0, Qt.UserRole), previous_selection)

    def test_add_empty_stack_does_not_expand_collapsed_dates(self):
        day = self.window.date_edit.date().toString("yyyy年MM月dd日")
        self.window.date_groups = [DateGroup(day, Path("unused"), [Stack(1)], locked=False)]
        self.window.mode = "workspace"
        self.window._render_all()
        self.window.tree.topLevelItem(0).setExpanded(False)
        self.window._add_empty_stack()
        self.app.processEvents()
        self.assertFalse(self.window.tree.topLevelItem(0).isExpanded())
        self.assertEqual(len(self.window.date_groups[0].stacks), 2)

    def test_loaded_stack_numbers_survive_render_and_new_empty_stack(self):
        day = self.window.date_edit.date().toString("yyyy年MM月dd日")
        invoices = self.add_invoices([20, 90, 100])
        for index, invoice in zip((2, 9, 10), invoices):
            invoice.display_name = f"local-{index}.pdf"
        group = DateGroup(day, Path("unused"), [Stack(i, [inv]) for i, inv in zip((2, 9, 10), invoices)],
                          source_state_files=[Path("loaded/invoices.json")], locked=False)
        self.window.date_groups = [group]
        self.window.mode = "workspace"
        self.window._render_all()
        date_item = self.window.tree.topLevelItem(0)
        self.assertEqual([date_item.child(i).data(0, Qt.UserRole)[2] for i in range(3)], [2, 9, 10])
        self.assertEqual(date_item.child(1).child(0).text(1), "local-9.pdf")
        self.window._add_empty_stack()
        self.assertEqual([s.index for s in group.stacks], [2, 9, 10, 11])
        self.assertEqual([inv.stack_index for inv in invoices], [2, 9, 10])

    def test_stack_toggle_shows_date_and_stack_summaries_then_expands_details(self):
        invoices = self.add_invoices([10, 20])
        day = self.window.date_edit.date().toString("yyyy年MM月dd日")
        self.window.date_groups = [DateGroup(day, Path("unused"), [Stack(1, [invoices[0]]), Stack(2, [invoices[1]])], locked=False),
                                   DateGroup("2025年01月01日", Path("unused"), [Stack(1)], locked=True)]
        self.window.mode = "workspace"
        self.window._render_all()
        self.window.tree.topLevelItem(1).setExpanded(False)
        button = self.window.btn_toggle_stack_details
        QTest.mouseClick(button, Qt.LeftButton)
        self.assertEqual(button.accessibleName(), "展开全部发票明细")
        for i in range(self.window.tree.topLevelItemCount()):
            date_item = self.window.tree.topLevelItem(i)
            self.assertTrue(date_item.isExpanded())
            self.assertTrue(all(not date_item.child(j).isExpanded() for j in range(date_item.childCount())))
        self.assertIn("1 张发票", self.window.tree.topLevelItem(0).child(0).text(0))
        self.window._add_empty_stack()
        self.assertTrue(all(not item.isExpanded() for item in self.window._stack_tree_items()))
        QTest.mouseClick(button, Qt.LeftButton)
        self.assertTrue(all(item.isExpanded() for item in self.window._stack_tree_items()))
        self.assertEqual(button.accessibleName(), "收起发票明细")

    def test_assign_and_auto_split_do_not_expand_existing_or_new_stack_details(self):
        invoice = self.add_invoices([10])[0]
        day = self.window.date_edit.date().toString("yyyy年MM月dd日")
        self.window.date_groups = [DateGroup(day, Path("unused"), [Stack(1, [invoice])], locked=False)]
        self.window.mode = "workspace"
        self.window._render_all()
        self.window._toggle_stack_details()
        new_invoice = self.add_invoices([20])[0]
        self.window._assign_invoices_to_stack([new_invoice.invoice_id], 1, day)
        self.assertTrue(all(not item.isExpanded() for item in self.window._stack_tree_items()))
        self.window.tree.topLevelItem(0).setExpanded(False)
        self.add_invoices([30])
        self.window.spin_max_count.setValue(2)
        self.window._split_left_invoices_into_stacks()
        self.assertEqual(len(self.window.date_groups[0].stacks), 2)
        self.assertFalse(self.window.tree.topLevelItem(0).isExpanded())
        self.assertTrue(all(not item.isExpanded() for item in self.window._stack_tree_items()))

    def test_stack_date_control_stays_beside_label_and_toggle_precedes_add(self):
        self.app.processEvents()
        label = self.window.stack_date_label
        date = self.window.date_edit
        toggle = self.window.btn_toggle_stack_details
        add = self.window.btn_add_stack
        self.assertLessEqual(date.x() - (label.x() + label.width()), 12)
        self.assertLess(toggle.x(), add.x())
        self.assertLessEqual(add.x() - (toggle.x() + toggle.width()), 12)

    def assert_unique_assignments(self):
        stacks = [stack for group in self.window.date_groups for stack in group.stacks]
        self.assertEqual(len(stacks), len({id(stack) for stack in stacks}))
        ids = [invoice.invoice_id for stack in stacks for invoice in stack.invoices]
        self.assertEqual(len(ids), len(set(ids)))
        for group in self.window.date_groups:
            self.assertEqual([stack.index for stack in group.stacks], list(range(1, len(group.stacks) + 1)))
            for stack in group.stacks:
                self.assertTrue(all(invoice.stack_index == stack.index for invoice in stack.invoices))

    def select_and_drag_tree_invoices(self, invoice_ids):
        tree = self.window.tree
        tree.clearSelection()
        items = {}
        iterator = QTreeWidgetItemIterator(tree)
        while iterator.value():
            item = iterator.value()
            payload = item.data(0, Qt.UserRole)
            if isinstance(payload, tuple) and payload[0] == self.window.INVOICE_ITEM:
                items[payload[1]] = item
            iterator += 1
        for position, invoice_id in enumerate(invoice_ids):
            point = tree.visualItemRect(items[invoice_id]).center()
            QTest.mouseClick(tree.viewport(), Qt.LeftButton, Qt.NoModifier if position == 0 else Qt.ControlModifier, point)
        point = tree.visualItemRect(items[invoice_ids[-1]]).center()
        # Pressing a selected row to drag must not discard the other rows.
        QTest.mousePress(tree.viewport(), Qt.LeftButton, Qt.NoModifier, point)
        with patch("ui.main_window.QDrag") as drag:
            tree.startDrag(Qt.MoveAction)
        mime = drag.return_value.setMimeData.call_args.args[0]
        QTest.mouseRelease(tree.viewport(), Qt.LeftButton, Qt.NoModifier, point)
        return mime

    def test_multiple_tree_invoices_drag_to_other_stack_in_display_order(self):
        invoices = self.add_invoices([10, 20, 30, 40, 50, 60])
        self.window.spin_max_count.setValue(3)
        self.window._split_left_invoices_into_stacks()
        screenshot = OrderScreenshot(Path("shot.png"), amount=10)
        self.window.screenshots = [screenshot]
        self.window._bind_screenshot_to_invoice(screenshot.screenshot_id, invoices[0].invoice_id)
        mime = self.select_and_drag_tree_invoices([invoices[2].invoice_id, invoices[0].invoice_id])
        self.assertEqual(bytes(mime.data("application/x-invoice-id")).decode().splitlines(), [invoices[0].invoice_id, invoices[2].invoice_id])
        target = self.window.tree.topLevelItem(0).child(1)
        event = QDropEvent(QPointF(self.window.tree.visualItemRect(target).center()), Qt.MoveAction, mime, Qt.LeftButton, Qt.NoModifier)
        history = len(self.window._undo_history)
        self.window.tree.dropEvent(event)
        self.assertTrue(event.isAccepted())
        stacks = self.window.date_groups[0].stacks
        self.assertEqual([i.invoice_id for i in stacks[0].invoices], [invoices[1].invoice_id])
        self.assertEqual([i.invoice_id for i in stacks[1].invoices], [i.invoice_id for i in invoices[3:]] + [invoices[0].invoice_id, invoices[2].invoice_id])
        self.assertEqual(screenshot.matched_stack_index, 2)
        self.assertEqual(len(self.window._undo_history), history + 1)
        self.assert_unique_assignments()
        self.window._undo_workspace()
        self.assertEqual([stack.count for stack in self.window.date_groups[0].stacks], [3, 3])
        self.window._redo_workspace()
        self.assertEqual([stack.count for stack in self.window.date_groups[0].stacks], [1, 5])
        self.assert_unique_assignments()

    def test_multiple_tree_invoices_drag_back_left_with_bound_screenshots(self):
        invoices = self.add_invoices([10, 20, 30, 40])
        self.window.spin_max_count.setValue(2)
        self.window._split_left_invoices_into_stacks()
        self.window.screenshots = [OrderScreenshot(Path(f"shot-{n}.png"), amount=invoices[n].amount) for n in (0, 2)]
        for screenshot, invoice in zip(self.window.screenshots, (invoices[0], invoices[2])):
            self.window._bind_screenshot_to_invoice(screenshot.screenshot_id, invoice.invoice_id)
        mime = self.select_and_drag_tree_invoices([invoices[0].invoice_id, invoices[2].invoice_id])
        event = QDropEvent(QPointF(10, 10), Qt.MoveAction, mime, Qt.LeftButton, Qt.NoModifier)
        history = len(self.window._undo_history)
        self.window.table.dropEvent(event)
        self.assertTrue(event.isAccepted())
        self.assertEqual(self.window.table.rowCount(), 2)
        self.assertEqual(self.window.screenshot_table.rowCount(), 2)
        self.assertTrue(all(invoices[n].stack_index is None and invoices[n].matched_screenshot_id is None for n in (0, 2)))
        self.assertTrue(all(s.matched_invoice_id is None for s in self.window.screenshots))
        self.assertEqual(len(self.window._undo_history), history + 1)
        self.window._undo_workspace()
        self.assertEqual([stack.count for stack in self.window.date_groups[0].stacks], [2, 2])
        self.assertTrue(all(s.matched_invoice_id for s in self.window.screenshots))
        self.window._redo_workspace()
        self.assertEqual(self.window.table.rowCount(), 2)
        self.assert_unique_assignments()

    def test_multi_move_with_locked_source_leaves_all_invoices_untouched(self):
        invoices = self.add_invoices([10, 20, 30])
        self.window.date_groups = [DateGroup(str(n), Path("."), [Stack(1, [invoice])], locked=n == 1) for n, invoice in enumerate(invoices)]
        for invoice in invoices:
            invoice.stack_index = 1
        self.window.stacks = self.window.date_groups[0].stacks
        self.window._render_all()
        history = len(self.window._undo_history)
        with patch("ui.main_window.QMessageBox.information"):
            self.window._handle_invoice_drop([i.invoice_id for i in invoices[:2]], "2", 1, 1)
            self.window._return_invoices_to_left([i.invoice_id for i in invoices[:2]])
        for group, invoice in zip(self.window.date_groups, invoices):
            self.assertEqual(group.stacks[0].invoices, [invoice])
            self.assertEqual(invoice.stack_index, 1)
        self.assertEqual(len(self.window._undo_history), history)

    def test_multiple_invoices_reorder_within_same_stack(self):
        invoices = self.add_invoices([10, 20, 30, 40, 50])
        self.window._split_left_invoices_into_stacks()
        mime = self.select_and_drag_tree_invoices([invoices[0].invoice_id, invoices[2].invoice_id])
        target = self.window.tree.topLevelItem(0).child(0).child(3)
        point = self.window.tree.visualItemRect(target).bottomLeft()
        event = QDropEvent(QPointF(point), Qt.MoveAction, mime, Qt.LeftButton, Qt.NoModifier)
        self.window.tree.dropEvent(event)
        self.assertEqual(self.window.stacks[0].invoices, [invoices[n] for n in (1, 3, 0, 2, 4)])
        self.assert_unique_assignments()

    def test_return_each_invoice_and_split_again_keeps_one_stack(self):
        invoices = self.add_invoices([80] * 16)
        self.window._split_left_invoices_into_stacks()
        group = self.window.date_groups[0]
        original = group.stacks[0]
        for invoice in invoices:
            self.window._return_invoices_to_left([invoice.invoice_id])
            self.assertIs(self.window.stacks, group.stacks)
            self.assertEqual(original.count, 15)
            self.window._split_left_invoices_into_stacks()
            self.assertEqual(len(group.stacks), 1)
            self.assertIs(group.stacks[0], original)
            self.assertEqual(original.count, 16)
            self.assert_unique_assignments()

    def test_return_all_then_split_again(self):
        invoices = self.add_invoices([80] * 16)
        self.window._split_left_invoices_into_stacks()
        group = self.window.date_groups[0]
        self.window._return_invoices_to_left([invoice.invoice_id for invoice in invoices])
        self.assertIs(self.window.stacks, group.stacks)
        self.assertEqual(group.stacks, [])
        self.window._split_left_invoices_into_stacks()
        self.assertEqual(len(group.stacks), 1)
        self.assertEqual(group.stacks[0].count, 16)
        self.assert_unique_assignments()

    def test_new_stack_only_when_no_existing_stack_fits(self):
        self.window.spin_max_count.setValue(2)
        self.window.spin_max_amount.setValue(100)
        invoices = self.add_invoices([60, 40, 30, 20, 70])
        self.window._split_left_invoices_into_stacks()
        group = self.window.date_groups[0]
        self.assertEqual([stack.total for stack in group.stacks], [100, 50, 70])
        self.window._return_invoices_to_left([invoices[3].invoice_id])
        self.window._split_left_invoices_into_stacks()
        self.assertEqual([stack.total for stack in group.stacks], [100, 50, 70])
        self.assert_unique_assignments()

    def test_stale_list_does_not_reimport_existing_stack(self):
        self.add_invoices([10])
        self.window._split_left_invoices_into_stacks()
        group = self.window.date_groups[0]
        self.window.stacks = list(group.stacks)
        self.window._ensure_current_date_group()
        self.assertEqual(len(group.stacks), 1)
        self.assertIs(self.window.stacks, group.stacks)
        self.assert_unique_assignments()

    def test_date_row_height_accommodates_large_font(self):
        self.add_invoices([10])
        self.window._split_left_invoices_into_stacks()
        tree = self.window.tree
        index = tree.indexFromItem(tree.topLevelItem(0))
        self.assertEqual(index.data(Qt.UserRole)[0], "date")
        option = QStyleOptionViewItem()
        option.font.setPointSize(24)
        option.fontMetrics = QFontMetrics(option.font)
        hint = tree.itemDelegate().sizeHint(option, index)
        self.assertGreaterEqual(hint.height(), option.fontMetrics.height() + 28)

    def test_number_alone_detects_renamed_duplicate_in_existing_stack(self):
        existing = self.add_invoices([16])[0]
        existing.invoice_number = "10000000000000000001"  # Synthetic test number.
        self.window._split_left_invoices_into_stacks()
        renamed = Invoice(Path("1111.pdf"), amount=16, invoice_number=existing.invoice_number)
        self.window.invoices.append(renamed)
        self.assertIs(self.window._find_duplicate_invoice(renamed), existing)
        renamed.invoice_code = "different-code"
        self.assertIs(self.window._find_duplicate_invoice(renamed), existing)
        self.assertEqual(Invoice.from_dict(existing.to_dict()).unique_key, existing.unique_key)

    def test_save_blocks_duplicate_numbers_across_loaded_dates(self):
        first = Invoice(Path("first.pdf"), amount=10, invoice_number="12345678")
        second = Invoice(Path("second.pdf"), amount=10, invoice_number="12345678")
        self.window.date_groups = [DateGroup(day, Path("unused"), [Stack(1, [inv])])
                                   for day, inv in (("2026年10月20日", first), ("2026年10月26日", second))]
        with patch("ui.main_window.QMessageBox.warning") as warning, \
             patch("ui.main_window.materialize_selected_stacks") as write:
            self.window._save_output()
        write.assert_not_called()
        self.assertIn("发票检查未通过", warning.call_args.args[1])
        self.assertIn("2026年10月20日", warning.call_args.args[2])
        self.assertIn("2026年10月26日", warning.call_args.args[2])

    def test_bulk_results_remain_attached_to_invoice_after_duplicates_removed(self):
        existing = self.add_invoices([16])[0]
        existing.invoice_number = "12345678"
        incoming = [Invoice(Path(f"new-{i}.pdf")) for i in range(4)]
        self.window.invoices.extend(incoming)
        results = [InvoiceParseResult(amount, invoice_number=number) for amount, number in
                   [(16, "12345678"), (20, "87654321"), (16, "12345678"), (30, "11223344")]]
        worker = ParseWorker(incoming)
        worker.result.connect(self.window._on_result)
        with patch("ui.main_window.extract_invoice_data", side_effect=results), \
             patch.object(self.window, "_show_duplicate_invoice_dialog") as dialog:
            worker.run()
        self.assertEqual(dialog.call_count, 2)
        self.assertEqual(self.window.invoices, [existing, incoming[1], incoming[3]])
        self.assertEqual((incoming[1].amount, incoming[1].invoice_number), (20, "87654321"))
        self.assertEqual((incoming[3].amount, incoming[3].invoice_number), (30, "11223344"))

    def test_duplicate_dialog_delete_targets_only_new_pdf(self):
        existing = self.add_invoices([16])[0]
        existing.invoice_number = "12345678"
        imported = Invoice(Path("renamed.pdf"), amount=16, invoice_number="12345678")
        def click_delete():
            dialog = self.app.activeModalWidget()
            self.assertIn("已自动删除列表中重复发票", dialog.text())
            self.assertIn("本地文件尚未删除", dialog.text())
            self.assertEqual(dialog.defaultButton().text(), "保留本地文件")
            button = next(button for button in dialog.buttons() if button.text() == "删除重复发票本地文件")
            self.assertTrue(button.isEnabled())
            button.click()
        QTimer.singleShot(0, click_delete)
        with patch("ui.main_window.recycle_file") as recycle:
            self.window._show_duplicate_invoice_dialog(imported, existing)
        recycle.assert_called_once_with(imported.source_path)
        self.assertIn(existing, self.window.invoices)

    def test_prompts_follow_selected_theme_with_dark_system_palette(self):
        original = self.app.palette()
        dark = QPalette(original)
        dark.setColor(QPalette.Window, QColor("#202020"))
        dark.setColor(QPalette.WindowText, QColor("#ffffff"))
        self.app.setPalette(dark)
        try:
            for key, theme in THEMES.items():
                self.window._select_theme(key)
                observed = {}
                def close_dialog():
                    dialog = self.app.activeModalWidget()
                    observed["native_disabled"] = dialog.testOption(ThemedMessageBox.Option.DontUseNativeDialog)
                    label = dialog.findChild(QLabel, "qt_msgbox_label")
                    observed["text"] = label.palette().color(QPalette.WindowText).name()
                    observed["background"] = dialog.palette().color(QPalette.Window).name()
                    dialog.button(QMessageBox.Ok).click()
                QTimer.singleShot(0, close_dialog)
                ThemedMessageBox.information(self.window, "提示", "当前没有已解锁的日期，无需输出。")
                self.assertTrue(observed["native_disabled"])
                self.assertEqual(observed["text"], theme["text"])
                self.assertEqual(observed["background"], theme["panel"])
        finally:
            self.app.setPalette(original)

    def test_duplicate_number_checked_even_when_amount_is_unrecognized(self):
        existing = self.add_invoices([16])[0]
        existing.invoice_number = "12345678"
        imported = Invoice(Path("renamed-no-amount.pdf"))
        self.window.invoices.append(imported)
        worker = ParseWorker([imported])
        worker.result.connect(self.window._on_result)
        with patch("ui.main_window.extract_invoice_data", return_value=InvoiceParseResult(None, invoice_number="12345678")), \
             patch.object(self.window, "_show_duplicate_invoice_dialog") as dialog:
            worker.run()
        dialog.assert_called_once_with(imported, existing)
        self.assertEqual(self.window.invoices, [existing])

    def test_duplicate_dialog_protects_existing_file_path(self):
        existing = self.add_invoices([16])[0]
        imported = Invoice(existing.source_path)
        def click_ok():
            dialog = self.app.activeModalWidget()
            button = next(button for button in dialog.buttons() if button.text() == "删除重复发票本地文件")
            self.assertFalse(button.isEnabled())
            dialog.defaultButton().click()
        QTimer.singleShot(0, click_ok)
        with patch("ui.main_window.recycle_file") as recycle:
            self.window._show_duplicate_invoice_dialog(imported, existing)
        recycle.assert_not_called()

    def test_duplicate_dialog_is_on_top_and_restores_minimized_workspace(self):
        existing = self.add_invoices([16])[0]
        existing.invoice_number = "12345678"
        imported = Invoice(Path("renamed.pdf"), invoice_number="12345678")
        self.window.showMinimized()
        self.app.processEvents()
        observed = {}
        def close_dialog():
            dialog = self.app.activeModalWidget()
            observed["on_top"] = bool(dialog.windowFlags() & Qt.WindowStaysOnTopHint)
            observed["modal"] = dialog.windowModality()
            observed["minimized"] = self.window.isMinimized()
            observed["main_on_top"] = bool(self.window.windowFlags() & Qt.WindowStaysOnTopHint)
            dialog.defaultButton().click()
        QTimer.singleShot(0, close_dialog)
        self.window._show_duplicate_invoice_dialog(imported, existing)
        self.assertTrue(observed["on_top"])
        self.assertEqual(observed["modal"], Qt.WindowModal)
        self.assertFalse(observed["minimized"])
        self.assertFalse(observed["main_on_top"])
        self.assertIsNone(self.app.activeModalWidget())

    def test_invoice_number_extraction_and_normalization(self):
        number = "10000000000000000001"
        for text in (f"发票号码：{number}", f"发 票 号 码 :\n{number}",
                     "发票号码：１００００００００００００００００００１", f"发票号码：{' '.join(number)}"):
            self.assertEqual(_parse_invoice_number(text), number)
        self.assertEqual(_parse_invoice_number("票据号码：00123456\n开票日期：2026年10月15日"), "00123456")
        self.assertIsNone(_parse_invoice_number("金额 ¥16.00"))
        self.assertEqual(Invoice(Path("x.pdf"), invoice_number=" ００１２ ３４５６ ").unique_key, "00123456")

    def focus_view(self, view):
        self.window.activateWindow()
        view.setFocus()
        self.app.processEvents()

    def test_left_delete_and_keyboard_undo_redo_keep_source_file(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "wrong.pdf"
            path.write_bytes(b"test source")
            invoice = Invoice(path, amount=16)
            self.window.invoices = [invoice]
            self.window._render_all()
            self.window.table.selectRow(0)
            self.focus_view(self.window.table)
            QTest.keyClick(self.window.table, Qt.Key_Delete)
            self.assertEqual(self.window.invoices, [])
            self.assertTrue(path.is_file())
            self.assertTrue(self.window.btn_undo.isEnabled())
            QTest.keyClick(self.window.table, Qt.Key_Z, Qt.ControlModifier)
            self.assertEqual([item.invoice_id for item in self.window.invoices], [invoice.invoice_id])
            QTest.keyClick(self.window.table, Qt.Key_Y, Qt.ControlModifier)
            self.assertEqual(self.window.invoices, [])
            self.assertTrue(path.is_file())

    def test_tree_delete_returns_invoice_and_screenshot_and_is_undoable(self):
        invoice = self.add_invoices([16])[0]
        screenshot = OrderScreenshot(Path("shot.png"), amount=16)
        self.window.screenshots = [screenshot]
        self.window._split_left_invoices_into_stacks()
        self.window._bind_screenshot_to_invoice(screenshot.screenshot_id, invoice.invoice_id)
        self.assertEqual(self.window.screenshot_table.rowCount(), 0)
        self.assertEqual(len(self.window.date_groups[0].screenshots), 1)
        tree = self.window.tree
        item = tree.topLevelItem(0).child(0).child(0)
        tree.setCurrentItem(item)
        self.focus_view(tree)
        before_history = len(self.window._undo_history)
        QTest.keyClick(tree, Qt.Key_Delete)
        self.assertEqual(len(self.window.invoices), 1)
        self.assertIsNone(self.window.invoices[0].stack_index)
        self.assertIsNone(self.window.invoices[0].matched_screenshot_id)
        self.assertEqual(self.window.table.rowCount(), 1)
        self.assertEqual(self.window.screenshot_table.rowCount(), 1)
        self.assertEqual(len(self.window._undo_history), before_history + 1)
        self.window._undo_workspace()
        self.assertEqual(self.window.invoices[0].stack_index, 1)
        self.assertEqual(self.window.invoices[0].matched_screenshot_id, screenshot.screenshot_id)
        group = self.window.date_groups[0]
        self.assertIs(self.window.stacks, group.stacks)
        self.assertIs(group.stacks[0].invoices[0], self.window.invoices[0])
        self.assertIs(group.screenshots[0], self.window.screenshots[0])
        self.window._redo_workspace()
        self.assertEqual(self.window.screenshot_table.rowCount(), 1)
        self.assertIsNone(self.window.invoices[0].stack_index)

    def test_left_screenshot_delete_unbinds_and_can_be_restored(self):
        invoice = self.add_invoices([16])[0]
        screenshot = OrderScreenshot(Path("wrong.png"), amount=16,
                                     matched_invoice_id=invoice.invoice_id)
        self.window.screenshots = [screenshot]
        # Unmatched/error screenshots are displayed on the left.
        screenshot.error = "test"
        self.window._render_all()
        self.window.screenshot_table.selectRow(0)
        self.focus_view(self.window.screenshot_table)
        QTest.keyClick(self.window.screenshot_table, Qt.Key_Delete)
        self.assertEqual(self.window.screenshots, [])
        self.assertIsNone(self.window.invoices[0].matched_screenshot_id)
        self.window._undo_workspace()
        self.assertEqual(self.window.screenshots[0].screenshot_id, screenshot.screenshot_id)
        self.assertEqual(self.window.invoices[0].matched_screenshot_id, screenshot.screenshot_id)

    def test_redo_branch_is_discarded_after_new_edit(self):
        self.add_invoices([10, 20])
        self.window._split_left_invoices_into_stacks()
        self.focus_view(self.window.tree)
        self.window._undo_workspace()
        self.assertTrue(self.window._redo_history)
        self.window.table.selectRow(0)
        self.window._delete_selected_left_invoices()
        self.assertEqual(self.window._redo_history, [])
        self.assertFalse(self.window.btn_redo.isEnabled())

    def test_import_is_one_undo_step_after_background_results(self):
        with patch("ui.main_window.extract_invoice_data", return_value=InvoiceParseResult(16, invoice_number="12345678")):
            self.window._on_drop([Path("new.pdf")])
            for _ in range(100):
                QTest.qWait(10)
                if not self.window._workspace_busy():
                    break
        self.assertFalse(self.window._workspace_busy())
        self.assertEqual(len(self.window._undo_history), 1)
        self.assertEqual(self.window.invoices[0].invoice_number, "12345678")
        self.focus_view(self.window.table)
        self.window._undo_workspace()
        self.assertEqual(self.window.invoices, [])
        self.window._redo_workspace()
        self.assertEqual(self.window.invoices[0].invoice_number, "12345678")

    def test_delete_in_text_input_does_not_delete_old_table_selection(self):
        self.add_invoices([16])
        self.window._render_all()
        self.window.table.selectRow(0)
        self.window.edit_output.setText("abc")
        self.window.edit_output.selectAll()
        self.focus_view(self.window.edit_output)
        QTest.keyClick(self.window.edit_output, Qt.Key_Delete)
        self.assertEqual(self.window.edit_output.text(), "")
        self.assertEqual(len(self.window.invoices), 1)

    def test_return_from_later_date_after_first_date_is_empty(self):
        invoice = self.add_invoices([16])[0]
        invoice.stack_index = 1
        self.window.date_groups = [
            DateGroup("2026年10月14日", Path("."), [], locked=False),
            DateGroup("2026年10月15日", Path("."), [Stack(1, [invoice])], locked=False),
        ]
        self.window.stacks = self.window.date_groups[1].stacks
        self.window._return_invoices_to_left([invoice.invoice_id])
        self.assertTrue(all(not group.stacks for group in self.window.date_groups))
        self.assertIsNone(self.window.invoices[0].stack_index)
        self.focus_view(self.window.tree)
        self.window._undo_workspace()
        self.assertIs(self.window.date_groups[1].stacks[0].invoices[0], self.window.invoices[0])
        self.assertEqual(self.window.invoices[0].stack_index, 1)

    def test_locked_return_makes_no_history_entry(self):
        invoice = self.add_invoices([16])[0]
        self.window._split_left_invoices_into_stacks()
        self.window.date_groups[0].locked = True
        before = len(self.window._undo_history)
        with patch("ui.main_window.QMessageBox.information"):
            self.window._return_invoices_to_left([invoice.invoice_id])
        self.assertEqual(invoice.stack_index, 1)
        self.assertEqual(len(self.window._undo_history), before)

    def test_help_and_settings_share_version_and_subtitle_position(self):
        from PySide6.QtWidgets import QLabel
        from PySide6.QtCore import QPoint
        from ui.main_window import THEMES
        self.assertEqual(self.window.pages.widget(2).findChild(QLabel, "HelpVersion").text(), f"适用版本 v{APP_VERSION}")
        self.assertEqual(self.window.pages.widget(3).findChild(QLabel, "VersionNumber").text(), f"v{APP_VERSION}")
        for key in THEMES:
            self.window._select_theme(key)
            positions = []
            for page_no, object_name in ((1, "PageSubtitle"), (2, "HelpVersion")):
                self.window._switch_page(page_no)
                self.app.processEvents()
                page = self.window.pages.widget(page_no)
                positions.append(page.findChild(QLabel, object_name).mapTo(page, QPoint(0, 0)))
            self.assertEqual(positions[0], positions[1])
            self.assertTrue(self.window.version_panel._renderer.isValid())

    def test_github_download_available_before_check_and_after_any_result(self):
        self.assertTrue(self.window.btn_github_download.isEnabled())
        for release in (
            Release(APP_VERSION, "", "", None),
            Release("9.0.0", "", "", None),
            Release("9.0.0", "", "", {"name": "HDU-Portable.exe"}),
        ):
            self.window._on_update_checked(release)
            self.assertTrue(self.window.btn_github_download.isEnabled())
        self.window._on_update_error("GitHub 暂时限制了访问")
        self.assertTrue(self.window.btn_github_download.isEnabled())
        self.assertIn("仍可点击", self.window.lbl_update_status.text())

    def test_download_opens_configured_release_page_without_api_or_save_requirement(self):
        self.add_invoices([16])
        self.window._split_left_invoices_into_stacks()
        self.window.edit_update_repository.setText("https://github.com/example/custom-app.git")
        with patch("ui.main_window.QDesktopServices.openUrl", return_value=True) as open_url, patch("ui.main_window.check_latest_release") as check:
            self.window.btn_github_download.click()
        check.assert_not_called()
        self.assertEqual(open_url.call_args.args[0].toString(), "https://github.com/example/custom-app/releases/latest")
        self.assertEqual(self.window.settings["github_repository"], "example/custom-app")
        self.assertTrue(self.window.isVisible())

    def test_download_rejects_invalid_repository_and_reports_browser_failure(self):
        self.window.edit_update_repository.setText("https://example.com/test/app")
        with patch("ui.main_window.QDesktopServices.openUrl") as open_url:
            self.window.btn_github_download.click()
        open_url.assert_not_called()
        self.window.edit_update_repository.setText("test/app")
        with patch("ui.main_window.QDesktopServices.openUrl", return_value=False):
            self.window.btn_github_download.click()
        self.assertIn("无法打开浏览器", self.window.lbl_update_status.text())

    def test_download_remains_available_while_update_check_runs(self):
        from unittest.mock import Mock
        worker = Mock()
        with patch("ui.main_window.QDesktopServices.openUrl", return_value=True) as open_url:
            self.window._start_update_worker(worker, self.window._on_update_checked)
            self.assertFalse(self.window.btn_check_updates.isEnabled())
            self.assertTrue(self.window.btn_github_download.isEnabled())
            self.window.btn_github_download.click()
        open_url.assert_called_once()
        worker.isRunning.return_value = False
        self.window._on_update_finished()
        self.assertTrue(self.window.btn_check_updates.isEnabled())

    def test_portable_update_downloads_on_worker_and_requires_restart_confirmation(self):
        self.window._switch_page(3)
        release = Release("v9.0.0", "", "", {"digest": "sha256:" + "a" * 64})
        source = Path("new-Portable.exe")

        def download(_release, _repo, progress, *, cancelled):
            self.assertFalse(cancelled())
            progress(42)
            progress(100)
            return source

        with patch.object(self.window, "_portable_update_available", return_value=True), \
                patch("ui.main_window.check_latest_release", return_value=release) as check, \
                patch("ui.main_window.download_release", side_effect=download), \
                patch("ui.main_window.prepare_update", return_value=Path("plan.json")) as prepare, \
                patch("ui.main_window.launch_helper") as launch:
            self.window._on_update_checked(release)
            self.window.btn_install_update.click()
            worker = self.window._update_worker
            self.assertTrue(worker.wait(5000))
            self.app.processEvents()
            self.assertTrue(check.call_args.kwargs["include_asset"])
            self.assertEqual(self.window.update_progress.value(), 100)
            self.assertEqual(self.window.btn_install_update.text(), "重启并安装")
            launch.assert_not_called()

            with patch.object(ThemedMessageBox, "question", return_value=QMessageBox.No):
                self.window.btn_install_update.click()
            prepare.assert_not_called()
            with patch.object(ThemedMessageBox, "question", return_value=QMessageBox.Yes):
                self.window.btn_install_update.click()
            self.assertEqual(prepare.call_args.kwargs["expected_sha256"], "a" * 64)
            launch.assert_called_once_with(source, Path("plan.json"))
            self.assertFalse(self.window.isVisible())

    def test_startup_schedules_background_check_without_opening_settings(self):
        from startup_controller import StartupController
        from unittest.mock import Mock
        controller = object.__new__(StartupController)
        controller.window = self.window
        controller.splash = Mock()
        controller.splash.screen.return_value = None
        with patch("startup_controller.QTimer.singleShot") as schedule:
            controller._show_main_window()
        schedule.assert_called_once_with(1000, self.window._check_updates)
        self.assertEqual(self.window.pages.currentIndex(), 0)

    def test_settings_data_location_moves_and_survives_reload(self):
        from core.app_paths import load_settings, settings_path
        with TemporaryDirectory() as folder:
            root = Path(folder)
            self.window.settings_path = root / "source" / "settings.json"
            with patch("core.app_paths.RESOURCE_ROOT", root / "source"), patch("core.app_paths.sys.frozen", False, create=True), patch("ui.main_window.QFileDialog.getExistingDirectory", return_value=str(root / "new-data")):
                self.window._change_data_directory()
                self.assertEqual(self.window.settings_path, root / "new-data" / "settings.json")
                self.assertEqual(settings_path(), self.window.settings_path)
                self.assertEqual(self.window.edit_data_directory.text(), str(self.window.settings_path.parent))
                self.assertEqual(load_settings(), self.window.settings)

    def test_splash_uses_bundled_logo_and_shared_version(self):
        from ui.splash_screen import SplashScreen, LOGO_PATH
        splash = SplashScreen()
        self.assertTrue(LOGO_PATH.is_file())
        self.assertEqual(LOGO_PATH.parent.name, "assets")
        self.assertEqual(splash.version_label.text(), f"v{APP_VERSION}")
        self.assertTrue(splash.logo_label.renderer.isValid())
        splash.close()


if __name__ == "__main__":
    unittest.main()
