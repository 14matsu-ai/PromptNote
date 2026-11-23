from argparse import ArgumentParser
from contextlib import closing
from pathlib import Path
import shutil
import sqlite3
import sys
from tempfile import TemporaryDirectory

from PySide6.QtCore import QStandardPaths
from PySide6.QtGui import QPalette, QColor, QFont
from PySide6.QtWidgets import QApplication, QMessageBox

from .i18n import DEFAULT_LANGUAGE, preferred_language, set_ui_language, tr
from .library import Library, dictionary_path_for
from .theme import DARK
from .window import MainWindow


def _publish_migrated_file(staged: Path, destination: Path):
    # Publish only complete files without replacing data from another launch.
    try:
        if sys.platform == "win32":
            staged.rename(destination)
        else:
            destination.hardlink_to(staged)
    except FileExistsError:
        pass


def _snapshot_database(source: Path, snapshot: Path):
    with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)) as original:
        with closing(sqlite3.connect(snapshot)) as backup:
            original.backup(backup)


def _migrate_legacy_data(source: Path, destination: Path):
    if destination.exists() or not source.is_file():
        return

    profiles = destination.parent / "profiles"
    old_profiles = source.parent / "profiles"
    with TemporaryDirectory(prefix=".migration-", dir=destination.parent) as directory:
        staging = Path(directory)
        snapshot = staging / destination.name
        _snapshot_database(source, snapshot)

        old_dictionary = dictionary_path_for(source)
        dictionary = dictionary_path_for(destination)
        if old_dictionary.is_file() and not dictionary.exists():
            staged_dictionary = staging / dictionary.name
            _snapshot_database(old_dictionary, staged_dictionary)
            _publish_migrated_file(staged_dictionary, dictionary)

        for original_profile in old_profiles.glob("*.json"):
            target_profile = profiles / original_profile.name
            if original_profile.is_file() and not target_profile.exists():
                profiles.mkdir(exist_ok=True)
                staged_profile = staging / original_profile.name
                shutil.copyfile(original_profile, staged_profile)
                _publish_migrated_file(staged_profile, target_profile)

        _publish_migrated_file(snapshot, destination)


def main(argv=None):
    parser = ArgumentParser(prog="promptnote")
    parser.add_argument("--database", type=Path, help="Open a specific PromptNote SQLite library.")
    args = parser.parse_args(argv)
    app = QApplication([sys.argv[0]])
    app.setApplicationName("PromptNote")
    app.setStyle("Fusion")
    app.setFont(QFont("Segoe UI", 10))
    palette = app.palette()
    palette.setColor(QPalette.ColorRole.Window, QColor("#171d25"))
    palette.setColor(QPalette.ColorRole.WindowText, QColor("#e2e9f2"))
    palette.setColor(QPalette.ColorRole.Highlight, QColor("#396078"))
    palette.setColor(QPalette.ColorRole.Base, QColor("#131b25"))
    palette.setColor(QPalette.ColorRole.Text, QColor("#e2e9f2"))
    palette.setColor(QPalette.ColorRole.ButtonText, QColor("#e2e9f2"))
    app.setPalette(palette)
    app.setStyleSheet(DARK)
    legacy_root = Path(QStandardPaths.writableLocation(QStandardPaths.StandardLocation.AppLocalDataLocation))
    legacy_library = legacy_root / "library.sqlite3"
    app_root = Path(__file__).resolve().parents[1]
    portable = args.database is None and (app_root / "Start-PromptNote.bat").is_file()
    default_library = app_root / "data" / legacy_library.name if portable else legacy_library
    path = (args.database or default_library).resolve()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        if portable:
            _migrate_legacy_data(legacy_library, path)
        library = Library(path, timeout=0.25)
    except Exception as error:
        set_ui_language(app, DEFAULT_LANGUAGE)
        QMessageBox.critical(None, tr("Could not open PromptNote library"), f"{path}\n\n{error}")
        return 1
    set_ui_language(app, preferred_language(library.settings()))
    window = MainWindow(library, path)
    window.show()
    window.load_tag_catalog()
    try:
        return app.exec()
    finally:
        window.thread_pool.waitForDone()
        library.close()
