from pathlib import Path

from PySide6.QtCore import Qt


PROMPT_SUFFIXES = {".txt", ".md", ".json"}
THUMBNAIL_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif"}


def dropped_local_file(event):
    urls = event.mimeData().urls()
    if len(urls) == 1 and urls[0].isLocalFile() and event.possibleActions() & Qt.DropAction.CopyAction:
        path = Path(urls[0].toLocalFile())
        try:
            if path.is_file():
                return path
        except OSError:
            pass
    return None


def accept_file_drop(event):
    event.setDropAction(Qt.DropAction.CopyAction)
    event.accept()
