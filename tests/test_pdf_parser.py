import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from core.pdf_parser import extract_invoice_data


class PdfParserTests(unittest.TestCase):
    def test_detached_pdf_text_objects_use_number_beside_label(self):
        page = MagicMock()
        # Some PDFs store the preprinted form first, then all filled values.
        page.extract_text.return_value = (
            "发票号码：\n开票日期：\n购买方\n销售方\n"
            "26952000004402600441\n2026年10月18日\n（小写）¥226.60"
        )
        page.bbox = (0, 0, 600, 800)
        page.extract_words.return_value = [
            {"text": "发票号码：", "x0": 438, "top": 32, "bottom": 42},
            {"text": "26952000004402600441", "x0": 482, "top": 32, "bottom": 42},
        ]
        page.crop.return_value.extract_text.return_value = "发票号码：\n26952000004402600441"
        with patch("pdfplumber.open") as open_pdf:
            open_pdf.return_value.__enter__.return_value.pages = [page]
            result = extract_invoice_data(Path("detached-objects.pdf"))
        self.assertEqual(result.invoice_number, "26952000004402600441")
        self.assertEqual(result.amount, 226.60)

    def test_missing_number_does_not_use_unrelated_long_number(self):
        page = MagicMock()
        page.extract_text.return_value = "发票号码：\n购买方账号：26952000004402600441"
        page.bbox = (0, 0, 600, 800)
        page.extract_words.return_value = [
            {"text": "发票号码：", "x0": 438, "top": 32, "bottom": 42},
        ]
        page.crop.return_value.extract_text.return_value = "发票号码："
        with patch("pdfplumber.open") as open_pdf:
            open_pdf.return_value.__enter__.return_value.pages = [page]
            result = extract_invoice_data(Path("missing-number.pdf"))
        self.assertIsNone(result.invoice_number)


if __name__ == "__main__":
    unittest.main()
