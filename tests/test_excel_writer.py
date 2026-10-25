import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from openpyxl import load_workbook

from core.excel_writer import generate_stack_excel
from models.invoice import Invoice, Stack


class ExcelWriterTests(unittest.TestCase):
    def test_export_preserves_long_identifiers_and_explicit_readable_colors(self):
        invoice = Invoice(Path("sample.pdf"), amount=226.60,
                          invoice_code="001234567890",
                          invoice_number="26952000004402600441",
                          item_names=["项目"] * 104)
        with TemporaryDirectory() as directory:
            path = generate_stack_excel(Stack(1, [invoice]), "20261021", Path(directory))
            workbook = load_workbook(path)
            sheet = workbook.active
            self.assertEqual(sheet["D3"].value, invoice.invoice_number)
            self.assertEqual(sheet["C3"].value, invoice.invoice_code)
            for address in ("C3", "D3"):
                self.assertEqual(sheet[address].data_type, "s")
                self.assertEqual(sheet[address].number_format, "@")
            for row in sheet.iter_rows(min_row=2):
                for cell in row:
                    self.assertEqual(cell.font.color.type, "rgb")
                    self.assertEqual(cell.font.color.rgb, "FF000000")
                    self.assertEqual(cell.fill.fgColor.rgb, "FFFFFFFF")
            workbook.close()


if __name__ == "__main__":
    unittest.main()
