"""Directory identities and natural ordering shared by both invoice views."""
from datetime import date
from pathlib import Path
import re


def natural_key(value):
    return tuple((1, int(part)) if part.isdigit() else (0, part.casefold())
                 for part in re.split(r"(\d+)", str(value)))


def stack_invoice_paths(stack_dir: Path, filename: str) -> tuple[Path, ...]:
    return tuple(stack_dir / folder / filename for folder in ("发票", "发票文件"))


def folder_metadata(folder: Path):
    match = re.match(r"^(\d{4})年(\d{1,2})月(\d{1,2})日报销第(\d+)叠", folder.name)
    if not match:
        return None
    year, month, day, index = map(int, match.groups())
    try:
        date(year, month, day)
    except ValueError:
        return None
    if index < 1:
        return None
    return f"{year}年{month:02}月{day:02}日", index
