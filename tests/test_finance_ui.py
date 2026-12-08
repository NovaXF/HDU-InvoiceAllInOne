import os
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from PySide6.QtCore import QDate, Qt
from PySide6.QtWidgets import QApplication, QPushButton
from PySide6.QtTest import QTest

from core.finance import FinanceLedger, read_catalog
from ui.finance_page import CombinationDialog, FinanceDialog, FinancePage
from test_finance import write_stack


class FinanceUITests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.directory = TemporaryDirectory()
        self.root = Path(self.directory.name)
        write_stack(self.root)
        write_stack(self.root, person="WZK", amounts=[10, 15])
        self.page = FinancePage()
        invoices, warnings = read_catalog(self.root)
        self.page.loaded((self.root, FinanceLedger(self.root), invoices, warnings))

    def tearDown(self):
        self.page.shutdown()
        self.page.close()
        self.page.deleteLater()
        self.app.processEvents()
        self.directory.cleanup()

    def test_header_displays_full_directory_without_invoice_count(self):
        self.assertEqual(self.page.path_label.text(), str(self.root))
        self.assertTrue(self.page.path_label.wordWrap())

    def test_all_records_combines_status_and_dates_for_each_payment_stage(self):
        unpaid, awaiting_return, returned, advance = self.page.records[:4]
        self.page.ledger.update([awaiting_return.key, returned.key], received="2026-11-08")
        self.page.ledger.update([returned.key, advance.key], returned="2026-11-09")
        self.page.tabs.setCurrentIndex(3)

        tree = self.page.tree
        self.assertEqual(tree.columnCount(), 8)
        self.assertEqual(tree.headerItem().text(5), "状态")
        self.assertEqual(self.page.leaves[unpaid.key].text(5), "未到账")
        self.assertEqual(self.page.leaves[awaiting_return.key].text(5), "未归还 · 到账 2026-11-08")
        self.assertEqual(self.page.leaves[returned.key].text(5), "已归还 · 到账 2026-11-08 · 归还 2026-11-09")
        self.assertEqual(self.page.leaves[advance.key].text(5), "未到账 · 已垫付 2026-11-09")
        self.assertEqual(self.page.leaves[returned.key].parent().text(5), "到账 2/3 · 归还 1/3")

        self.page.tabs.setCurrentIndex(1)
        self.assertEqual(tree.headerItem().text(5), "学校到账日")
        self.assertEqual(self.page.leaves[awaiting_return.key].text(5), "2026-11-08")

    def test_invoice_details_reveals_current_stack_copy(self):
        self.page.tabs.setCurrentIndex(3)
        inv = self.page.records[0]
        folder = inv.state_path.parent / "发票文件"
        folder.mkdir()
        path = folder / inv.name
        path.touch()
        self.page.tree.setCurrentItem(self.page.leaves[inv.key])

        def click_locate(dialog):
            locate = next(btn for btn in dialog.findChildren(QPushButton) if btn.text() == "定位发票文件")
            locate.click()

        with patch("ui.finance_page.reveal_file") as reveal, patch.object(FinanceDialog, "exec", click_locate):
            self.page.details()
        reveal.assert_called_once_with(path)

    def test_clicking_scrolled_recipient_keeps_row_and_scroll_position(self):
        template = self.page.records[0]
        self.page.records = [replace(template, key=f"person-{i}", reimburser=f"报销人{i:02}")
                             for i in range(30)]
        self.page.render()
        self.page.resize(1200, 850)
        self.page.recipient_list.setFixedHeight(160)
        self.page.show()
        self.app.processEvents()
        tree = self.page.recipient_list
        scrollbar = tree.verticalScrollBar()
        self.assertGreater(scrollbar.maximum(), 0)
        scrollbar.setValue(scrollbar.maximum() // 2)
        item = tree.itemAt(10, tree.viewport().height() - 20)
        self.assertIsNotNone(item)
        person = item.data(0, Qt.UserRole)
        position = tree.visualItemRect(item).top()
        scroll = scrollbar.value()
        QTest.mouseClick(tree.viewport(), Qt.LeftButton, Qt.NoModifier, tree.visualItemRect(item).center())
        self.app.processEvents()
        self.assertEqual(self.page.active_recipient, person)
        self.assertIs(tree.currentItem(), item)
        self.assertEqual(scrollbar.value(), scroll)
        self.assertEqual(tree.visualItemRect(item).top(), position)
        self.assertTrue(item.isSelected())
        self.assertTrue(all(inv.reimburser == person for inv in self.page.visible_records()))

    def test_stack_tree_and_filter_follow_numeric_order_even_with_unsorted_records(self):
        for index in (10, 2, 12, 3):
            write_stack(self.root, index=index, amounts=[1])
        records, warnings = read_catalog(self.root)
        self.page.loaded((self.root, FinanceLedger(self.root), list(reversed(records)), warnings))
        self.page.tabs.setCurrentIndex(3)
        owner = self.page.tree.topLevelItem(0)
        self.assertEqual(owner.text(0), "HLT")
        day = owner.child(0)
        self.assertEqual([day.child(i).text(0).split(" · ")[0] for i in range(day.childCount())],
                         [f"第{i}叠" for i in (1, 2, 3, 10, 12)])
        combo = self.page.filters["stack"]
        self.assertEqual([combo.itemText(i).split(" / ")[0]
                          for i in range(1, 6)], [f"第{i}叠" for i in (1, 2, 3, 10, 12)])

    def test_parent_check_and_filter_selection_safety(self):
        self.page.tabs.setCurrentIndex(3)  # Full records retain folder/date/stack selection.
        owner = self.page.tree.topLevelItem(0)
        owner.setCheckState(0, Qt.Checked)
        self.assertEqual(len(self.page.checked), 3)
        leaf = next(iter(self.page.leaves.values()))
        leaf.setCheckState(0, Qt.Unchecked)
        self.assertEqual(len(self.page.checked), 2)
        self.assertEqual(owner.checkState(0), Qt.PartiallyChecked)
        self.page.filters["owner"].setCurrentIndex(self.page.filters["owner"].findData("WZK"))
        self.assertFalse(self.page.checked)
        self.page.check_all()
        self.assertEqual(len(self.page.checked), 2)
        self.page.commit(received="2026-11-07")
        self.assertEqual(sum(bool(self.page.ledger.entry(inv.key).get("received")) for inv in self.page.records), 2)

    def test_tags_special_and_undo(self):
        self.page.check_all()
        self.page.commit(add_tags={"视觉组"}, special=True, note="财务补材料")
        self.page.keyword.setText("补材料")
        self.assertEqual(len(self.page.visible_records()), 5)
        self.page.undo()
        self.assertEqual(len(self.page.visible_records()), 0)

    def test_amount_search_matches_individual_invoices_by_exact_cents(self):
        original = self.page.records
        self.page.records = [replace(inv, amount=amount, number=number) for inv, (amount, number) in zip(
            original, [(4800, "629012"), (14800, "814823"), (4801, "4835"), (None, "64809"), (0, "654")])]
        self.page.tabs.setCurrentIndex(3)
        for query in ("48", "48.00", "￥４８ 元"):
            with self.subTest(query=query):
                self.page.keyword.setText(query)
                self.assertEqual([inv.number for inv in self.page.visible_records()], ["629012"])
                self.assertEqual(self.page.task_hint.text(), "单张金额等于 ¥48.00")
        self.page.keyword.setText("0")
        self.assertEqual([inv.number for inv in self.page.visible_records()], ["654"])
        self.page.keyword.setText("发票号：48")
        self.assertEqual([inv.number for inv in self.page.visible_records()], ["814823", "4835", "64809"])

    def test_search_field_limits_where_the_same_keyword_matches(self):
        amount, filename, note, number, other = self.page.records
        self.page.records = [
            replace(amount, amount=4800), replace(filename, name="收据48.pdf"),
            note, replace(number, number="INV48"), other,
        ]
        self.page.ledger.update([note.key], note="材料48")
        self.page.tabs.setCurrentIndex(3)
        self.page.keyword.setText("48")
        for field, expected in (("auto", [amount]), ("amount", [amount]), ("text", [filename, note, number]),
                                ("filename", [filename]), ("note", [note]), ("number", [number])):
            with self.subTest(field=field):
                self.page.search_field.setCurrentIndex(self.page.search_field.findData(field))
                self.assertEqual([inv.key for inv in self.page.visible_records()], [inv.key for inv in expected])
        self.page.search_field.setCurrentIndex(self.page.search_field.findData("amount"))
        self.page.keyword.setText("材料48")
        self.assertEqual(self.page.visible_records(), [])
        self.assertEqual(self.page.task_hint.text(), "请输入有效金额，如 48.00")
        self.page.clear_button.click()
        self.assertEqual(self.page.search_field.currentData(), "auto")
        self.assertEqual(len(self.page.visible_records()), 5)

    def test_whole_stack_scope_excludes_partial_selection(self):
        first = self.page.records[0]
        self.page.checked = {first.key}
        dialog = CombinationDialog(self.page)
        dialog.target.setText("20")
        dialog.start()
        self.assertIn("没有完整的叠", dialog.status.text())
        dialog.mode.setCurrentIndex(1)
        dialog.start()
        self.assertIsNotNone(dialog.worker)
        dialog.worker.wait()
        self.app.processEvents()
        self.assertEqual(dialog.results.topLevelItemCount(), 1)
        self.assertFalse(self.page.ledger.entry(first.key).get("received"))
        dialog.results.setCurrentItem(dialog.results.topLevelItem(0))
        dialog.choose()
        self.assertEqual(self.page.checked, {first.key})
        dialog.deleteLater()

    def test_multitag_filter_survives_rebuilding_choices(self):
        self.page.check_all()
        self.page.commit(add_tags={"A", "B"})
        combo = self.page.filters["tag"]
        combo.addItem("任一标签：A、B", ("A", "B"))
        combo.setCurrentIndex(combo.count() - 1)
        self.assertEqual(len(self.page.visible_records()), 5)
        self.page.populate_filters()
        self.assertEqual(set(combo.currentData()), {"A", "B"})
        self.assertEqual(len(self.page.visible_records()), 5)

    def test_payment_workflow_marks_only_checked_invoices_and_undoes(self):
        first, other = self.page.records[:2]
        self.assertEqual(self.page.task, "received")
        self.assertEqual(len(self.page.visible_records()), 5)
        self.page.checked = {first.key}
        self.page.action_date.setDate(QDate(2026, 11, 8))
        self.page.quick_action()
        self.assertEqual(self.page.ledger.entry(first.key)["received"], "2026-11-08")
        self.assertFalse(self.page.ledger.entry(other.key).get("received"))
        self.assertEqual(len(self.page.visible_records()), 4)
        self.assertFalse(self.page.checked)
        self.page.tabs.setCurrentIndex(1)
        self.assertEqual([inv.key for inv in self.page.visible_records()], [first.key])
        self.page.check_all()
        self.page.action_date.setDate(QDate(2026, 11, 9))
        self.page.quick_action()
        self.assertEqual(self.page.ledger.entry(first.key)["returned"], "2026-11-09")
        self.assertEqual(len(self.page.visible_records()), 0)
        self.page.undo()
        self.assertEqual(len(self.page.visible_records()), 1)
        self.assertFalse(self.page.ledger.entry(first.key).get("returned"))
        self.assertEqual(FinanceLedger(self.root).entry(first.key)["received"], "2026-11-08")

    def test_advance_payment_is_explicit_and_preserves_received_status(self):
        self.page.tabs.setCurrentIndex(1)
        self.assertEqual(len(self.page.visible_records()), 0)
        self.page.include_advance.setChecked(True)
        self.assertEqual(len(self.page.visible_records()), 5)
        first = self.page.records[0]
        self.page.checked = {first.key}
        self.page.quick_action()
        self.assertTrue(self.page.ledger.entry(first.key).get("returned"))
        self.assertFalse(self.page.ledger.entry(first.key).get("received"))
        self.page.tabs.setCurrentIndex(0)
        self.assertIn(first.key, {inv.key for inv in self.page.visible_records()})

    def test_recipient_scope_clears_hidden_checks(self):
        self.page.check_all()
        for i in range(self.page.recipient_list.topLevelItemCount()):
            item = self.page.recipient_list.topLevelItem(i)
            if item.data(0, Qt.UserRole) == "李四":
                self.page.recipient_list.setCurrentItem(item)
                break
        self.assertEqual(self.page.active_recipient, "李四")
        self.assertTrue(all(inv.reimburser == "李四" for inv in self.page.visible_records()))
        self.assertEqual(self.page.checked, {inv.key for inv in self.page.visible_records()})
        self.page.quick_action()
        self.assertTrue(all(not self.page.ledger.entry(inv.key).get("received")
                            for inv in self.page.records if inv.reimburser != "李四"))

    def test_cancel_advanced_filters_preserves_scope_and_checkmarks(self):
        self.page.show()
        self.page.check_all()
        before = set(self.page.checked)
        self.assertFalse(self.page.filters["tag"].isVisible())
        self.page.filter_button.click()
        self.assertTrue(self.page.filters["tag"].isVisible())
        owner = self.page.filters["owner"]
        owner.setCurrentIndex(owner.findData("WZK"))
        self.page.keyword.setText("摄像头")
        self.assertEqual(self.page.checked, before)
        self.assertEqual(len(self.page.visible_records()), 5)
        self.assertEqual(self.page.filter_button.text(), "筛选")
        self.assertTrue(self.page.filter_button.isChecked())
        cancel = next(btn for btn in self.page.filters_panel.findChildren(QPushButton) if btn.text() == "取消")
        cancel.click()
        self.assertEqual(owner.currentData(), "")
        self.assertEqual(self.page.checked, before)
        self.assertEqual(len(self.page.visible_records()), 5)
        self.assertFalse(self.page.filters_panel.isVisible())
        self.assertTrue(self.page.clear_button.isVisible())

    def test_apply_advanced_filters_narrows_scope_once(self):
        self.page.show()
        self.page.check_all()
        self.page.filter_button.click()
        owner = self.page.filters["owner"]
        owner.setCurrentIndex(owner.findData("WZK"))
        apply = next(btn for btn in self.page.filters_panel.findChildren(QPushButton) if btn.text() == "应用筛选")
        apply.click()
        self.assertEqual(len(self.page.visible_records()), 2)
        self.assertEqual(len(self.page.checked), 2)
        self.assertEqual(self.page.filter_button.text(), "筛选 · 1")
        self.assertFalse(self.page.filter_button.isChecked())
        self.assertFalse(self.page.filters_panel.isVisible())

    def test_task_switch_preserves_content_filters_and_clears_status_filters(self):
        self.page.filters["received"].setCurrentIndex(1)
        self.page.keyword.setText("摄像头")
        self.page.tabs.setCurrentIndex(3)
        self.assertEqual(self.page.filters["received"].currentData(), "")
        self.assertEqual(len(self.page.visible_records()), 5)
        self.assertEqual(self.page.keyword.text(), "摄像头")


if __name__ == "__main__":
    unittest.main()
