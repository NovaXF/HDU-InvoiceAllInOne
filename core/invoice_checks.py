"""Number-based duplicate checks shared by loading and output paths."""
from models.invoice import Invoice


MISSING_NUMBER_MESSAGE = "未识别发票号码，无法查重，禁止输出；请重新识别或核对原票"


def missing_number_messages(entries: list[tuple[Invoice, str]]) -> list[str]:
    return [f"{MISSING_NUMBER_MESSAGE}\n位置：{location}"
            for invoice, location in entries if invoice.unique_key is None]


def duplicate_messages(entries: list[tuple[Invoice, str]]) -> list[str]:
    seen = {}
    messages = []
    for invoice, location in entries:
        number = invoice.unique_key
        if number is None:
            continue
        if number in seen:
            messages.append(f"重复发票号码：{number}\n已有位置：{seen[number]}\n重复位置：{location}")
        else:
            seen[number] = location
    return messages
