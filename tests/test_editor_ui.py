from contextlib import closing
import os
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
from time import monotonic

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6")
from PySide6.QtCore import QEvent, QMimeData, QPoint, QPointF, QTimer, QUrl, Qt
from PySide6.QtGui import (QColor, QContextMenuEvent, QDragEnterEvent, QDragLeaveEvent, QDragMoveEvent, QDropEvent, QFont, QIcon, QImage, QMouseEvent, QPixmap,
                           QTextCharFormat, QTextCursor, QWheelEvent)
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog, QDialogButtonBox, QLabel, QMenu, QMessageBox, QToolButton, QToolTip

from promptnote.app import _migrate_legacy_data
from promptnote.browser import PAGE_SIZE, ROLE, THUMBNAIL_ROLE, TILE_IMAGE
from promptnote.core.ast import Kind
from promptnote.core.expansion import Sampler
from promptnote.core.semantic import SEMANTIC_COLORS
from promptnote.core.tag_colors import BODY_PART_COLOR, NAMED_COLORS
from promptnote.dialogs import AssetDialog, CustomRuleDialog, SettingsDialog, ThumbnailDialog, dialog_buttons
from promptnote.editor import PromptEditor
from promptnote.i18n import preferred_language, set_ui_language
from promptnote.library import Asset, Library, Prompt
from promptnote.theme import DARK
from promptnote.window import MainWindow


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def window(app, tmp_path):
    path = tmp_path / "ui.sqlite3"
    library = Library(path)
    workbench = MainWindow(library, path)
    workbench.show()
    QTest.qWait(30)
    yield workbench
    workbench.thread_pool.waitForDone()
    workbench._confirm_leave = lambda: True
    workbench.close()
    library.close()


def wait_for(predicate):
    deadline = monotonic() + 3
    while not predicate() and monotonic() < deadline:
        QTest.qWait(30)
    assert predicate()


def send_wheel(widget, delta, modifiers):
    viewport = widget.viewport() if hasattr(widget, "viewport") else widget
    position = viewport.rect().center()
    event = QWheelEvent(QPointF(position), QPointF(viewport.mapToGlobal(position)), QPoint(), QPoint(0, delta),
                        Qt.MouseButton.NoButton, modifiers, Qt.ScrollPhase.NoScrollPhase, False)
    QApplication.sendEvent(viewport, event)


def answer_unsaved(choice):
    deadline = monotonic() + 1

    def respond():
        dialog = QApplication.activeModalWidget()
        action = dialog.button(choice) if isinstance(dialog, QMessageBox) else None
        if action is not None:
            action.click()
        elif monotonic() < deadline:
            QTimer.singleShot(10, respond)

    QTimer.singleShot(0, respond)


def drop_local_file(widget, path, point=None, *, move_from=None):
    point = widget.rect().center() if point is None else point
    mime = QMimeData()
    mime.setUrls([QUrl.fromLocalFile(str(path))])
    actions = Qt.DropAction.CopyAction | Qt.DropAction.MoveAction
    args = (actions, mime, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
    start = point if move_from is None else move_from
    enter = QDragEnterEvent(start, *args)
    QApplication.sendEvent(widget, enter)
    if not enter.isAccepted():
        return False
    for position in (start, point) if move_from is not None else (point,):
        move = QDragMoveEvent(position, *args)
        QApplication.sendEvent(widget, move)
    if not move.isAccepted():
        QApplication.sendEvent(widget, QDragLeaveEvent())
        return False
    drop = QDropEvent(QPointF(point), *args)
    QApplication.sendEvent(widget, drop)
    assert drop.dropAction() == Qt.DropAction.CopyAction
    QApplication.processEvents()
    return drop.isAccepted()


def test_japanese_default_and_english_setting(app, tmp_path, monkeypatch):
    path = tmp_path / "locale.sqlite3"
    library = Library(path)
    active_window = None
    try:
        assert preferred_language(library.settings()) == "ja"
        set_ui_language(app, preferred_language(library.settings()))
        active_window = MainWindow(library, path)
        active_window.show()
        assert active_window.view_menu.title() == "表示(&V)"
        assert active_window.panel_actions["library"].text() == "ライブラリ"
        assert active_window.panel_actions["assets"].text() == "入力補助"
        assert active_window.positive.placeholderText() == "ポジティブプロンプトを入力…"
        assert active_window.inspector.tabText(0) == "診断"
        assert active_window.asset_list.count() == 0
        assert "「登録」" in active_window.asset_empty.text()
        help_button = active_window.findChild(QToolButton, "InputAidHelp")
        assert help_button.text() == "?"
        assert (help_button.width(), help_button.height()) == (16, 16)
        assert help_button.accessibleName() == "入力補助の使い方"
        help_button.click()
        try:
            assert "「登録」" in QToolTip.text()
            assert "ダブルクリック" in QToolTip.text()
        finally:
            QToolTip.hideText()

        favorite = library.save_asset(Asset(name="smile preset", favorite=1))
        active_window.asset_filter.setCurrentIndex(active_window.asset_filter.findData("Favorites"))
        assert active_window.asset_filter.currentText() == "お気に入り"
        assert active_window.asset_list.count() == 1
        assert active_window.asset_list.item(0).data(Qt.ItemDataRole.UserRole)["id"] == favorite

        def register_asset(dialog):
            dialog.name.setText("Example")
            dialog.kind.setCurrentIndex(dialog.kind.findData("Character"))
            assert dialog.kind.currentText() == "キャラクター"
            assert dialog.category.currentData() == "character"
            dialog.category.setCurrentIndex(dialog.category.findData("expression"))
            dialog.accept()
            return dialog.result()

        active_window.asset_filter.setCurrentIndex(active_window.asset_filter.findData("All Entries"))
        with monkeypatch.context() as asset_flow:
            asset_flow.setattr(AssetDialog, "exec", register_asset)
            active_window.edit_asset()
        rows = [active_window.asset_list.item(i).data(Qt.ItemDataRole.UserRole)
                for i in range(active_window.asset_list.count())]
        added = next(row for row in rows if row["name"] == "Example")
        assert (added["type"], added["category"]) == ("Character", "expression")

        active_window.positive.replace_source("smile,blue eyes")
        active_window.check_prompt()
        item = active_window.diagnostics.topLevelItem(0)
        assert item.text(0) == "ポジティブ"
        assert item.text(2) == "ANIMA-COMMA-SPACE"
        assert "半角スペース" in item.text(3)

        active_window.positive.replace_source("{smile|angry}")
        active_window.sampler.setCurrentIndex(active_window.sampler.findData(Sampler.COMBINATORIAL.value))
        assert active_window.sampler.currentText() == "全組み合わせ"
        active_window.run_expansion()
        wait_for(lambda: active_window.result_picker.count() == 2)
        assert active_window.result_picker.itemText(0) == "結果 1"
        assert "ポジティブ\nsmile" in active_window.expansion_text.toPlainText()

        def choose_english(dialog):
            assert dialog.language.currentText() == "日本語"
            assert dialog.windowTitle() == "PromptNote の設定"
            buttons = dialog_buttons(dialog)
            assert "キャンセル" in buttons.button(QDialogButtonBox.StandardButton.Cancel).text()
            dialog.language.setCurrentIndex(dialog.language.findData("en"))
            assert dialog.language.currentText() == "English"
            dialog.accept()
            return QDialog.DialogCode.Accepted

        monkeypatch.setattr(SettingsDialog, "exec", choose_english)
        active_window.open_settings()
        assert "次回起動時" in active_window.statusBar().currentMessage()
        assert library.settings()["ui_language"] == "en"
        active_window.save_current_prompt()
        active_window.close()

        set_ui_language(app, preferred_language(library.settings()))
        active_window = MainWindow(library, path)
        assert active_window.view_menu.title() == "&View"
        assert active_window.panel_actions["library"].text() == "Library"
        assert active_window.panel_actions["assets"].text() == "Input Aids"
        help_button = active_window.findChild(QToolButton, "InputAidHelp")
        assert "Double-click" in help_button.toolTip()
        assert active_window.positive.placeholderText() == "Write a positive prompt…"
    finally:
        if active_window is not None:
            active_window.thread_pool.waitForDone()
            active_window._confirm_leave = lambda: True
            active_window.close()
        library.close()
        set_ui_language(app, "en")


def test_library_prompt_rows_are_compact(window):
    window.library.save_prompt(Prompt(title="Saved prompt"))
    window.refresh_library()
    window.library.save_asset(Asset(name="Saved asset"))
    window.refresh_assets()
    window.prompt_list.setStyleSheet(DARK)
    window.asset_list.setStyleSheet(DARK)
    prompt_height = window.prompt_list.sizeHintForRow(0)
    asset_height = window.asset_list.sizeHintForRow(0)
    assert window.prompt_list.fontMetrics().height() <= prompt_height < asset_height


def test_prompt_tab_actions_and_details_preserve_saved_metadata(window, monkeypatch):
    original = Prompt(title="Portrait", folder="People", tags="Night", model="sdxl", rating=2,
                      notes="old notes\r\nsecond line", remark1="previous setup", remark2="previous model",
                      positive="portrait\r\nsmile", negative="blur, grain")
    identifier = window.library.save_prompt(original)
    assert window._open_library_prompt(identifier)
    labels = {label.buddy(): label for label in window.editor_panel.findChildren(QLabel) if label.buddy()}
    for field, name in ((window.title_edit, "Prompt title"), (window.folder_picker, "Folder"),
                        (window.tags_edit, "Tags")):
        assert labels[field].text() == name and labels[field].isVisible()
    tabs = window.editors_tabs
    assert [tabs.tabText(index) for index in range(tabs.count())] == ["Positive", "Negative", "Details"]
    actions = tabs.cornerWidget(Qt.Corner.TopRightCorner).layout()
    assert actions.itemAt(0).widget() is window.copy_prompt_button
    assert actions.itemAt(1).widget() is window.save_prompt_button
    assert window.copy_prompt_button.objectName() == "CopyPrompt"

    copied = []
    monkeypatch.setattr("promptnote.window.copy_browser_text", copied.append)
    window.positive.select_offsets(0, 4)
    window.copy_prompt_button.click()
    tabs.setCurrentWidget(window.negative)
    window.copy_prompt_button.click()
    tabs.setCurrentWidget(window.details_page)
    window.copy_prompt_button.click()
    assert copied == [original.positive, original.negative, original.negative]
    assert window.rating_edit.value() == 2
    assert window.notes_edit.toPlainText() == "old notes\nsecond line"

    window.rating_edit.setValue(4)
    assert window.isWindowModified() and window.library.get_prompt(identifier).rating == 2
    window.save_prompt_button.click()
    assert window.library.get_prompt(identifier).notes == original.notes
    window.notes_edit.setPlainText("new details")
    assert window.isWindowModified()
    window.save_prompt_button.click()
    saved = window.library.get_prompt(identifier)
    assert (saved.rating, saved.notes) == (4, "new details")
    assert (saved.remark1, saved.remark2) == (original.remark1, original.remark2)
    assert window.model.id == saved.model == "sdxl"
    window.new_prompt()
    assert not window.notes_edit.toPlainText() and window.rating_edit.value() == 0


def test_browser_tag_sidebar_counts_and_filters_saved_prompt_tags(window):
    first = window.library.save_prompt(Prompt(title="One", folder="Scenes", tags="Night, night、Street", favorite=1))
    second = window.library.save_prompt(Prompt(title="Two", folder="Other", tags="Night"))
    window.library.save_prompt(Prompt(title="Three", folder="Scenes", tags="Night sky"))
    window.library.save_prompt(Prompt(title="Four", positive="Night"))
    window.browser_button.click()
    browser = window.browser
    assert browser.tag_list.isVisible()
    assert browser.location.text() == "All Prompts" and not browser.up.isEnabled()
    night = next(browser.tag_list.item(index) for index in range(browser.tag_list.count())
                 if browser.tag_list.item(index).data(ROLE) == "night")
    assert night.text() == "Night  ·  2"
    browser.tag_list.setCurrentItem(night)
    assert {browser.grid.item(index).data(ROLE) for index in range(browser.grid.count())} == {
        ("prompt", first), ("prompt", second),
    }
    browser.favorites.setChecked(True)
    assert browser.grid.count() == 1 and browser.grid.item(0).data(ROLE) == ("prompt", first)
    browser.tag_list.setCurrentRow(0)
    browser.favorites.setChecked(False)
    assert browser.grid.count() > 2


def test_save_shortcuts_save_prompt_then_revision(window):
    window.activateWindow()
    window.positive.setFocus()
    window.positive.replace_raw(0, 0, "blue eyes")
    QTest.keyClick(window.positive, Qt.Key.Key_S, Qt.KeyboardModifier.ControlModifier)
    identifier = window.active_prompt.id
    assert window.library.get_prompt(identifier).positive == "blue eyes"
    assert not window.library.revisions(identifier)
    QTest.keyClick(window.positive, Qt.Key.Key_S,
                   Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier)
    assert len(window.library.revisions(identifier)) == 1


def test_custom_check_rules_can_be_added_edited_and_applied(window, monkeypatch):
    def add_rule(dialog):
        dialog.name.setText("Old spelling")
        dialog.mode.setCurrentIndex(dialog.mode.findData(True))
        dialog.pattern.setText("[")
        dialog.accept()
        assert dialog.result() != QDialog.DialogCode.Accepted
        assert dialog.error.text()
        dialog.pattern.setText(r"\bbad tag\b")
        dialog.message.setText("Use the preferred spelling")
        dialog.accept()
        return dialog.result()

    def add_in_settings(dialog):
        dialog.add_rule.click()
        assert dialog.rule_list.currentItem().text() == "Old spelling"
        dialog.level.setCurrentIndex(dialog.level.findData("Error"))
        dialog.accept()
        return dialog.result()

    monkeypatch.setattr(CustomRuleDialog, "exec", add_rule)
    monkeypatch.setattr(SettingsDialog, "exec", add_in_settings)
    window.open_settings()
    key, = window.library.settings()["custom_lint_rules"]
    window.positive.replace_source("😀\r\nBAD TAG, ok")
    window.negative.replace_source("bad tag")
    window.check_prompt()
    positive, negative = (next(finding for finding in editor.findings if finding.rule_id == key)
                          for editor in window.editors)
    assert (positive.start, positive.end, positive.severity, positive.message) == (
        3, 10, "Error", "Use the preferred spelling",
    )
    assert (negative.start, negative.end) == (0, 7)
    assert "Use the preferred spelling" in window.positive.hover_at(3)[-1]

    window._disable_rule(key)
    assert all(finding.rule_id != key for editor in window.editors for finding in editor.findings)

    def edit_rule(dialog):
        assert dialog.pattern.text() == r"\bbad tag\b"
        dialog.name.setText("Literal brackets")
        dialog.mode.setCurrentIndex(dialog.mode.findData(False))
        dialog.pattern.setText("[x]")
        dialog.match_case.setChecked(True)
        dialog.message.clear()
        dialog.accept()
        return dialog.result()

    def edit_in_settings(dialog):
        assert dialog.rule_list.currentItem().data(Qt.ItemDataRole.UserRole) == key
        assert dialog.level.currentData() == "Off"
        dialog.edit_rule.click()
        dialog.level.setCurrentIndex(dialog.level.findData("Default"))
        dialog.accept()
        return dialog.result()

    monkeypatch.setattr(CustomRuleDialog, "exec", edit_rule)
    monkeypatch.setattr(SettingsDialog, "exec", edit_in_settings)
    window.open_settings(key)
    assert list(window.library.settings()["custom_lint_rules"]) == [key]
    window.positive.replace_source("[X], [x], x")
    window.analyze()
    finding, = [entry for entry in window.positive.findings if entry.rule_id == key]
    assert (finding.start, finding.end, finding.severity, finding.message) == (5, 8, "Warning", "Literal brackets")

    settings = SettingsDialog(window, window.library.settings(), key)
    settings.remove_rule.click()
    settings.accept()
    assert settings.settings["custom_lint_rules"] == {}


def test_portable_migration_copies_live_library_once(tmp_path):
    source = tmp_path / "Old library" / "library.sqlite3"
    source.parent.mkdir()
    profiles = source.parent / "profiles"
    profiles.mkdir()
    (profiles / "custom.json").write_text("{}", encoding="utf-8")
    # Exercise atomic renames in the same workspace as a local portable launch.
    with TemporaryDirectory(dir=Path(__file__).resolve().parents[1]) as directory, closing(Library(source)) as original:
        app_folder = Path(directory)
        portable_root = app_folder / "data"
        portable_root.mkdir()
        destination = portable_root / source.name
        identifier = original.save_prompt(Prompt(title="Carry over", positive="smile"), snapshot=True)
        original.set_prompt_thumbnail(identifier, b"thumbnail")
        original.save_settings({"show_line_numbers": True})
        original.import_tags([["my_imported_tag", "0"]], "my_tags.csv")
        assert source.with_suffix(".sqlite3-wal").is_file()
        _migrate_legacy_data(source, destination)

        moved_app = shutil.copytree(app_folder, tmp_path / "Moved PromptNote")
        destination = moved_app / "data" / source.name
        assert (destination.parent / "profiles" / "custom.json").read_text(encoding="utf-8") == "{}"
        with closing(Library(destination)) as portable:
            assert portable.get_prompt(identifier).positive == "smile"
            assert portable.prompt_thumbnails([identifier]) == {identifier: b"thumbnail"}
            assert portable.settings()["show_line_numbers"]
            assert portable.revisions(identifier)
            assert portable.search_assets("my_imported_tag", completion=True)
            portable.save_settings({"show_line_numbers": False})
            _migrate_legacy_data(source, destination)
            assert not portable.settings()["show_line_numbers"]
            assert original.settings()["show_line_numbers"]


def test_unsaved_edits_stay_in_editor_until_user_chooses_save_or_discard(window):
    first = window.library.save_prompt(Prompt(title="Original", positive="protect this prompt"))
    second = window.library.save_prompt(Prompt(title="Another", positive="smile"))
    assert window._open_library_prompt(first)
    window.positive.replace_source("")
    assert window.isWindowModified()
    QTest.qWait(1100)
    assert window.library.get_prompt(first).positive == "protect this prompt"

    item = next(window.prompt_list.item(row) for row in range(window.prompt_list.count())
                if window.prompt_list.item(row).data(ROLE) == second)
    answer_unsaved(QMessageBox.StandardButton.Cancel)
    window.prompt_list.setCurrentItem(item)
    assert window.prompt_list.currentItem().data(ROLE) == first
    assert window.positive.raw == "" and window.isWindowModified()
    window.positive.undo()
    assert not window.isWindowModified()
    window.positive.redo()
    assert window.isWindowModified()

    answer_unsaved(QMessageBox.StandardButton.Discard)
    assert window._open_library_prompt(second)
    assert window.positive.raw == "smile" and not window.isWindowModified()
    assert window.library.get_prompt(first).positive == "protect this prompt"

    window.positive.replace_source("saved by choice")
    answer_unsaved(QMessageBox.StandardButton.Save)
    assert window._open_library_prompt(first)
    assert window.library.get_prompt(second).positive == "saved by choice"


def test_prompt_file_drops_open_unsaved_drafts_and_respect_cancel(window, tmp_path):
    text = tmp_path / "夕暮れ.txt"
    text.write_bytes(b"blue eyes\r\nsmile")
    prompt = tmp_path / "scene.json"
    prompt.write_text(
        '{"title":"Story","positive":"coast","negative":"blur","folder":"Ideas/Grid",'
        '"runtime":"a1111-dp","remark2":"New model"}', encoding="utf-8",
    )
    window.browser_button.click()
    assert drop_local_file(window.browser.grid.viewport(), text)
    assert window.positive.raw == "blue eyes\r\nsmile"
    assert window.active_prompt.id is None and window.isWindowModified()
    assert not window.library.search_prompts()

    window.toggle_editor_window()
    answer_unsaved(QMessageBox.StandardButton.Cancel)
    assert drop_local_file(window.negative.viewport(), prompt)
    assert window.positive.raw == "blue eyes\r\nsmile"
    answer_unsaved(QMessageBox.StandardButton.Discard)
    assert drop_local_file(window.negative.viewport(), prompt)
    assert window.positive.raw == "coast" and window.negative.raw == "blur"
    assert window.folder_picker.currentText() == "Ideas/Grid"
    assert window.active_prompt.remark1 == window.runtime.name
    assert window.active_prompt.remark2 == "New model"
    assert window.main_views.currentWidget() is window.browser
    assert window.editor_window.isWindowModified()
    assert not window.library.search_prompts()


def test_image_drop_on_prompt_card_confirms_or_uses_setting(window, tmp_path):
    identifier = window.library.save_prompt(Prompt(title="Portrait", positive="smile"))
    filename = tmp_path / "image.PNG"
    image = QImage(320, 160, QImage.Format.Format_RGB32)
    image.fill(QColor("#319777"))
    assert image.save(str(filename), "PNG")
    window.browser_button.click()
    grid = window.browser.grid
    grid.doItemsLayout()

    def card_center():
        card = next(grid.item(row) for row in range(grid.count()) if grid.item(row).data(ROLE) == ("prompt", identifier))
        return grid.visualItemRect(card).center()

    empty = grid.viewport().rect().bottomRight()
    assert not drop_local_file(grid.viewport(), filename, empty)
    answer_unsaved(QMessageBox.StandardButton.No)
    assert drop_local_file(grid.viewport(), filename, card_center())
    assert not window.library.prompt_thumbnails([identifier])
    answer_unsaved(QMessageBox.StandardButton.Yes)
    viewport = grid.viewport()
    assert drop_local_file(window.windowHandle(), filename, viewport.mapTo(window, card_center()),
                           move_from=viewport.mapTo(window, empty))
    original = window.library.prompt_thumbnails([identifier])[identifier]

    dialog = SettingsDialog(window, window.preferences)
    assert dialog.confirm_thumbnail_drop.isChecked()
    dialog.confirm_thumbnail_drop.setChecked(False)
    dialog.accept()
    window.preferences = dialog.settings
    image.fill(QColor("#a84b6d"))
    assert image.save(str(filename), "PNG")
    grid.doItemsLayout()
    assert drop_local_file(grid.viewport(), filename, card_center())
    assert window.library.prompt_thumbnails([identifier])[identifier] != original
    assert window.library.get_prompt(identifier).positive == "smile"


def test_folder_cover_from_card_and_tree_with_configurable_corner_icon(window, tmp_path):
    path = ("背景", "街")
    identifier = window.library.save_prompt(Prompt(title="Evening", folder="/".join(path)))
    filename = tmp_path / "folder-cover.png"
    cover = QImage(160, 240, QImage.Format.Format_RGB32)
    cover.fill(QColor("#319777"))
    assert cover.save(str(filename), "PNG")

    browser = window.browser
    icon = QPixmap(120, 120)
    icon.fill(QColor("#e6bb51"))
    browser.folder_icon = QIcon(icon)
    window.browser_button.click()
    parent = browser.tree.topLevelItem(0).child(1)
    browser.tree.setCurrentItem(parent)
    browser.thumbnail_mode.setCurrentIndex(browser.thumbnail_mode.findData("fill"))
    grid = browser.grid

    def folder_card():
        grid.doItemsLayout()
        card = grid.item(0)
        assert card.data(ROLE) == ("folder", path)
        return card

    answer_unsaved(QMessageBox.StandardButton.Yes)
    assert drop_local_file(grid.viewport(), filename, grid.visualItemRect(folder_card()).center())
    assert window.library.folder_thumbnails([path])[path]
    assert not window.library.prompt_thumbnails([identifier])
    assert folder_card().data(THUMBNAIL_ROLE).toImage().pixelColor(0, 0) == QColor("#319777")

    def rendered_pixel(x, y):
        origin = grid.visualItemRect(folder_card()).topLeft()
        image = grid.viewport().grab().toImage()
        scale = image.devicePixelRatio()
        return image.pixelColor(round((origin.x() + x) * scale), round((origin.y() + y) * scale))

    lower = TILE_IMAGE.height() - 9
    assert rendered_pixel(8, lower) == QColor("#e6bb51")
    assert rendered_pixel(TILE_IMAGE.width() // 2, TILE_IMAGE.height() // 2) == QColor("#319777")

    settings = SettingsDialog(window, window.preferences)
    preset, scale = settings.folder_icon_sizes["badge"]
    assert not scale.isEnabled()
    preset.setCurrentIndex(preset.findData("custom"))
    assert scale.isEnabled() and (scale.minimum(), scale.maximum()) == (25, 300)
    scale.setValue(200)
    settings.folder_icon_margins["left"].setValue(12)
    settings.confirm_thumbnail_drop.setChecked(False)
    settings.accept()
    window.preferences = settings.settings
    window._apply_preferences()
    assert rendered_pixel(8, lower) == QColor("#319777")
    assert rendered_pixel(23, lower) == QColor("#e6bb51")

    cover.fill(QColor("#5977b0"))
    assert cover.save(str(filename), "PNG")
    folder = parent.child(0)
    browser.tree.scrollToItem(folder)
    assert drop_local_file(browser.tree.viewport(), filename, browser.tree.visualItemRect(folder).center(),
                           move_from=browser.tree.viewport().rect().bottomRight())
    assert folder_card().data(THUMBNAIL_ROLE).toImage().pixelColor(0, 0) == QColor("#5977b0")
    window._set_thumbnail(path, remove=True)
    assert folder_card().data(THUMBNAIL_ROLE) is None
    assert not window.library.folder_thumbnails([path])

    prompt_image = filename.read_bytes()
    window.library.set_prompt_thumbnail(identifier, prompt_image)
    window._use_thumbnail_for_folder(identifier, prompt_image)
    assert window.library.folder_thumbnails([path])[path] == prompt_image
    window.preferences["show_folder_badge"] = False
    window._apply_preferences()
    assert rendered_pixel(23, lower) == QColor("#5977b0")


def test_folder_choice_and_optional_line_numbers(window):
    window.library.save_prompt(Prompt(title="First", folder="Characters"))
    window.library.save_prompt(Prompt(title="Second", folder="Scenes/City"))
    window.refresh_library()
    assert [window.folder_picker.itemText(index) for index in range(window.folder_picker.count())] == ["", "Characters", "Scenes/City"]
    window.folder_picker.setFocus()
    send_wheel(window.folder_picker, -120, Qt.KeyboardModifier.NoModifier)
    assert window.folder_picker.currentText() == "Characters"
    window.folder_edit.setText("New/Folder")
    window.library.save_prompt(Prompt(title="Third", folder="References"))
    window.refresh_library()
    assert window.folder_picker.currentText() == "New/Folder"
    assert window.save_current_prompt()
    assert window.library.get_prompt(window.active_prompt.id).folder == "New/Folder"

    editor = window.positive
    assert editor.line_number_area.isHidden()
    settings = SettingsDialog(window, window.preferences)
    settings.line_numbers.setChecked(True)
    settings.accept()
    window.preferences = settings.settings
    window._apply_preferences()
    assert editor.line_number_area.isVisible()
    narrow = editor.line_number_area.width()
    editor.load_source("line\n" * 124)
    assert editor.line_number_area.width() > narrow
    assert editor.line_number_area.geometry().right() + 1 == editor.viewport().geometry().left()
    window.toggle_editor_window()
    assert editor.line_number_area.isVisible()
    assert not editor.line_number_area.grab().isNull()


def test_detached_editor_keeps_browser_open_and_returns_the_same_editor(window):
    identifier = window.library.save_prompt(Prompt(title="Portrait", positive="blue eyes"))
    editor = window.positive
    window.detach_editor_button.click()
    detached = window.editor_window
    assert detached.isWindow() and detached.isVisible() and window.isVisible()
    assert window.main_views.currentWidget() is window.browser
    assert editor.window() is detached and window.inspector.window() is detached
    assert window.save_prompt_button.window() is detached and window.copy_prompt_button.window() is detached
    window.browser_button.click()
    assert window.editor_placeholder.isVisible() and window.panels["assets"].isVisible()
    window.browser_button.click()
    assert window.main_views.currentWidget() is window.browser

    grid = window.browser.grid
    card = next(grid.item(row) for row in range(grid.count()) if grid.item(row).data(ROLE) == ("prompt", identifier))
    grid.setCurrentItem(card)
    QTest.keyClick(grid, Qt.Key.Key_Return)
    assert window.main_views.currentWidget() is window.browser
    assert editor.raw == "blue eyes"
    editor.replace_raw(len(editor.raw), len(editor.raw), ", long hair")
    selection = (editor.raw.index("long"), len(editor.raw))
    editor.select_offsets(*selection)
    QTest.mouseClick(editor.viewport(), Qt.MouseButton.BackButton)
    wait_for(window.isActiveWindow)
    assert grid.currentItem().data(ROLE) == ("prompt", identifier)
    QTest.mouseClick(grid.viewport(), Qt.MouseButton.ForwardButton)
    wait_for(editor.hasFocus)
    assert detached.isActiveWindow() and editor.selection_offsets() == selection
    assert window.library.get_prompt(identifier).positive == "blue eyes"
    QTest.keyClick(editor, Qt.Key.Key_S, Qt.KeyboardModifier.ControlModifier)
    assert window.library.get_prompt(identifier).positive == "blue eyes, long hair"
    QTest.keyClick(editor, Qt.Key.Key_F7)
    assert window.inspector.currentWidget() is window.diagnostics_page

    assert detached.close()
    assert not detached.isVisible() and editor.window() is window
    assert window.main_views.currentWidget() is window.layout_splitter
    assert editor.raw == "blue eyes, long hair" and editor.selection_offsets() == selection
    editor.undo()
    assert editor.raw == "blue eyes"
    window.detach_editor_action.trigger()
    assert window.editor_window is detached and detached.isVisible()


def test_closing_main_window_saves_edits_and_closes_detached_editor(window):
    window.toggle_editor_window()
    window.positive.replace_raw(0, 0, "red hair")
    answer_unsaved(QMessageBox.StandardButton.Save)
    assert window.close()
    assert not window.editor_window.isVisible()
    assert window.library.get_prompt(window.active_prompt.id).positive == "red hair"
    assert window.library.settings()["detached_editor_geometry"]


def test_browser_drags_and_copies_names_as_plain_text(window, monkeypatch):
    identifier = window.library.save_prompt(Prompt(title="夕暮れ", folder="背景/街並み", favorite=1))
    window.browser_button.click()
    browser = window.browser
    drags = []
    copies = []

    class CapturedDrag:
        def __init__(self, source):
            self.source = source

        def setMimeData(self, mime):
            self.mime = mime

        def exec(self, actions):
            drags.append((self.source, self.mime.text(), self.mime.hasUrls(), actions))

    monkeypatch.setattr("promptnote.browser.QDrag", CapturedDrag)
    monkeypatch.setattr("promptnote.browser.copy_browser_text", copies.append)

    def drag(view, point):
        viewport = view.viewport()
        left = Qt.MouseButton.LeftButton
        QTest.mousePress(viewport, left, pos=point)
        moved = point + QPoint(QApplication.startDragDistance() + 5, 0)
        event = QMouseEvent(QEvent.Type.MouseMove, QPointF(moved), QPointF(viewport.mapToGlobal(moved)),
                            Qt.MouseButton.NoButton, left, Qt.KeyboardModifier.NoModifier)
        QApplication.sendEvent(viewport, event)
        QTest.mouseRelease(viewport, left, pos=moved)

    root = browser.tree.topLevelItem(0)
    parent = next(root.child(i) for i in range(root.childCount()) if root.child(i).text(0) == "背景")
    folder = parent.child(0)
    browser.tree.setCurrentItem(folder)
    browser.tree.scrollToItem(folder)
    assert browser.tree.dragEnabled() and browser.grid.dragEnabled()
    drag(browser.tree, browser.tree.visualItemRect(folder).center())
    window.activateWindow()
    browser.tree.setFocus()
    wait_for(browser.tree.hasFocus)
    QTest.keyClick(browser.tree, Qt.Key.Key_C, Qt.KeyboardModifier.ControlModifier)

    browser.grid.setCurrentRow(0)
    assert browser.grid.currentItem().data(ROLE) == ("prompt", identifier)
    browser.grid.doItemsLayout()
    drag(browser.grid, browser.grid.visualItemRect(browser.grid.currentItem()).center())
    browser.grid.setFocus()
    QTest.keyClick(browser.grid, Qt.Key.Key_C, Qt.KeyboardModifier.ControlModifier)
    assert copies == ["街並み", "夕暮れ"]
    assert drags == [(browser.tree, "街並み", False, Qt.DropAction.CopyAction),
                     (browser.grid, "夕暮れ", False, Qt.DropAction.CopyAction)]


def test_mouse_history_returns_to_folder_and_live_editor(window, monkeypatch):
    identifier = window.library.save_prompt(Prompt(title="Featured", folder="Projects", positive="portrait"))
    window.browser_button.click()
    browser = window.browser
    root = browser.tree.topLevelItem(0)
    folder = next(root.child(i) for i in range(root.childCount()) if root.child(i).text(0) == "Projects")
    browser.tree.setCurrentItem(folder)
    browser.grid.setCurrentRow(0)
    QTest.keyClick(browser.grid, Qt.Key.Key_Return)
    assert window.main_views.currentWidget() is window.layout_splitter
    assert window.active_prompt.id == identifier
    window.positive.replace_source("edited portrait")
    window.positive.select_offsets(0, 6)
    monkeypatch.setattr(window, "_confirm_leave", lambda: pytest.fail("Changing views prompted to replace the draft"))

    QTest.mouseClick(window.positive.viewport(), Qt.MouseButton.BackButton)
    assert window.main_views.currentWidget() is browser
    assert browser.tree.currentItem() == folder
    assert browser.grid.currentItem().data(ROLE) == ("prompt", identifier)
    QTest.mouseClick(browser.tree.viewport(), Qt.MouseButton.BackButton)
    assert browser.tree.currentItem() == root
    QTest.mouseClick(browser.grid.viewport(), Qt.MouseButton.ForwardButton)
    assert browser.tree.currentItem() == folder
    browser.forward.click()
    assert window.main_views.currentWidget() is window.layout_splitter
    assert window.isWindowModified() and window.positive.raw == "edited portrait"
    assert window.positive.selection_offsets() == (0, 6)
    assert window.library.get_prompt(identifier).positive == "portrait"

    window.browser_button.click()
    QTest.mouseClick(browser.grid.viewport(), Qt.MouseButton.BackButton)
    assert window.main_views.currentWidget() is window.layout_splitter
    QTest.mouseClick(window.positive.viewport(), Qt.MouseButton.ForwardButton)
    assert window.main_views.currentWidget() is browser and browser.tree.currentItem() == folder


def test_browser_folders_paging_and_saved_thumbnails(window, tmp_path, monkeypatch):
    window.setStyleSheet(DARK)
    folder = "People/Characters"
    identifier = window.library.save_prompt(Prompt(title="Featured", folder=folder, positive="portrait"))
    jobs = 205
    for index in range(jobs):
        window.library.save_prompt(Prompt(title=f"Background {index}"))

    window.browser_button.click()
    browser = window.browser
    assert window.main_views.currentWidget() is browser
    assert browser.grid.gridSize().width() <= 115
    root = browser.tree.topLevelItem(0)
    row_height = browser.tree.visualItemRect(root.child(0)).height()
    assert 0 < row_height <= browser.tree.fontMetrics().height() + 5
    shown = set()
    while True:
        prompts = [browser.grid.item(i).data(ROLE) for i in range(browser.grid.count())
                   if browser.grid.item(i).data(ROLE)[0] == "prompt"]
        assert len(prompts) <= PAGE_SIZE
        shown.update(value for _, value in prompts)
        if not browser.next.isEnabled():
            break
        browser.next.click()
    assert len(shown) == jobs + 1
    browser.grid.setCurrentRow(1)
    last_page_selection = browser.grid.currentItem().data(ROLE)
    last_page = browser.page

    parent = next(root.child(i) for i in range(root.childCount()) if root.child(i).text(0) == "People")
    browser.tree.setCurrentItem(parent)
    assert browser.grid.item(0).text() == "Characters"
    browser.tree.setCurrentItem(parent.child(0))
    assert browser.grid.count() == 1
    assert browser.grid.item(0).data(ROLE) == ("prompt", identifier)
    QTest.mouseClick(browser.grid.viewport(), Qt.MouseButton.BackButton, pos=browser.grid.viewport().rect().center())
    assert browser.tree.currentItem() == parent
    QTest.mouseClick(browser.tree.viewport(), Qt.MouseButton.BackButton, pos=browser.tree.viewport().rect().center())
    assert browser.tree.currentItem() == root
    assert browser.page == last_page and browser.grid.currentItem().data(ROLE) == last_page_selection
    browser.forward.click()
    assert browser.tree.currentItem() == parent
    QTest.mouseClick(browser.grid.viewport(), Qt.MouseButton.ForwardButton, pos=browser.grid.viewport().rect().center())
    assert browser.tree.currentItem() == parent.child(0)
    assert not browser.forward.isEnabled()
    window.activateWindow()
    browser.grid.setFocus()
    QTest.keyClick(browser.grid, Qt.Key.Key_Left, Qt.KeyboardModifier.AltModifier)
    assert browser.tree.currentItem() == parent
    browser.tree.setCurrentItem(root)
    assert not browser.forward.isEnabled()
    browser.tree.setCurrentItem(parent.child(0))

    filename = tmp_path / "generated.png"
    image = QImage(512, 256, QImage.Format.Format_RGB32)
    image.fill(QColor("#319777"))
    assert image.save(str(filename))
    monkeypatch.setattr("promptnote.dialogs.QFileDialog.getOpenFileName", lambda *_: (str(filename), ""))

    def browse_for_thumbnail(dialog):
        dialog.browse.click()
        return dialog.result()

    monkeypatch.setattr(ThumbnailDialog, "exec", browse_for_thumbnail)
    window._set_thumbnail(identifier)
    filename.unlink()
    browser.refresh(identifier)
    thumbnail = QImage.fromData(window.library.prompt_thumbnails([identifier])[identifier])
    assert (thumbnail.width(), thumbnail.height()) == (256, 128)
    assert thumbnail.pixelColor(0, 0) == QColor("#319777")
    card = browser.grid.item(0)
    assert card.icon().pixmap(128, 96).toImage().pixelColor(0, 0) == QColor("#319777")
    browser.grid.doItemsLayout()
    frame_start = browser.grid.visualItemRect(card).topLeft()

    def rendered_pixel(x, y):
        image = browser.grid.viewport().grab().toImage()
        scale = image.devicePixelRatio()
        return image.pixelColor(round((frame_start.x() + x) * scale), round((frame_start.y() + y) * scale))

    center = TILE_IMAGE.width() // 2
    assert rendered_pixel(center, 5) == QColor("#111923")
    assert rendered_pixel(center, TILE_IMAGE.height() // 2) == QColor("#319777")
    browser.thumbnail_mode.setCurrentIndex(browser.thumbnail_mode.findData("fill"))
    assert rendered_pixel(center, 5) == QColor("#319777")
    browser.grid.setCurrentItem(card)
    QTest.keyClick(browser.grid, Qt.Key.Key_Return)
    assert window.active_prompt.id == identifier
    assert window.main_views.currentWidget() is window.layout_splitter
    window._set_thumbnail(identifier, remove=True)
    assert window.library.prompt_thumbnails([identifier]) == {}
    window.close()
    assert window.library.settings()["browser_thumbnail_mode"] == "fill"


def test_thumbnail_dialog_accepts_dropped_image_as_copy_and_allows_retry(window, tmp_path):
    malformed = tmp_path / "invalid.png"
    malformed.write_text("This is not a PNG.", encoding="utf-8")
    filename = tmp_path / "generated.png"
    image = QImage(320, 160, QImage.Format.Format_RGB32)
    image.fill(QColor("#319777"))
    assert image.save(str(filename))

    dialog = ThumbnailDialog(window)
    dialog.show()
    point = dialog.rect().center()
    actions = Qt.DropAction.MoveAction | Qt.DropAction.CopyAction

    def drop(path):
        data = QMimeData()
        data.setUrls([QUrl.fromLocalFile(str(path))])
        enter = QDragEnterEvent(point, actions, data, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
        QApplication.sendEvent(dialog, enter)
        event = QDropEvent(QPointF(point), actions, data, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
        QApplication.sendEvent(dialog, event)
        return event.isAccepted(), event.dropAction()

    assert not drop(tmp_path)[0]
    assert not drop(malformed)[0]
    assert dialog.isVisible() and dialog.error.isVisible()
    assert drop(filename) == (True, Qt.DropAction.CopyAction)
    assert dialog.result() == QDialog.DialogCode.Accepted and filename.exists()
    thumbnail = QImage.fromData(dialog.thumbnail)
    assert (thumbnail.width(), thumbnail.height()) == (256, 128)


def test_panels_can_be_hidden_and_reopened_by_their_commands(window):
    editor_width = window.work_splitter.widget(1).width()
    window.panel_actions["library"].trigger()
    assert window.panels["library"].isHidden()
    assert window.panels["assets"].isVisible()
    wait_for(lambda: window.work_splitter.widget(1).width() > editor_width)

    window.activateWindow()
    window.positive.setFocus()
    QTest.keyClick(window.positive, Qt.Key.Key_F, Qt.KeyboardModifier.ControlModifier)
    assert window.panels["library"].isVisible()
    wait_for(window.library_search.hasFocus)

    window.panel_actions["assets"].trigger()
    assert window.panels["assets"].isHidden()
    QTest.keyClick(window.library_search, Qt.Key.Key_F,
                   Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier)
    assert window.panels["assets"].isVisible()
    wait_for(window.asset_search.hasFocus)

    window.panel_actions["inspector"].trigger()
    assert window.panels["inspector"].isHidden()
    window.save_revision()
    assert window.panels["inspector"].isHidden()
    QTest.keyClick(window.asset_search, Qt.Key.Key_F7)
    assert window.panels["inspector"].isVisible()
    assert window.inspector.currentWidget() == window.diagnostics_page


def test_panel_visibility_and_width_survive_restart(window):
    window.work_splitter.setSizes((316, 660, 360))
    library_width = window.panels["library"].width()
    window_size = window.size()
    for action in window.panel_actions.values():
        action.trigger()
    assert all(panel.isHidden() for panel in window.panels.values())
    assert window.positive.isVisible()
    assert window.close()
    assert window.library.settings()["visible_panels"] == {"library": False, "assets": False, "inspector": False}

    reopened = MainWindow(window.library, window.path)
    reopened.resize(window_size)
    reopened.show()
    try:
        assert all(panel.isHidden() for panel in reopened.panels.values())
        assert all(not action.isChecked() for action in reopened.panel_actions.values())
        reopened.panel_actions["library"].trigger()
        wait_for(lambda: abs(reopened.panels["library"].width() - library_width) <= 2)

        next(action for action in reopened.view_menu.actions() if action.text() == "Reset Layout").trigger()
        assert all(panel.isVisible() for panel in reopened.panels.values())
        wait_for(lambda: reopened.panels["library"].width() < library_width)
    finally:
        reopened.close()


@pytest.mark.parametrize("near_bottom", [False, True])
def test_completion_popup_leaves_gap_around_editing_line(app, near_bottom):
    editor = PromptEditor("")
    editor.setStyleSheet("border: 1px solid gray; padding: 12px;")
    editor.resize(400, 110)
    area = app.primaryScreen().availableGeometry()
    top = area.bottom() - editor.height() - 14 if near_bottom else area.top() + 40
    editor.move(area.left() + 40, top)
    editor.show()
    try:
        editor.activateWindow()
        editor.setFocus()
        wait_for(editor.hasFocus)
        editor.load_source("tag\n" * 12 + "sm")
        editor.moveCursor(QTextCursor.MoveOperation.End)
        line = editor.cursorRect()
        line_top = editor.viewport().mapToGlobal(line.topLeft()).y()
        line_bottom = editor.viewport().mapToGlobal(line.bottomLeft()).y()

        rows = [{"name": f"smile {i}", "category_label": "Expression", "type": "Tag", "translation": ""}
                for i in range(12)]
        editor.show_completion(len(editor.raw) - 2, len(editor.raw), rows)
        popup = editor.completer.popup()
        wait_for(popup.isVisible)
        if near_bottom:
            assert popup.geometry().bottom() <= line_top - 5
        else:
            assert popup.geometry().top() >= line_bottom + 5
    finally:
        editor.close()


def test_editor_acceptance_and_revision_diff(window, monkeypatch):
    editor = window.positive
    raw = "masterpiece,best quality,1girl,blue eyes,long hair"
    editor.replace_source(raw)
    window.analyze()
    assert len(editor.findings) == 4
    editor_state = []

    def approve(parent, title, diff):
        editor_state.append(editor.raw)
        assert "+masterpiece, best quality, 1girl, blue eyes, long hair" in diff
        return True

    monkeypatch.setattr("promptnote.window.preview", approve)
    QTest.mouseClick(window.safe_button, Qt.MouseButton.LeftButton)
    assert editor_state == [raw]
    assert editor.raw == "masterpiece, best quality, 1girl, blue eyes, long hair"
    window.save_revision()
    editor.replace_source("smile, <lora:test:0.8>, {red|blue}\r\n<custom payload,escape>\\(")
    window.analyze()
    assert "Expression" in editor.hover_at(2)
    assert any(n.kind == Kind.CHOICE for n in editor.document_ast.walk())
    assert any(n.kind == Kind.LORA for n in editor.document_ast.walk())
    assert editor.highlighter.spans
    window.save_revision()
    assert "-masterpiece, best quality" in window.revision_diff.toPlainText()
    saved = window.library.get_prompt(window.active_prompt.id)
    assert saved.positive == editor.raw
    window.load_prompt(saved)
    assert editor.raw.endswith("\r\n<custom payload,escape>\\(")


def test_unicode_changes_weights_and_undo(window):
    editor = window.positive
    original = "smile\r\n🙂, blue eyes\rnote\u2028final\u00a0line"
    editor.load_source(original)
    editor.select_offsets(0, 5)
    editor.change_weight(1)
    assert editor.raw == "(smile:1.05)" + original[5:]
    editor.undo()
    assert editor.raw == original
    editor.redo()
    assert editor.raw == "(smile:1.05)" + original[5:]
    editor.replace_source(original)
    editor.select_offsets(5, 7)
    QTest.keyClick(editor, Qt.Key.Key_Delete)
    assert editor.raw == original[:5] + original[7:]
    editor.undo()
    assert editor.raw == original
    editor.redo()
    assert editor.raw == original[:5] + original[7:]
    editor.load_source(original)
    editor.replace_source(original.replace("\r\n", "\n"))
    assert editor.raw == original.replace("\r\n", "\n")
    editor.undo()
    assert editor.raw == original


def test_translation_completion_paired_insertion_expansion_and_freeze(window, monkeypatch):
    editor = window.positive
    window.activateWindow()
    editor.setFocus()
    editor.replace_source("笑顔")
    editor.moveCursor(QTextCursor.MoveOperation.End)
    window.complete(editor)
    wait_for(lambda: bool(editor.candidates))
    assert any(label.startswith("smile") for label in editor.candidates)
    QTest.keyClick(editor, Qt.Key.Key_Return)
    assert editor.raw == "smile, "
    assert editor.selection_offsets() == (7, 7)
    row_id = window.library.save_asset(Asset(type="Snippet", name="Paired", positive="city", negative="blurry"))
    row = next(row for row in window.library.search_assets("paired") if row["id"] == row_id)
    window.editors_tabs.setCurrentIndex(1)
    window.insert_asset(dict(row))
    assert editor.raw == "smile, city"
    assert window.negative.raw == "blurry"
    window.library.save_asset(Asset(type="Wildcard", name="expression", positive="smile\nangry"))
    editor.replace_source("{red|blue}, __expression__")
    window.save_current_prompt()
    window.seed.setText("66")
    window.run_expansion()
    wait_for(lambda: window.freeze_button.isEnabled())
    assert window._expanded_pair()[0] in ("red, smile", "red, angry", "blue, smile", "blue, angry")
    monkeypatch.setattr("promptnote.window.QInputDialog.getText", lambda *a, **kw: ("Frozen", True))
    window.freeze()
    assert window.active_prompt.title == "Frozen"
    assert "__expression__" not in editor.raw
    root = window.library.related(window.active_prompt.id)[0]["id"]
    assert window.library.get_prompt(root).positive == "{red|blue}, __expression__"
    assert window.library.connection.execute("SELECT expansion FROM prompt_relations").fetchone()[0].find('"seed": 66') >= 0


def test_check_prompt_and_underscore_cleanup(window, monkeypatch):
    window.load_prompt(Prompt(model="sdxl"))
    positive = window.positive
    raw = "long_hair,blue_eyes, score_7, __hair_color__, o_o"
    positive.replace_source(raw)
    window.negative.replace_source("smile,standing\n<lora:unfinished")
    window.analyze()
    assert all("COMMA" not in d.rule_id for editor in window.editors for d in editor.findings)
    positive.setFocus()
    QTest.keyClick(positive, Qt.Key.Key_F7)
    assert window.inspector.currentWidget() == window.diagnostics_page
    assert sum(d.rule_id == "ANIMA-COMMA-SPACE" for editor in window.editors for d in editor.findings) == 2
    assert any(d.rule_id == "PN001" for d in window.negative.findings)
    assert positive.raw == raw

    cursor = QTextCursor(positive.document())
    cursor.setPosition(4)
    QTest.mouseClick(positive.viewport(), Qt.MouseButton.LeftButton,
                     Qt.KeyboardModifier.ShiftModifier, positive.cursorRect(cursor).center())
    assert positive.raw == raw.replace("long_hair", "long hair", 1)
    positive.undo()
    assert positive.raw == raw

    def approve(parent, title, diff):
        assert title == "Replace Tag Underscores"
        assert "+long hair,blue eyes, score_7, __hair_color__, o_o" in diff
        assert positive.raw == raw
        return True

    monkeypatch.setattr("promptnote.window.preview", approve)
    window.preview_underscore_cleanup()
    assert positive.raw == "long hair,blue eyes, score_7, __hair_color__, o_o"


def test_context_menu_can_preview_and_apply_comma_fixes_in_selection(window, app, monkeypatch):
    window.load_prompt(Prompt(model="sdxl"))
    editor = window.negative
    window.editors_tabs.setCurrentWidget(editor)
    prefix, suffix = "first,unchanged\r\n{smile|", "|sad}\r\nlast,unchanged"
    selected = "angry,,, gold hair,, anb,"
    corrected = "angry, gold hair, anb"
    original = prefix + selected + suffix
    editor.load_source(original)
    editor.select_offsets(len(prefix), len(prefix) + len(selected))
    decisions = iter((False, True))

    def review(parent, title, diff):
        assert title == "Fix Commas and Spaces in Selection"
        assert "変更前" in diff and "変更後" in diff
        assert f"-{selected}" in diff and f"+{corrected}" in diff
        assert "unchanged" not in diff
        assert editor.raw == original
        return next(decisions)

    def pick():
        menu = app.activePopupWidget()
        if isinstance(menu, QMenu):
            action = next((item for item in menu.actions() if item.text() == "選択範囲のカンマと空白を一括修正…"), None)
            if action is not None:
                QTest.mouseClick(menu, Qt.MouseButton.LeftButton, pos=menu.actionGeometry(action).center())
                return
            menu.close()

    set_ui_language(app, "ja")
    try:
        monkeypatch.setattr("promptnote.window.preview", review)
        point = QPoint(10, 20)
        event = QContextMenuEvent(QContextMenuEvent.Reason.Mouse, point, editor.viewport().mapToGlobal(point))
        QTimer.singleShot(0, pick)
        editor.contextMenuEvent(event)
        assert editor.raw == original
        QTimer.singleShot(0, pick)
        editor.contextMenuEvent(event)
        assert editor.raw == prefix + corrected + suffix
        assert editor.selection_offsets() == (len(prefix), len(prefix) + len(corrected))
        editor.undo()
        assert editor.raw == original
    finally:
        set_ui_language(app, "en")


def test_ctrl_wheel_resizes_editor_text_and_saves_size(window):
    editor = window.positive
    raw = "blue eyes\n" * 100
    editor.load_source(raw)
    editor.select_offsets(0, 9)
    start = editor.font().pointSize()

    def wheel(delta, modifiers=Qt.KeyboardModifier.ControlModifier):
        send_wheel(editor, delta, modifiers)

    wheel(-120, Qt.KeyboardModifier.NoModifier)
    assert editor.verticalScrollBar().value() > 0
    assert editor.font().pointSize() == start
    wheel(60)
    assert editor.font().pointSize() == start
    wheel(60)
    assert editor.document().defaultFont().pointSize() == start + 1
    assert window.negative.font().pointSize() == start + 1
    assert editor.raw == raw and editor.selection_offsets() == (0, 9)
    wheel(-120)
    assert editor.font().pointSize() == start
    wheel(120 * 30)
    assert editor.font().pointSize() == 32
    assert window.close()
    assert window.library.settings()["font_size"] == 32


def test_shift_wheel_weights_a_selected_group_and_adjusts_it_in_place(window):
    editor = window.positive
    editor.weight_step = 0.1
    prefix, selected, suffix = "prefix, ", "blue eyes,\r\nlong hair", ", tail"
    original = prefix + selected + suffix
    editor.load_source(original)
    editor.select_offsets(len(prefix), len(prefix) + len(selected))
    shift = Qt.KeyboardModifier.ShiftModifier
    send_wheel(editor, -60, shift)
    assert editor.raw == original
    send_wheel(editor, -60, shift)
    assert editor.raw == prefix + f"({selected}:0.9)" + suffix
    send_wheel(editor, 240, shift)
    group = f"({selected}:1.1)"
    assert editor.raw == prefix + group + suffix
    assert editor.selection_offsets() == (len(prefix), len(prefix) + len(group))
    editor.undo()
    assert editor.raw == prefix + f"({selected}:0.9)" + suffix
    editor.undo()
    assert editor.raw == original


def test_shift_wheel_preserves_dynamic_choice_separators(window):
    editor = window.positive
    editor.weight_step = 0.05
    raw = "{blue eyes, long hair|green eyes}"
    editor.load_source(raw)
    shift = Qt.KeyboardModifier.ShiftModifier
    send_wheel(editor, 120, shift)
    assert editor.raw == raw
    editor.select_offsets(1, len(raw) - 1)
    send_wheel(editor, 120, shift)
    assert editor.raw == raw
    editor.select_offsets(1, raw.index("|"))
    send_wheel(editor, 120, shift)
    assert editor.raw == "{(blue eyes, long hair:1.05)|green eyes}"


@pytest.mark.parametrize("comma,space,suffix", [(True, True, ", "), (True, False, ","),
                                               (False, True, " "), (False, False, "")])
def test_tag_delimiter_settings_apply_to_completion_and_tab(window, comma, space, suffix):
    editor = window.positive
    window.preferences.update(append_tag_comma=comma, append_tag_space=space)
    window._apply_preferences()
    row = dict(window.library.search_assets("blue eyes", completion=True)[0])
    editor.load_source("blu")
    window.insert_asset(row, editor, (0, 3))
    assert editor.raw == "blue eyes" + suffix
    assert editor.selection_offsets() == (len(editor.raw), len(editor.raw))
    editor.undo()
    assert editor.raw == "blu"

    editor.load_source("long hair")
    editor.moveCursor(QTextCursor.MoveOperation.End)
    window.activateWindow()
    editor.setFocus()
    QTest.keyClick(editor, Qt.Key.Key_Tab)
    assert editor.raw == "long hair" + suffix


def test_tag_delimiters_respect_existing_separators_and_syntax(window):
    editor = window.positive
    row = dict(window.library.search_assets("blue eyes", completion=True)[0])
    editor.load_source("blu,  city")
    window.insert_asset(row, editor, (0, 3))
    assert editor.raw == "blue eyes,  city"
    assert editor.selection_offsets() == (12, 12)

    editor.load_source("(blu:1.2)")
    window.insert_asset(row, editor, (1, 4))
    assert editor.raw == "(blue eyes:1.2)"

    editor.load_source("smile")
    editor.moveCursor(QTextCursor.MoveOperation.End)
    QTest.keyClick(editor, Qt.Key.Key_Comma)
    assert editor.raw == "smile, "
    editor.load_source("1")
    editor.moveCursor(QTextCursor.MoveOperation.End)
    QTest.keyClick(editor, Qt.Key.Key_Comma)
    assert editor.raw == "1,"


def test_space_only_delimiter_still_completes_the_next_tag(window):
    editor = window.positive
    window.preferences.update(append_tag_comma=False, append_tag_space=True)
    window._apply_preferences()
    editor.load_source("smile")
    editor.moveCursor(QTextCursor.MoveOperation.End)
    window.activateWindow()
    editor.setFocus()
    QTest.keyClick(editor, Qt.Key.Key_Tab)
    assert editor.raw == "smile "
    editor.replace_raw(6, 6, "blue ey")
    window.complete(editor)
    wait_for(lambda: any(label.startswith("blue eyes") for label in editor.candidates))
    QTest.keyClick(editor, Qt.Key.Key_Return)
    assert editor.raw == "smile blue eyes "


def test_enter_trims_only_the_line_being_finished_and_can_be_disabled(window):
    editor = window.positive
    raw = "previous \r\nblue eyes, \t "
    editor.load_source(raw)
    editor.moveCursor(QTextCursor.MoveOperation.End)
    QTest.keyClick(editor, Qt.Key.Key_Return)
    assert editor.raw == "previous \r\nblue eyes,\n"
    assert editor.selection_offsets() == (len(editor.raw), len(editor.raw))
    editor.undo()
    assert editor.raw == raw

    editor.load_source("smile,   city")
    editor.select_offsets(9, 9)
    QTest.keyClick(editor, Qt.Key.Key_Return)
    assert editor.raw == "smile,\ncity"

    dialog = SettingsDialog(window, window.preferences)
    dialog.trim_trailing_spaces.setChecked(False)
    dialog.accept()
    window.library.save_settings(dialog.settings)
    window.preferences = window.library.settings()
    window._apply_preferences()
    editor.load_source("smile, ")
    editor.moveCursor(QTextCursor.MoveOperation.End)
    QTest.keyClick(editor, Qt.Key.Key_Return)
    assert editor.raw == "smile, \n"


def test_shift_click_toggle_and_settings(window):
    editor = window.positive
    editor.load_source("long_hair")

    def shift_click():
        cursor = QTextCursor(editor.document())
        cursor.setPosition(3)
        QTest.mouseClick(editor.viewport(), Qt.MouseButton.LeftButton,
                         Qt.KeyboardModifier.ShiftModifier, editor.cursorRect(cursor).center())

    shift_click()
    assert editor.raw == "long hair"
    shift_click()
    assert editor.raw == "long_hair"
    editor.undo()
    assert editor.raw == "long hair"

    editor.load_source("my_custom_tag")
    shift_click()
    assert editor.raw == "my custom tag"
    shift_click()
    assert editor.raw == "my_custom_tag"
    editor.load_source("A person walks outside")
    shift_click()
    assert editor.raw == "A person walks outside"
    editor.load_source("long hair")
    window.analyze()

    dialog = SettingsDialog(window, window.preferences)
    dialog.shift_add.setChecked(False)
    dialog.append_comma.setChecked(False)
    dialog.literal_colors.setCurrentIndex(dialog.literal_colors.findData("word"))
    dialog.accept()
    window.library.save_settings(dialog.settings)
    window.preferences = window.library.settings()
    window._apply_preferences()
    shift_click()
    assert editor.raw == "long hair"
    assert not editor.options.append_tag_comma and editor.options.append_tag_space
    assert editor.options.tag_color_mode == "word"

    window.preferences["shift_tag_underscores"] = False
    window._apply_preferences()
    editor.load_source("long_hair")
    shift_click()
    assert editor.raw == "long_hair"


def test_tag_color_layers(window):
    editor = window.positive
    raw = "Blue eyes, arms, smile, (blue_eyes:1.2), <lora:blue_eyes:0.8>"
    editor.load_source(raw)
    window.analyze()
    blue = NAMED_COLORS["blue"]
    smile = raw.index("smile")
    weighted = raw.index("blue_eyes")
    assert (0, 9, blue) in editor.highlighter.spans
    assert (11, 15, BODY_PART_COLOR) in editor.highlighter.spans
    assert (smile, smile + 5, SEMANTIC_COLORS["expression"]) in editor.highlighter.spans
    assert (weighted, weighted + 9, blue) in editor.highlighter.spans

    window.preferences.update(tag_color_mode="word", body_part_colors=False, semantic_category_colors=False)
    window._apply_preferences()
    window.analyze()
    assert (0, 4, blue) in editor.highlighter.spans
    assert (weighted, weighted + 4, blue) in editor.highlighter.spans
    assert sum(color == blue for _, _, color in editor.highlighter.spans) == 2
    assert all(color != BODY_PART_COLOR for _, _, color in editor.highlighter.spans)

    window.preferences["tag_color_mode"] = "off"
    window._apply_preferences()
    window.analyze()
    assert all(color != blue for _, _, color in editor.highlighter.spans)


def test_color_and_body_part_emphasis_stays_with_relevant_words(window):
    editor = window.positive
    window.preferences["tag_color_mode"] = "tag"
    window._apply_preferences()
    assert editor.options.tag_color_mode == "noun"
    raw = "red eyes on head, pantyhose around legs, blue and green cats, red shiny dress"
    editor.load_source(raw)
    window.analyze()
    highlights = [(raw[start:end], color) for start, end, color in editor.highlighter.spans]
    assert [text for text, color in highlights if color == NAMED_COLORS["red"]] == ["red eyes", "red"]
    assert [text for text, color in highlights if color == BODY_PART_COLOR] == ["head", "legs"]
    assert ("blue", NAMED_COLORS["blue"]) in highlights
    assert ("green cats", NAMED_COLORS["green"]) in highlights


def test_prompt_branch_backgrounds_and_ctrl_depth(window):
    editor = window.positive
    raw = "🎨 prefix, {blue eyes|{red eyes\\|literal|\r\n{2$$long hair|short hair}}}, [smile|angry], {plain|(bad:)}"
    editor.load_source(raw)
    window.analyze()
    editor.setFocus()

    def background_at(text, offset=0):
        position = editor._mapping.positions[raw.index(text) + offset]
        for selection in editor.extraSelections():
            brush = selection.format.background()
            if (brush.style() != Qt.BrushStyle.NoBrush
                    and selection.cursor.selectionStart() <= position < selection.cursor.selectionEnd()):
                return brush.color()
        return None

    first, nested, deep = "blue eyes", "red eyes", "long hair"
    normal = background_at(first)
    assert normal == background_at(nested) == background_at(deep)
    assert normal == background_at(r"\|literal", 1)
    assert normal != background_at("|{red")
    assert background_at("short hair") != background_at(deep)
    assert background_at("smile") != background_at("angry")
    assert background_at("prefix") is None
    foregrounds = editor.highlighter.spans.copy()

    QTest.keyPress(editor, Qt.Key.Key_Control)
    assert background_at(first).alpha() < background_at(nested).alpha() < background_at(deep).alpha()
    assert editor.highlighter.spans == foregrounds
    assert background_at("(bad:)") is not None
    assert any(selection.cursor.selectedText() == "(bad:)"
               and selection.format.underlineStyle() == QTextCharFormat.UnderlineStyle.WaveUnderline
               for selection in editor.extraSelections())
    QTest.keyRelease(editor, Qt.Key.Key_Control)
    assert background_at(deep) == normal
    assert editor.raw == raw

    dialog = SettingsDialog(window, window.preferences)
    assert dialog.branch_backgrounds.isChecked()
    dialog.branch_backgrounds.setChecked(False)
    dialog.accept()
    window.library.save_settings(dialog.settings)
    window.preferences = window.library.settings()
    window._apply_preferences()
    window.analyze()
    assert background_at(first) is None
    assert editor.highlighter.spans == foregrounds


def test_matching_brackets_and_optional_depth_colors(window):
    editor = window.positive
    raw = "🎨 {one|{two|(three:1.1)}} " + r"\{literal\}"
    editor.load_source(raw)
    window.analyze()
    inner = raw.index("{two")
    inner_end = raw.index("}")

    def strong_highlights():
        return [item.cursor.selectionStart() for item in editor.extraSelections()
                if item.format.background().color() == QColor("#426281")]

    def bold_brackets():
        return [entry.start for entry in editor.document().firstBlock().layout().formats()
                if entry.format.fontWeight() == QFont.Weight.Bold]

    editor.select_offsets(inner, inner + 1)
    assert strong_highlights() == [editor._mapping.positions[inner], editor._mapping.positions[inner_end]]
    assert bold_brackets() == strong_highlights()
    editor.select_offsets(inner_end, inner_end + 1)
    assert len(strong_highlights()) == 2
    escaped = raw.index(r"\{") + 1
    editor.select_offsets(escaped, escaped + 1)
    assert not strong_highlights()
    assert not bold_brackets()

    dialog = SettingsDialog(window, window.preferences)
    assert dialog.match_brackets.isChecked()
    assert not dialog.color_bracket_levels.isChecked()
    dialog.match_brackets.setChecked(False)
    dialog.color_bracket_levels.setChecked(True)
    dialog.accept()
    window.preferences = dialog.settings
    window._apply_preferences()
    window.analyze()
    editor.select_offsets(inner, inner + 1)
    assert not strong_highlights()
    assert not bold_brackets()
    colors = {item.cursor.selectionStart(): item.format.foreground().color().name()
              for item in editor.extraSelections() if item.format.foreground().style() != Qt.BrushStyle.NoBrush}
    outer = editor._mapping.positions[raw.index("{")]
    inner_start, inner_close = (editor._mapping.positions[offset] for offset in (inner, inner_end))
    assert colors[inner_start] == colors[inner_close] != colors[outer]
