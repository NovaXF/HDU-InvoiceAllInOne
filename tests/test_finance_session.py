import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QAbstractButton, QLabel

from ui.main_window import MainWindow
from test_finance import write_stack


class FinanceSessionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temp = TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.settings_path = self.root / "settings.json"
        self.patcher = patch("ui.main_window.settings_path", return_value=self.settings_path)
        self.patcher.start()
        self.windows = []

    def tearDown(self):
        for window in self.windows:
            window.close()
            window.deleteLater()
        self.app.processEvents()
        self.patcher.stop()
        self.temp.cleanup()

    def window(self):
        window = MainWindow()
        self.windows.append(window)
        return window

    def wait_loaded(self, window):
        for _ in range(200):
            QTest.qWait(10)
            if window.finance_page.root is not None:
                return
        self.fail("Finance directory did not finish loading")

    def test_restart_restores_page_directory_and_finance_task(self):
        directory = self.root / "invoices"
        write_stack(directory)
        first = self.window()
        first._switch_page(1)
        first.finance_page.tabs.setCurrentIndex(3)
        first.finance_page.load_directory(directory)
        self.wait_loaded(first)
        first.close()
        saved = json.loads(self.settings_path.read_text(encoding="utf-8"))
        self.assertEqual(saved["finance_directory"], str(directory.resolve()))
        second = self.window()
        self.assertIs(second.pages.currentWidget(), second.finance_page)
        self.assertTrue(second.nav_buttons[1].isChecked())
        self.assertEqual(second.finance_page.task, "all")
        self.wait_loaded(second)
        self.assertEqual(second.finance_page.root, directory.resolve())
        self.assertEqual(len(second.finance_page.records), 3)

    def test_missing_directory_keeps_page_usable_without_starting_loader(self):
        missing = str(self.root / "moved")
        self.settings_path.write_text(json.dumps({"last_page": 1, "finance_directory": missing}), encoding="utf-8")
        window = self.window()
        QTest.qWait(10)
        self.assertIsNone(window.finance_page.worker)
        self.assertTrue(window.finance_page.open_button.isEnabled())
        self.assertIn(missing, window.finance_page.notice.text())
        self.assertEqual(window.settings["finance_directory"], missing)

    def test_invalid_saved_page_falls_back_to_invoice_page(self):
        self.settings_path.write_text(json.dumps({"last_page": "bad", "finance_task": "bad"}), encoding="utf-8")
        window = self.window()
        self.assertEqual(window.pages.currentIndex(), 0)
        self.assertEqual(window.finance_page.task, "received")

    def test_expanded_filters_fit_at_minimum_window_size(self):
        window = self.window()
        window._switch_page(1)
        page = window.finance_page
        page.tabs.setCurrentIndex(1)
        page.path_label.setText(str(self.root.joinpath(*(["student project invoices"] * 5))))
        window.resize(window.minimumSize())
        window.show()
        page.filter_button.click()
        self.app.processEvents()

        panel = page.filters_panel
        widgets = [*page.filters.values(), *panel.findChildren(QLabel), *panel.findChildren(QAbstractButton)]
        visible = [widget for widget in widgets if widget.isVisible()]
        self.assertEqual(window.size(), window.minimumSize())
        self.assertTrue(page.controls.rect().contains(panel.geometry()))
        self.assertIn(page.include_advance, visible)
        self.assertGreaterEqual(min(combo.height() for combo in page.filters.values()), 34)
        for i, widget in enumerate(visible):
            self.assertTrue(panel.rect().contains(widget.geometry()), widget.objectName())
            for other in visible[i + 1:]:
                self.assertFalse(widget.geometry().intersects(other.geometry()),
                                 (widget.objectName(), other.objectName()))
