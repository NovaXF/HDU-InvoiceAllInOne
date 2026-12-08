"""Open a file's location using the system file manager."""
from pathlib import Path
import subprocess
import sys

from PySide6.QtCore import QUrl
from PySide6.QtGui import QDesktopServices


def reveal_file(path: Path) -> None:
    target = path.resolve()
    if not target.is_file():
        raise FileNotFoundError(f"找不到文件：{path}")
    if sys.platform == "win32":
        subprocess.Popen(f'explorer.exe /select,"{target}"')
    elif not QDesktopServices.openUrl(QUrl.fromLocalFile(str(target.parent))):
        raise OSError(f"无法打开目录：{target.parent}")
