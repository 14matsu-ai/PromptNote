import base64
import csv
from dataclasses import asdict, replace
from html import escape
import json
from pathlib import Path
import re
import sqlite3

from PySide6.QtCore import QByteArray, QEvent, QRunnable, QSignalBlocker, QThreadPool, QTimer, Qt, QObject, Signal
from PySide6.QtGui import QAction, QColor, QFont, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QFileDialog, QFormLayout, QHBoxLayout, QInputDialog, QLabel,
    QLineEdit, QListWidget, QListWidgetItem, QMainWindow, QMenu, QMessageBox, QPlainTextEdit,
    QPushButton, QSpinBox, QSplitter, QStackedWidget, QTabWidget, QToolButton, QToolTip, QTreeWidget, QTreeWidgetItem,
    QVBoxLayout, QWidget,
)

from .browser import PromptBrowser, copy_browser_text, folder_path_for, read_thumbnail
from .core.ast import Kind
from .core.expansion import Sampler, Wildcard, expand, read_wildcard_file
from .core.formatter import (format_dynamic_prompt, normalize_commas, normalize_inline_whitespace, normalize_line_endings,
                             normalize_underscores, preview_diff, safe_fixes, sort_categories)
from .core.insertion import SeparatorPolicy
from .core.lint import Severity, describe
from .core.parser import parse
from .core.profiles import MODELS, RUNTIMES, ModelProfile, RuntimeProfile, load_profiles
from .core.semantic import tag_key
from .custom_lint import compile_custom_rules, custom_findings
from .dialogs import AssetDialog, SettingsDialog, ThumbnailDialog, dialog_buttons, preview
from .editor import DIAGNOSTIC_COLORS, SYNTAX_COLORS, EditorOptions, PromptEditor
from .i18n import file_filters, preferred_language, tr, translated_detail, translated_diagnostic
from .library import Asset, Library, Prompt
from .prompt_io import export_markdown, import_markdown
from .tag_catalog import DANBOORU_REVISION, import_danbooru


USER_ROLE = Qt.ItemDataRole.UserRole
DEFAULT_WORK_SIZES = (226, 785, 320)
DEFAULT_LAYOUT_SIZES = (557, 250)


class JobSignals(QObject):
    done = Signal(object)
    failed = Signal(str)


class Job(QRunnable):
    def __init__(self, function):
        super().__init__()
        self.function = function
        self.signals = JobSignals()

    def run(self):
        try:
            result = self.function()
        except Exception as error:
            self.signals.failed.emit(str(error))
        else:
            self.signals.done.emit(result)


def item_label(text, style):
    label = QLabel(tr(text))
    label.setObjectName(style)
    return label


def readonly():
    field = QPlainTextEdit()
    field.setReadOnly(True)
    return field


def view_diff(before, after, before_name="Before", after_name="After"):
    if before == after:
        return tr("No changes.")
    return preview_diff(before, after, tr(before_name), tr(after_name))


def button(text, callback, *, primary=False, tooltip=""):
    control = QPushButton(tr(text))
    if primary:
        control.setObjectName("Primary")
    control.clicked.connect(lambda checked=False: callback())
    control.setToolTip(tr(tooltip))
    return control


def pane(vertical=True):
    widget = QWidget()
    widget.setObjectName("Pane")
    layout = QVBoxLayout(widget) if vertical else QHBoxLayout(widget)
    layout.setContentsMargins(10, 10, 10, 10)
    layout.setSpacing(7)
    return widget, layout


def panel_slot():
    widget = QWidget()
    layout = QVBoxLayout(widget)
    layout.setContentsMargins(0, 0, 0, 0)
    return widget


class DetachedEditorWindow(QMainWindow):
    restoreRequested = Signal()

    def closeEvent(self, event):
        self.restoreRequested.emit()
        super().closeEvent(event)


class MainWindow(QMainWindow):
    def __init__(self, library: Library, path: Path):
        super().__init__()
        self.library = library
        self.path = path
        self.preferences = library.settings()
        self.thread_pool = QThreadPool(self)
        self.thread_pool.setMaxThreadCount(3)
        self.jobs = set()
        self._loading = False
        self._closing = False
        self.editor_window = None
        self._editor_detached = False
        self._dirty = False
        self._known_folders = None
        self._full_prompt_check = False
        self.active_prompt = Prompt()
        self._preview_pack = None
        self._preview_status = "Ready"
        self._preview_id = 0
        self._completion_id = 0
        self.analysis_timer = QTimer(self, singleShot=True, interval=120)
        self.analysis_timer.timeout.connect(self.analyze)
        self.search_timer = QTimer(self, singleShot=True, interval=150)
        self.search_timer.timeout.connect(self.refresh_assets)
        self.setWindowTitle("PromptNote[*]")
        self.resize(1420, 900)
        self.setMinimumSize(940, 640)
        profile_error = None
        try:
            self.runtimes, self.models = load_profiles(path.parent / "profiles")
        except (OSError, ValueError, TypeError, KeyError) as error:
            self.runtimes, self.models = dict(RUNTIMES), dict(MODELS)
            profile_error = tr("Could not load custom profiles: {error}", error=error)
        self._build()
        self._menus()
        self._enable_history_navigation(self)
        self._apply_preferences()
        self._restore_geometry()
        self.refresh_library()
        self.refresh_shelves()
        self.load_prompt(self.active_prompt)
        self.statusBar().addPermanentWidget(self.editor_status, 1)
        self._status()
        if profile_error:
            self.statusBar().showMessage(profile_error, 12000)

    def _build(self):
        workspace = QWidget()
        workspace.setObjectName("Workspace")
        outer = QVBoxLayout(workspace)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        self.setCentralWidget(workspace)

        header = QWidget()
        header.setObjectName("Toolbar")
        header_layout = QHBoxLayout(header)
        header_layout.setContentsMargins(16, 11, 16, 11)
        header_layout.setSpacing(9)
        header_layout.addWidget(item_label("PromptNote", "Brand"))
        header_layout.addSpacing(10)
        header_layout.addWidget(button("New", self.new_prompt, tooltip="New prompt (Ctrl+N)"))
        self.browser_button = button("Browse Library", self._toggle_browser)
        header_layout.addWidget(self.browser_button)
        self.detach_editor_button = button("Detach Editor", self.toggle_editor_window)
        header_layout.addWidget(self.detach_editor_button)
        header_layout.addStretch()
        outer.addWidget(header)

        self.layout_splitter = QSplitter(Qt.Orientation.Vertical)
        self.layout_splitter.setChildrenCollapsible(False)
        self.layout_splitter.setHandleWidth(4)
        self.main_views = QStackedWidget()
        self.main_views.addWidget(self.layout_splitter)
        outer.addWidget(self.main_views, 1)
        self.work_splitter = QSplitter(Qt.Orientation.Horizontal)
        self.work_splitter.setChildrenCollapsible(False)
        self.work_splitter.setHandleWidth(4)
        self.layout_splitter.addWidget(self.work_splitter)

        library_panel = self._library_pane()
        self.work_splitter.addWidget(library_panel)
        self.editor_panel = self._editor_pane()
        self.editor_slot = panel_slot()
        self.editor_slot.layout().addWidget(self.editor_panel)
        self.editor_placeholder = button("Show Detached Editor", self._focus_detached_editor)
        self.editor_slot.layout().addWidget(self.editor_placeholder, 1, Qt.AlignmentFlag.AlignCenter)
        self.editor_placeholder.hide()
        self.work_splitter.addWidget(self.editor_slot)
        asset_panel = self._asset_pane()
        self.work_splitter.addWidget(asset_panel)
        self.work_splitter.setStretchFactor(1, 1)
        self.work_splitter.setSizes(DEFAULT_WORK_SIZES)
        inspector_panel = self._inspector()
        self.inspector_slot = panel_slot()
        self.inspector_slot.layout().addWidget(inspector_panel)
        self.layout_splitter.addWidget(self.inspector_slot)
        self.layout_splitter.setStretchFactor(0, 1)
        self.layout_splitter.setSizes(DEFAULT_LAYOUT_SIZES)
        self.panels = {"library": library_panel, "assets": asset_panel, "inspector": inspector_panel}
        self.browser = PromptBrowser(self.library, self.preferences.get("browser_thumbnail_mode", "fit"))
        self.browser.promptActivated.connect(self._open_library_prompt)
        self.browser.historyViewRequested.connect(self._show_history_view)
        self.browser.promptMenuRequested.connect(self._show_prompt_menu)
        self.browser.promptFileDropped.connect(self.open_prompt_file, Qt.ConnectionType.QueuedConnection)
        self.browser.thumbnailFileDropped.connect(self._register_dropped_thumbnail, Qt.ConnectionType.QueuedConnection)
        self.browser.folderThumbnailRequested.connect(lambda path, remove: self._set_thumbnail(path, remove=remove))
        self.main_views.addWidget(self.browser)
        self.editor_status = item_label("", "Muted")

    def _library_pane(self):
        widget, layout = pane()
        widget.setMinimumWidth(175)
        layout.setSpacing(5)
        layout.addWidget(item_label("Library", "Section"))
        self.library_search = QLineEdit()
        self.library_search.setPlaceholderText(tr("Search saved prompts"))
        self.library_search.setClearButtonEnabled(True)
        self.folder_filter = QComboBox()
        self.library_favorite = QCheckBox(tr("Favorites only"))
        layout.addWidget(self.library_search)
        layout.addWidget(self.folder_filter)
        layout.addWidget(self.library_favorite)
        self.prompt_list = QListWidget()
        self.prompt_list.setObjectName("PromptList")
        self.prompt_list.setUniformItemSizes(True)
        self.prompt_list.setAlternatingRowColors(True)
        self.prompt_list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.prompt_list.customContextMenuRequested.connect(self._prompt_menu)
        layout.addWidget(self.prompt_list, 1)
        self.library_empty = item_label("", "Muted")
        self.library_empty.setWordWrap(True)
        layout.addWidget(self.library_empty)
        self.library_search.textChanged.connect(self.refresh_library)
        self.folder_filter.currentIndexChanged.connect(self.refresh_library)
        self.library_favorite.toggled.connect(self.refresh_library)
        self.prompt_list.currentItemChanged.connect(self._prompt_selected)
        return widget

    def _editor_pane(self):
        widget, layout = pane()
        widget.setMinimumWidth(366)
        top = QWidget()
        top.setObjectName("Metadata")
        fields = QVBoxLayout(top)
        fields.setContentsMargins(10, 8, 10, 8)
        fields.setSpacing(6)

        def add_field(row, label, field, stretch=1):
            caption = item_label(label, "Muted")
            caption.setBuddy(field)
            row.addWidget(caption)
            row.addWidget(field, stretch)

        line = QHBoxLayout()
        self.title_edit = QLineEdit()
        self.title_edit.setMinimumWidth(100)
        self.favorite = QCheckBox(tr("Favorite"))
        add_field(line, "Prompt title", self.title_edit)
        line.addWidget(self.favorite)
        fields.addLayout(line)

        tags_line = QHBoxLayout()
        self.folder_picker = QComboBox()
        self.folder_picker.setEditable(True)
        self.folder_picker.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.folder_picker.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.folder_picker.setMinimumContentsLength(10)
        self.folder_edit, self.tags_edit = self.folder_picker.lineEdit(), QLineEdit()
        self.tags_edit.setPlaceholderText(tr("Tags separated by commas"))
        add_field(tags_line, "Folder", self.folder_picker)
        add_field(tags_line, "Tags", self.tags_edit, 2)
        fields.addLayout(tags_line)

        layout.addWidget(top)
        self.editors_tabs = QTabWidget()
        self.editors_tabs.setObjectName("PromptTabs")
        self.positive = PromptEditor("Write a positive prompt…")
        self.negative = PromptEditor("Write a negative prompt…")
        self.editors = (self.positive, self.negative)
        self._last_prompt_editor = self.positive
        self.editors_tabs.addTab(self.positive, tr("Positive"))
        self.editors_tabs.addTab(self.negative, tr("Negative"))
        self.details_page, details_layout = pane()
        rating_row = QHBoxLayout()
        self.rating_edit = QSpinBox()
        self.rating_edit.setRange(0, 5)
        add_field(rating_row, "Rating", self.rating_edit, 0)
        rating_row.addStretch()
        details_layout.addLayout(rating_row)
        self.notes_edit = QPlainTextEdit()
        notes_label = item_label("Notes", "Muted")
        notes_label.setBuddy(self.notes_edit)
        details_layout.addWidget(notes_label)
        details_layout.addWidget(self.notes_edit, 1)
        self.details_page.setFocusProxy(self.notes_edit)
        self.editors_tabs.addTab(self.details_page, tr("Details"))

        actions = QWidget()
        actions.setObjectName("PromptTabActions")
        actions_layout = QHBoxLayout(actions)
        actions_layout.setContentsMargins(4, 0, 0, 4)
        actions_layout.setSpacing(5)
        self.copy_prompt_button = button("Copy Prompt", self.copy_current_prompt)
        self.copy_prompt_button.setToolTip(tr("Copy the full {side} prompt", side=tr("Positive")))
        self.copy_prompt_button.setObjectName("CopyPrompt")
        self.save_prompt_button = button("Save Prompt", self.save_current_prompt, primary=True,
                                         tooltip="Save prompt (Ctrl+S)")
        actions_layout.addWidget(self.copy_prompt_button)
        actions_layout.addWidget(self.save_prompt_button)
        self.editors_tabs.setCornerWidget(actions, Qt.Corner.TopRightCorner)
        self.editors_tabs.currentChanged.connect(self._editor_changed)
        layout.addWidget(self.editors_tabs, 1)
        for field in (self.title_edit, self.tags_edit, self.notes_edit):
            field.textChanged.connect(self._edited)
        self.folder_picker.editTextChanged.connect(self._edited)
        self.favorite.toggled.connect(self._edited)
        self.rating_edit.valueChanged.connect(self._edited)
        for editor in self.editors:
            editor.accept_prompt_files = True
            editor.promptFileDropped.connect(self.open_prompt_file, Qt.ConnectionType.QueuedConnection)
            editor.sourceChanged.connect(self._edited)
            editor.fontSizeChanged.connect(self._set_editor_font_size)
            editor.completeRequested.connect(self.complete)
            editor.completionAccepted.connect(lambda row, first, last, e=editor: self.insert_asset(row, e, (first, last)))
            editor.assetRequested.connect(lambda text: self.edit_asset(initial=text))
            editor.selectionCommaFixRequested.connect(
                lambda first, last, e=editor: self.preview_selection_commas(e, first, last)
            )
            editor.diagnosticMenuRequested.connect(
                lambda menu, finding, e=editor: self._diagnostic_menu(menu, e, finding)
            )
        return widget

    def _asset_pane(self):
        widget, layout = pane()
        top = QHBoxLayout()
        top.addWidget(item_label("Input Aids", "Section"), 1)
        top.addWidget(button("Register", lambda: self.edit_asset()))
        help_button = QToolButton()
        help_button.setObjectName("InputAidHelp")
        help_button.setText("?")
        help_button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextOnly)
        help_button.setFixedSize(16, 16)
        help_button.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        help_button.setCursor(Qt.CursorShape.PointingHandCursor)
        help_button.setAccessibleName(tr("Input Aids Help"))
        help_button.setToolTip("<qt>" + "<br>".join((
            tr("Keep frequently used tags and prompt fragments here for reuse."),
            tr("Click Register and choose the entry type and category."),
            tr("Double-click an entry in the list to insert it into the editor."),
        )) + "</qt>")
        help_button.clicked.connect(lambda: QToolTip.showText(
            help_button.mapToGlobal(help_button.rect().bottomLeft()), help_button.toolTip(), help_button,
        ))
        top.addWidget(help_button, alignment=Qt.AlignmentFlag.AlignVCenter)
        layout.addLayout(top)
        margins = layout.contentsMargins()
        widget.setMinimumWidth(max(228, top.minimumSize().width() + margins.left() + margins.right()))
        self.asset_search = QLineEdit()
        self.asset_search.setPlaceholderText(tr("Search registered entries"))
        self.asset_search.setToolTip(tr("Prefixes include /char, /expr, /pose, /bg, /artist, /quality, /lora, /emb, /wc and /snippet"))
        self.asset_search.setClearButtonEnabled(True)
        layout.addWidget(self.asset_search)
        selectors = QHBoxLayout()
        self.asset_filter = QComboBox()
        for view in ("All Entries", "Favorites", "Pinned", "Recently Used", "Most Used"):
            self.asset_filter.addItem(tr(view), view)
        self.shelf_filter = QComboBox()
        selectors.addWidget(self.asset_filter, 1)
        selectors.addWidget(self.shelf_filter, 1)
        layout.addLayout(selectors)
        self.asset_list = QListWidget()
        self.asset_list.setAlternatingRowColors(True)
        self.asset_list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.asset_list.customContextMenuRequested.connect(self._asset_menu)
        self.asset_list.itemDoubleClicked.connect(lambda item: self.insert_asset(item.data(USER_ROLE)))
        layout.addWidget(self.asset_list, 1)
        self.asset_empty = item_label("", "Muted")
        self.asset_empty.setWordWrap(True)
        layout.addWidget(self.asset_empty)
        self.asset_search.textChanged.connect(lambda: self.search_timer.start())
        self.asset_filter.currentIndexChanged.connect(self.refresh_assets)
        self.shelf_filter.currentIndexChanged.connect(self.refresh_assets)
        self.asset_search.returnPressed.connect(lambda: self._insert_current_asset())
        return widget

    def _inspector(self):
        widget, layout = pane()
        widget.setMinimumHeight(172)
        self.inspector = QTabWidget()
        layout.addWidget(self.inspector)
        self.diagnostics = QTreeWidget()
        self.diagnostics.setHeaderLabels([tr("Prompt"), tr("Severity"), tr("Rule"), tr("Message")])
        self.diagnostics.setIndentation(0)
        self.diagnostics.setAlternatingRowColors(True)
        self.diagnostics.header().resizeSection(0, 84)
        self.diagnostics.header().resizeSection(1, 85)
        self.diagnostics.header().resizeSection(2, 217)
        self.diagnostics.itemClicked.connect(self._go_to_diagnostic)
        self.diagnostics.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.diagnostics.customContextMenuRequested.connect(self._open_diagnostic_menu)
        self.diagnostics_page, diag_layout = pane()
        diag_layout.setContentsMargins(6, 6, 6, 6)
        quick = QHBoxLayout()
        self.diagnostics_summary = item_label("", "Muted")
        quick.addWidget(self.diagnostics_summary, 1)
        self.fix_button = button("Fix This", self.fix_selected)
        self.safe_button = button("Preview Safe Fixes", self.preview_safe_fixes)
        quick.addWidget(button("Check Prompt", self.check_prompt,
                               tooltip="Check Positive and Negative, including comma spacing (F7)"))
        quick.addWidget(self.fix_button)
        quick.addWidget(self.safe_button)
        diag_layout.addLayout(quick)
        diag_layout.addWidget(self.diagnostics, 1)
        self.inspector.addTab(self.diagnostics_page, tr("Diagnostics"))

        self.structure = QTreeWidget()
        self.structure.setHeaderLabels([tr("Syntax"), tr("Category"), tr("Source")])
        self.structure.header().resizeSection(0, 205)
        self.structure.header().resizeSection(1, 145)
        self.structure.setAlternatingRowColors(True)
        self.structure.itemClicked.connect(self._goto_structure)
        self.inspector.addTab(self.structure, tr("Structure"))

        self.expansion_tab, exp_layout = pane()
        exp_layout.setContentsMargins(6, 6, 6, 6)
        controls = QHBoxLayout()
        self.seed = QLineEdit("0")
        self.seed.setToolTip(tr("Integer seed used for reproducible preview"))
        self.seed.setMaximumWidth(120)
        self.sampler = QComboBox()
        for sampler in Sampler:
            self.sampler.addItem(tr(sampler.value), sampler.value)
        self.result_limit = QSpinBox()
        self.result_limit.setRange(1, 1000)
        self.result_limit.setValue(100)
        self.result_limit.setMaximumWidth(75)
        self.result_limit.setToolTip(tr("Upper bound for combinatorial preview"))
        self.result_picker = QComboBox()
        self.result_picker.setMinimumWidth(95)
        self.result_picker.currentIndexChanged.connect(self._show_expansion)
        self.result_picker.setEnabled(False)
        self.freeze_button = button("Freeze as Variant", self.freeze)
        self.freeze_button.setEnabled(False)
        self.trace_button = button("Details…", self.show_trace)
        self.trace_button.setEnabled(False)
        controls.addWidget(item_label("Seed", "Muted"))
        controls.addWidget(self.seed)
        controls.addWidget(self.sampler)
        controls.addWidget(item_label("Limit", "Muted"))
        controls.addWidget(self.result_limit)
        controls.addWidget(button("Preview", self.run_expansion, primary=True))
        controls.addStretch()
        controls.addWidget(self.result_picker)
        controls.addWidget(self.trace_button)
        controls.addWidget(self.freeze_button)
        exp_layout.addLayout(controls)
        self.expansion_text = readonly()
        self.expansion_text.setPlaceholderText(tr("Preview choices or wildcards with the selected seed."))
        self.expansion_label = item_label("", "Muted")
        exp_layout.addWidget(self.expansion_text, 1)
        exp_layout.addWidget(self.expansion_label)
        self.inspector.addTab(self.expansion_tab, tr("Expansion"))
        self.seed.textChanged.connect(self._invalidate_preview)
        self.sampler.currentIndexChanged.connect(self._invalidate_preview)
        self.result_limit.valueChanged.connect(self._invalidate_preview)

        history_page, history_layout = pane()
        history_layout.setContentsMargins(6, 6, 6, 6)
        self.revision_list = QListWidget()
        self.revision_list.setMinimumWidth(260)
        self.revision_diff = readonly()
        self.revision_diff.setPlaceholderText(tr("Save a revision to see it here."))
        split_tick = QSplitter()
        split_tick.addWidget(self.revision_list)
        split_tick.addWidget(self.revision_diff)
        split_tick.setStretchFactor(1, 1)
        history_layout.addWidget(split_tick, 1)
        history_controls = QHBoxLayout()
        self.related_picker = QComboBox()
        self.related_picker.activated.connect(self._open_related)
        history_controls.addWidget(self.related_picker)
        history_controls.addStretch()
        history_controls.addWidget(button("Create Variant…", self.create_variant))
        self.revision_list.currentItemChanged.connect(self._revision_changed)
        history_layout.addLayout(history_controls)
        self.inspector.addTab(history_page, tr("History"))
        return widget

    def _menus(self):
        file_menu = self.menuBar().addMenu(tr("&File"))
        new = self._action(file_menu, "New Prompt", self.new_prompt, "Ctrl+N")
        save = self._action(file_menu, "Save Prompt", self.save_current_prompt, "Ctrl+S")
        revision = self._action(file_menu, "Save Revision", self.save_revision, "Ctrl+Shift+S")
        self._action(file_menu, "Create Variant…", self.create_variant)
        file_menu.addSeparator()
        self._action(file_menu, "Import Prompt…", self.import_prompt)
        self._action(file_menu, "Export Prompt…", self.export_prompt)
        self._action(file_menu, "Back Up Library…", self.backup)
        file_menu.addSeparator()
        quit_app = self._action(file_menu, "Quit", self.close, "Ctrl+Q")
        edit = self.menuBar().addMenu(tr("&Edit"))
        self._action(edit, "Search Library", self._focus_library_search, "Ctrl+F")
        self._action(edit, "Search Input Aids", lambda: self._focus_panel_search("assets", self.asset_search), "Ctrl+Shift+F")
        self._action(edit, "Search All…", self.search_all, "Ctrl+Shift+K")
        self._action(edit, "Preview Safe Fixes", self.preview_safe_fixes)
        self._action(edit, "Increase Weight", lambda: self.active_editor.change_weight(1))
        self._action(edit, "Decrease Weight", lambda: self.active_editor.change_weight(-1))
        edit.addSeparator()
        self._action(edit, "Settings…", self.open_settings)
        self.view_menu = self.menuBar().addMenu(tr("&View"))
        self.panel_actions = {}
        for key, label in (("library", "Library"), ("assets", "Input Aids"), ("inspector", "Inspector")):
            action = self.view_menu.addAction(tr(label))
            action.setCheckable(True)
            action.setChecked(True)
            action.toggled.connect(lambda visible, key=key: self._set_panel_visible(key, visible))
            self.panel_actions[key] = action
        self.view_menu.addSeparator()
        self._action(self.view_menu, "Browse Library", self._toggle_browser)
        self.detach_editor_action = self._action(self.view_menu, "Detach Editor", self.toggle_editor_window)
        self._action(self.view_menu, "Reset Layout", self._reset_layout)
        formatting = self.menuBar().addMenu(tr("F&ormat"))
        for label, key in [("Normalize Comma Spacing", "commas"), ("Normalize Tag Separators", "commas"),
                           ("Remove Duplicate Whitespace", "spaces"), ("Normalize Line Endings", "newlines"),
                           ("Format Dynamic Prompt", "dynamic"), ("Sort by Semantic Category", "sort")]:
            self._action(formatting, label, lambda key=key: self.format_prompt(key))
        self._action(formatting, "Replace Tag Underscores…", self.preview_underscore_cleanup)
        assets = self.menuBar().addMenu(tr("Input &Aids"))
        self._action(assets, "Register Entry…", lambda: self.edit_asset())
        self._action(assets, "Import Tag Dictionary CSV…", self.import_csv)
        self._action(assets, "Import Wildcard File…", self.import_wildcard)
        self._action(assets, "Manage Category…", self.manage_category)
        self._action(assets, "Add Selected Entry to Shelf…", self.add_to_shelf)
        tools = self.menuBar().addMenu(tr("&Tools"))
        check = self._action(tools, "Check Prompt", self.check_prompt, "F7")
        expansion = self._action(tools, "Preview Expansion", self.run_expansion, "Ctrl+Enter")
        self._action(tools, "Analyze Categories", lambda: self._show_inspector(self.structure))
        self.editor_shortcuts = (new, save, revision, quit_app, check, expansion)

    def _action(self, menu, name, callback, shortcut=None):
        action = QAction(tr(name), self)
        if shortcut:
            action.setShortcut(QKeySequence(shortcut))
        action.triggered.connect(lambda checked=False: callback())
        menu.addAction(action)
        return action

    @property
    def active_editor(self):
        return self._last_prompt_editor

    @property
    def runtime(self):
        return self.runtimes[self.active_prompt.runtime]

    @property
    def model(self):
        return self.models[self.active_prompt.model]

    def _focus_panel_search(self, panel, field):
        self._show_browser(False)
        self.panel_actions[panel].setChecked(True)
        field.setFocus(Qt.FocusReason.ShortcutFocusReason)

    def _focus_library_search(self):
        if self.main_views.currentWidget() is self.browser:
            self.browser.search.setFocus(Qt.FocusReason.ShortcutFocusReason)
        else:
            self._focus_panel_search("library", self.library_search)

    def _show_browser(self, show, *, from_history=False):
        if not from_history:
            if show:
                self.browser.refresh(self.active_prompt.id)
            if show or not self._editor_detached:
                self.browser.record_view(show)
        self.main_views.setCurrentWidget(self.browser if show else self.layout_splitter)
        label = "Show Library and Input Aids" if self._editor_detached else "Back to Editor"
        self.browser_button.setText(tr(label if show else "Browse Library"))

    def _toggle_browser(self):
        self._show_browser(self.main_views.currentWidget() is not self.browser)

    def eventFilter(self, watched, event):
        event_type = event.type()
        if (event_type in (QEvent.Type.MouseButtonPress, QEvent.Type.MouseButtonRelease, QEvent.Type.MouseButtonDblClick)
                and event.button() in (Qt.MouseButton.BackButton, Qt.MouseButton.ForwardButton)
                and watched.window() in (self, self.editor_window)):
            if event_type == QEvent.Type.MouseButtonRelease:
                self._navigate_history(-1 if event.button() == Qt.MouseButton.BackButton else 1)
            return True
        return super().eventFilter(watched, event)

    def _enable_history_navigation(self, window):
        for widget in (window, *window.findChildren(QWidget)):
            widget.installEventFilter(self)
        for step, keys in ((-1, ("Alt+Left", Qt.Key.Key_Back)), (1, ("Alt+Right", Qt.Key.Key_Forward))):
            shortcut = QShortcut(window)
            shortcut.setKeys([QKeySequence(key) for key in keys])
            shortcut.activated.connect(lambda step=step: self._navigate_history(step))

    def _navigate_history(self, step):
        if self.main_views.currentWidget() is not self.browser:
            control = self.browser.back if step < 0 else self.browser.forward
            if not control.isEnabled():
                return
            self.browser.refresh(self.active_prompt.id)
        self.browser.navigate_history(step)

    def _show_history_view(self, show_browser):
        if not show_browser and self._editor_detached:
            self._focus_detached_editor(from_history=True)
            return
        self._show_browser(show_browser, from_history=True)
        if show_browser:
            if self._editor_detached:
                self.raise_()
                self.activateWindow()
            self.browser.grid.setFocus()
        else:
            self.editors_tabs.currentWidget().setFocus()

    def _create_editor_window(self):
        window = DetachedEditorWindow()
        window.setWindowTitle(tr("PromptNote Editor") + "[*]")
        window.setWindowModified(self._dirty)
        window.editor_font = self.editor_font
        window.resize(800, 720)
        window.restoreRequested.connect(self._reattach_editor)
        self.destroyed.connect(window.deleteLater)
        window.addActions(list(self.editor_shortcuts))
        self.statusBar().messageChanged.connect(window.statusBar().showMessage)

        workspace = QWidget()
        layout = QVBoxLayout(workspace)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        window.setCentralWidget(workspace)
        header = QWidget()
        header.setObjectName("Toolbar")
        header_layout = QHBoxLayout(header)
        header_layout.addWidget(button("Reattach Editor", window.close))
        header_layout.addStretch()
        layout.addWidget(header)

        self.detached_splitter = QSplitter(Qt.Orientation.Vertical)
        self.detached_splitter.setHandleWidth(4)
        self.detached_splitter.setChildrenCollapsible(False)
        layout.addWidget(self.detached_splitter, 1)
        if geometry := self.preferences.get("detached_editor_geometry"):
            try:
                window.restoreGeometry(QByteArray(base64.b64decode(geometry, validate=True)))
            except ValueError:
                pass
        self.editor_window = window
        self._enable_history_navigation(window)

    def toggle_editor_window(self):
        if self._editor_detached:
            self.editor_window.close()
            return
        if self.editor_window is None:
            self._create_editor_window()
        self._docked_layout_state = self.layout_splitter.saveState()
        self._editor_detached = True
        self.detached_splitter.addWidget(self.editor_panel)
        self.detached_splitter.addWidget(self.panels["inspector"])
        self.detached_splitter.setStretchFactor(0, 1)
        self.detached_splitter.setSizes(DEFAULT_LAYOUT_SIZES)
        self.editor_panel.show()
        self._set_panel_visible("inspector", self.panel_actions["inspector"].isChecked())
        self.editor_placeholder.show()
        self._move_editor_status(self.statusBar(), self.editor_window.statusBar())
        self._update_detach_label()
        self._show_browser(True)
        self._focus_detached_editor()

    def _focus_detached_editor(self, *, from_history=False):
        if self._editor_detached:
            if not from_history:
                self.browser.record_view(False)
            self.editor_window.setWindowState(self.editor_window.windowState() & ~Qt.WindowState.WindowMinimized)
            self.editor_window.show()
            self.editor_window.raise_()
            self.editor_window.activateWindow()
            self.editors_tabs.currentWidget().setFocus()

    def _prompt_dialog_parent(self):
        if self._editor_detached and self.editor_window.isActiveWindow():
            return self.editor_window
        return self

    def _reattach_editor(self):
        if not self._editor_detached:
            return
        self._editor_detached = False
        self.editor_placeholder.hide()
        self.editor_slot.layout().addWidget(self.editor_panel)
        self.inspector_slot.layout().addWidget(self.panels["inspector"])
        self.layout_splitter.restoreState(self._docked_layout_state)
        self.editor_panel.show()
        self._set_panel_visible("inspector", self.panel_actions["inspector"].isChecked())
        self._move_editor_status(self.editor_window.statusBar(), self.statusBar())
        self._update_detach_label()
        if not self._closing:
            self._show_browser(False)
            self.activateWindow()
            self.editors_tabs.currentWidget().setFocus()

    def _move_editor_status(self, source, destination):
        source.removeWidget(self.editor_status)
        destination.addPermanentWidget(self.editor_status, 1)
        self.editor_status.show()

    def _update_detach_label(self):
        label = tr("Reattach Editor" if self._editor_detached else "Detach Editor")
        self.detach_editor_button.setText(label)
        self.detach_editor_action.setText(label)

    def _set_panel_visible(self, key, visible):
        self.panels[key].setVisible(visible)
        if key == "inspector":
            self.inspector_slot.setVisible(visible and not self._editor_detached)

    def _show_inspector(self, page):
        self.panel_actions["inspector"].setChecked(True)
        self.inspector.setCurrentWidget(page)

    def _reset_layout(self):
        if self._editor_detached:
            self.editor_window.close()
        for action in self.panel_actions.values():
            action.setChecked(True)
        self.work_splitter.setSizes(DEFAULT_WORK_SIZES)
        self.layout_splitter.setSizes(DEFAULT_LAYOUT_SIZES)

    def _restore_geometry(self):
        for key, handler in (("geometry", self.restoreGeometry),
                             ("work_splitter", self.work_splitter.restoreState),
                             ("layout_splitter", self.layout_splitter.restoreState)):
            if key in self.preferences:
                try:
                    handler(QByteArray(base64.b64decode(self.preferences[key], validate=True)))
                except ValueError:
                    pass
        visibility = self.preferences.get("visible_panels", {})
        for key, action in self.panel_actions.items():
            action.setChecked(visibility.get(key, True))

    def _apply_preferences(self):
        self._compiled_custom_rules = compile_custom_rules(self.preferences)
        self._apply_editor_font()
        self.browser.apply_folder_icon_settings(self.preferences)
        options = EditorOptions.from_settings(self.preferences)
        for editor in self.editors:
            editor.set_options(options)
            editor.auto_completion = self.preferences.get("autocomplete", True)
            editor.weight_step = self.preferences.get("weight_step") or None
            editor.underscore_allowlist = tuple(self.preferences.get("underscore_allowlist", ()))

    def _set_editor_font_size(self, size):
        self.preferences["font_size"] = size
        self._apply_editor_font()

    def _apply_editor_font(self):
        self.editor_font = QFont(self.preferences.get("font", "Cascadia Mono"), self.preferences.get("font_size", 12))
        self.editor_font.setStyleHint(QFont.StyleHint.Monospace)
        for field in (*self.editors, self.notes_edit, self.expansion_text, self.revision_diff):
            field.setFont(self.editor_font)
        if self.editor_window is not None:
            self.editor_window.editor_font = self.editor_font

    def closeEvent(self, event):
        if not self._confirm_leave():
            event.ignore()
            return
        self._closing = True
        try:
            layout_state = self._docked_layout_state if self._editor_detached else self.layout_splitter.saveState()
            preferences = {
                "font_size": self.editor_font.pointSize(),
                "browser_thumbnail_mode": self.browser.thumbnail_mode.currentData(),
                "geometry": base64.b64encode(bytes(self.saveGeometry())).decode("ascii"),
                "work_splitter": base64.b64encode(bytes(self.work_splitter.saveState())).decode("ascii"),
                "layout_splitter": base64.b64encode(bytes(layout_state)).decode("ascii"),
                "visible_panels": {key: action.isChecked() for key, action in self.panel_actions.items()},
            }
            if self.editor_window is not None:
                preferences["detached_editor_geometry"] = base64.b64encode(bytes(self.editor_window.saveGeometry())).decode("ascii")
            self.library.save_settings(preferences)
        except (sqlite3.Error, OSError) as error:
            self._closing = False
            self._error("Could not save settings", error)
            event.ignore()
            return
        if self._editor_detached:
            self.editor_window.close()
        super().closeEvent(event)

    def _prompt(self):
        notes = self.notes_edit.toPlainText()
        return replace(self.active_prompt, title=self.title_edit.text().strip() or "Untitled",
                       folder=self.folder_edit.text().strip(), tags=self.tags_edit.text().strip(),
                       favorite=int(self.favorite.isChecked()), rating=self.rating_edit.value(),
                       notes=self.active_prompt.notes if notes == self._saved_notes_view else notes,
                       positive=self.positive.raw, negative=self.negative.raw)

    def load_prompt(self, prompt, *, imported=False):
        if self._editor_detached:
            self.browser.record_view(False)
        else:
            self._show_browser(False)
        self._loading = True
        try:
            self.active_prompt = prompt
            self._full_prompt_check = False
            self.title_edit.setText(prompt.title if prompt.id or prompt.title != "Untitled" else "")
            self._set_folder_text(prompt.folder)
            self.tags_edit.setText(prompt.tags)
            self.rating_edit.setValue(prompt.rating)
            self.notes_edit.setPlainText(prompt.notes)
            self._saved_notes_view = self.notes_edit.toPlainText()
            self.favorite.setChecked(bool(prompt.favorite))
            if prompt.runtime not in self.runtimes:
                runtime = RuntimeProfile(prompt.runtime, tr("{name} (unavailable)", name=prompt.runtime), frozenset())
                self.runtimes[runtime.id] = runtime
            if prompt.model not in self.models:
                model = ModelProfile(prompt.model, tr("{name} (unavailable)", name=prompt.model), "Unknown", "Unknown")
                self.models[model.id] = model
            self.positive.load_source(prompt.positive)
            self.negative.load_source(prompt.negative)
            self.editors_tabs.setCurrentIndex(0)
            self._saved_prompt = None if imported else self._prompt()
            self._set_dirty(imported)
            self.analysis_timer.stop()
            self._invalidate_preview()
            self.analyze()
            self.refresh_history()
            self.refresh_library()
        finally:
            self._loading = False
        self._focus_detached_editor()

    def new_prompt(self):
        if self._confirm_leave():
            self.load_prompt(Prompt())
            self.title_edit.setFocus()

    def _edited(self):
        if self._loading:
            return
        self._set_dirty(self._prompt() != self._saved_prompt)
        self.analysis_timer.start()
        self._invalidate_preview()

    def _set_dirty(self, modified):
        self._dirty = modified
        self.setWindowModified(modified)
        if self.editor_window is not None:
            self.editor_window.setWindowModified(modified)

    def _confirm_leave(self):
        if not self._dirty:
            return True
        buttons = QMessageBox.StandardButton
        choice = QMessageBox.warning(
            self._prompt_dialog_parent(), tr("Unsaved Changes"),
            tr("Save changes to “{title}” before leaving this prompt?", title=self._prompt().title),
            buttons.Save | buttons.Discard | buttons.Cancel, buttons.Cancel,
        )
        if choice == buttons.Save:
            return self.save_current_prompt()
        return choice == buttons.Discard

    def _persist(self, *, snapshot=False):
        prompt = self._prompt()
        try:
            identifier = self.library.save_prompt(prompt, snapshot=snapshot)
        except (KeyError, sqlite3.Error, ValueError) as error:
            self._error("Could not save prompt", error)
            return False
        self.active_prompt = replace(prompt, id=identifier)
        self._saved_notes_view = self.notes_edit.toPlainText()
        self._saved_prompt = self.active_prompt
        self._set_dirty(False)
        return True

    def save_current_prompt(self):
        if not self._persist():
            return False
        self.refresh_library()
        self._status()
        self.statusBar().showMessage(tr("Prompt saved"), 2800)
        return True

    def copy_current_prompt(self):
        copy_browser_text(self.active_editor.raw)
        self.statusBar().showMessage(tr("Prompt copied"), 2800)

    def save_revision(self):
        if self._persist(snapshot=True):
            self.refresh_library()
            self.refresh_history(compare_previous=True)
            self.inspector.setCurrentIndex(3)
            self.statusBar().showMessage(tr("Revision saved"), 2800)

    def refresh_library(self):
        folders = self.library.folders()
        if folders != self._known_folders:
            self._known_folders = folders
            with QSignalBlocker(self.folder_picker):
                draft_folder = self.folder_picker.currentText()
                self.folder_picker.clear()
                self.folder_picker.addItems(["", *folders])
                self._set_folder_text(draft_folder)
        folder = self.folder_filter.currentData()
        with QSignalBlocker(self.folder_filter):
            self.folder_filter.clear()
            self.folder_filter.addItem(tr("All Folders"), None)
            for value in folders:
                self.folder_filter.addItem(value, value)
            self.folder_filter.setCurrentIndex(max(0, self.folder_filter.findData(folder)))
        rows = self.library.search_prompts(self.library_search.text(), folder=self.folder_filter.currentData(),
                                           favorite=self.library_favorite.isChecked())
        with QSignalBlocker(self.prompt_list):
            self.prompt_list.clear()
            for row in rows:
                label = ("★ " if row["favorite"] else "") + row["title"]
                item = QListWidgetItem(label, self.prompt_list)
                item.setData(USER_ROLE, row["id"])
                item.setToolTip("\n".join(value for value in (row["title"], row["folder"], row["tags"]) if value))
                if row["id"] == self.active_prompt.id:
                    self.prompt_list.setCurrentItem(item)
        self.library_empty.setText("" if rows else tr("Saved prompts appear here."))
        self.library_empty.setVisible(not rows)
        if self.main_views.currentWidget() is self.browser:
            self.browser.refresh(self.active_prompt.id)

    def _set_folder_text(self, folder):
        index = self.folder_picker.findText(folder)
        self.folder_picker.setCurrentIndex(index)
        if index < 0:
            self.folder_picker.setEditText(folder)

    def search_all(self):
        dialog = QDialog(self)
        dialog.setWindowTitle(tr("Search Library and Input Aids"))
        dialog.resize(560, 420)
        layout = QVBoxLayout(dialog)
        query = QLineEdit()
        query.setPlaceholderText(tr("Prompt, tag, alias, translation or notes"))
        hits = QListWidget()
        hits.setAlternatingRowColors(True)
        layout.addWidget(query)
        layout.addWidget(hits)
        timer = QTimer(dialog, singleShot=True, interval=150)

        def update():
            hits.clear()
            for row in self.library.search_all(query.text()):
                kind = tr("Registered Entry" if row["kind"] == "asset" else "Prompt")
                item = QListWidgetItem(f'{row["title"]}  ·  {kind}', hits)
                item.setData(USER_ROLE, (row["kind"], row["id"]))
            hits.setCurrentRow(0)

        def select():
            if hits.currentItem():
                dialog.accept()

        timer.timeout.connect(update)
        query.textChanged.connect(lambda: timer.start())
        query.returnPressed.connect(select)
        hits.itemActivated.connect(select)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            kind, identifier = hits.currentItem().data(USER_ROLE)
            if kind == "asset":
                self.edit_asset(identifier)
            else:
                self._open_library_prompt(identifier)

    def _prompt_selected(self, item, previous):
        if not item or self._loading:
            return
        identifier = item.data(USER_ROLE)
        if not self._open_library_prompt(identifier):
            with QSignalBlocker(self.prompt_list):
                self.prompt_list.setCurrentItem(previous)

    def _open_library_prompt(self, identifier):
        if identifier == self.active_prompt.id:
            if self._editor_detached:
                self._focus_detached_editor()
            else:
                self._show_browser(False)
        else:
            try:
                prompt = self.library.get_prompt(identifier)
            except (KeyError, sqlite3.Error) as error:
                self._error("Could not open prompt", error)
                return False
            if not self._confirm_leave():
                return False
            self.load_prompt(prompt)
        return True

    def _prompt_menu(self, point):
        item = self.prompt_list.itemAt(point)
        if item is None:
            return
        self._show_prompt_menu(item.data(USER_ROLE), self.prompt_list.viewport().mapToGlobal(point))

    def _show_prompt_menu(self, identifier, position):
        menu = QMenu(self)
        self._action(menu, "Copy Prompt Name", lambda: self._copy_prompt_name(identifier))
        menu.addSeparator()
        self._action(menu, "Set Thumbnail…", lambda: self._set_thumbnail(identifier))
        if cover := self.library.prompt_thumbnails([identifier]).get(identifier):
            self._action(menu, "Remove Thumbnail", lambda: self._set_thumbnail(identifier, remove=True))
            self._action(menu, "Use Thumbnail for Folder", lambda: self._use_thumbnail_for_folder(identifier, cover))
        menu.addSeparator()
        self._action(menu, "Delete Prompt…", lambda: self.delete_prompt(identifier))
        menu.exec(position)
        menu.deleteLater()

    def _copy_prompt_name(self, identifier):
        try:
            prompt = self.library.get_prompt(identifier)
        except (KeyError, sqlite3.Error) as error:
            self._error("Could not open prompt", error)
            return
        copy_browser_text(prompt.title)

    def _use_thumbnail_for_folder(self, identifier, image):
        try:
            folder = self.library.get_prompt(identifier).folder
        except (KeyError, sqlite3.Error) as error:
            self._error("Could not save thumbnail", error)
            return
        self._save_thumbnail(folder_path_for(folder), image)

    def _set_thumbnail(self, target, *, remove=False):
        image = None
        if not remove:
            dialog = ThumbnailDialog(self)
            result = dialog.exec()
            image = dialog.thumbnail
            dialog.deleteLater()
            if result != QDialog.DialogCode.Accepted or image is None:
                return
        self._save_thumbnail(target, image)

    def _register_dropped_thumbnail(self, target, path):
        if self._closing:
            return
        try:
            image = read_thumbnail(str(path))
        except (OSError, ValueError) as error:
            self._error("Could not read image", error)
            return
        if self.preferences.get("confirm_thumbnail_drop", True):
            try:
                if isinstance(target, tuple):
                    title = "/".join(target) or tr("Unfiled")
                else:
                    title = self.library.get_prompt(target).title
            except (KeyError, sqlite3.Error) as error:
                self._error("Could not save thumbnail", error)
                return
            choices = QMessageBox.StandardButton
            answer = QMessageBox.question(self, tr("Set Thumbnail"),
                                          tr("Register this image as the thumbnail for “{title}”?", title=title),
                                          choices.Yes | choices.No, choices.No)
            if answer != choices.Yes:
                return
        self._save_thumbnail(target, image)

    def _save_thumbnail(self, target, image):
        try:
            if isinstance(target, tuple):
                self.library.set_folder_thumbnail(target, image)
            else:
                self.library.set_prompt_thumbnail(target, image)
        except sqlite3.Error as error:
            self._error("Could not save thumbnail", error)
            return
        self.refresh_library()

    def delete_prompt(self, identifier):
        message = "Delete this prompt and its saved revisions?"
        if identifier == self.active_prompt.id and self._dirty:
            message = "Delete this prompt and its saved revisions? Unsaved changes will be discarded."
        if QMessageBox.question(self, tr("Delete prompt"), tr(message)) != QMessageBox.StandardButton.Yes:
            return
        try:
            self.library.delete_prompt(identifier)
        except sqlite3.Error as error:
            self._error("Could not delete prompt", error)
            return
        if identifier == self.active_prompt.id:
            self.load_prompt(Prompt())
        else:
            self.refresh_library()

    def refresh_history(self, compare_previous=False):
        entries = self.library.revisions(self.active_prompt.id) if self.active_prompt.id else []
        previous = self.revision_list.currentItem()
        previous_id = previous.data(USER_ROLE)["id"] if previous else None
        with QSignalBlocker(self.revision_list):
            self.revision_list.clear()
            index = 0
            for i, row in enumerate(entries):
                text = f'{row["created_at"]} UTC   ·   #{row["id"]}'
                if row["note"]:
                    text += f'   {tr(row["note"])}'
                item = QListWidgetItem(text, self.revision_list)
                item.setData(USER_ROLE, dict(row))
                if row["id"] == previous_id:
                    index = i
            if entries:
                self.revision_list.setCurrentRow(1 if compare_previous and len(entries) > 1 else index)
        self._revision_changed(self.revision_list.currentItem())
        self.related_picker.clear()
        self.related_picker.addItem(tr("Related Prompts"))
        if self.active_prompt.id:
            for row in self.library.related(self.active_prompt.id):
                self.related_picker.addItem(f'{tr(row["relationship"])} · {row["title"]}', row["id"])

    def _revision_changed(self, item, *_):
        if item is None:
            self.revision_diff.clear()
            return
        row = item.data(USER_ROLE)
        label = tr("Revision #{number}", number=row["id"])
        sections = [f"{tr(side.capitalize())}\n{view_diff(row[side], editor.raw, label, 'Current prompt')}"
                    for side, editor in (("positive", self.positive), ("negative", self.negative))]
        if row["runtime"] != self.runtime.id or row["model"] != self.model.id:
            sections.append(f'{tr("Profiles")}\n{row["runtime"]} / {row["model"]} → {self.runtime.id} / {self.model.id}')
        self.revision_diff.setPlainText("\n\n".join(sections))

    def _open_related(self, index):
        identifier = self.related_picker.itemData(index)
        if identifier is not None and not self._open_library_prompt(identifier):
            with QSignalBlocker(self.related_picker):
                self.related_picker.setCurrentIndex(0)

    def create_variant(self):
        parent = self._prompt()
        title, ok = QInputDialog.getText(self, tr("Create Variant"), tr("Variant title"),
                                         text=parent.title + tr(" — Variant"))
        if ok and title.strip():
            self._make_variant(replace(parent, id=None, title=title.strip()))

    def _make_variant(self, variant, expansion=None):
        if not self._confirm_leave():
            return
        try:
            if self.active_prompt.id is not None:
                identifier = self.library.variant(self.active_prompt, variant, expansion, use_saved_parent=True)
            else:
                identifier = self.library.save_prompt(variant, snapshot=True, note="Frozen expansion" if expansion else "Variant")
        except (KeyError, sqlite3.Error, ValueError) as error:
            self._error("Could not save variant", error)
            return
        self.load_prompt(self.library.get_prompt(identifier))
        self.inspector.setCurrentIndex(3)

    def _editor_changed(self, index):
        if 0 <= index < len(self.editors):
            self._last_prompt_editor = self.editors[index]
        side = tr("Positive" if self.active_editor is self.positive else "Negative")
        self.copy_prompt_button.setToolTip(tr("Copy the full {side} prompt", side=side))
        self._render_structure()
        self._status()

    def check_prompt(self):
        self._full_prompt_check = True
        self.analysis_timer.stop()
        self.analyze()
        self._show_inspector(self.diagnostics_page)
        self.statusBar().showMessage(tr("Checked Positive and Negative"), 3500)

    def analyze(self):
        if self._closing:
            return
        syntax_colors = {**SYNTAX_COLORS, **self.preferences.get("syntax_colors", {})}
        diagnostic_colors = {**DIAGNOSTIC_COLORS, **self.preferences.get("diagnostic_colors", {})}
        rule_levels = self.preferences.get("lint_rules", {})
        selected = self.diagnostics.currentItem()
        selected_key = selected.data(0, USER_ROLE) if selected else None
        with QSignalBlocker(self.diagnostics):
            self.diagnostics.clear()
            for i, editor in enumerate(self.editors):
                editor.runtime, editor.model = self.runtime, self.model
                document = parse(editor.raw, self.runtime)
                nodes = list(document.walk())
                dictionary = self.library.lookup_tags([node.raw_text for node in nodes if node.kind == Kind.TAG])
                resources = {}
                for node in nodes:
                    if node.kind in (Kind.LORA, Kind.EMBEDDING) and (node.kind, node.name) not in resources:
                        resources[(node.kind, node.name)] = self.library.resource(
                            "LoRA" if node.kind == Kind.LORA else "Embedding", node.name,
                        )
                findings = describe(document, self.runtime, self.model, dictionary,
                                    rule_levels, editor.underscore_allowlist,
                                    check_spacing=self._full_prompt_check)
                if self._compiled_custom_rules:
                    findings.extend(custom_findings(editor.raw, self._compiled_custom_rules, rule_levels))
                    findings.sort(key=lambda finding: (finding.start, finding.end, finding.rule_id))
                editor.update_analysis(document, findings, dictionary, resources, syntax_colors, diagnostic_colors)
                for finding in findings:
                    message = translated_diagnostic(finding)
                    item = QTreeWidgetItem(self.diagnostics, (tr("Positive" if i == 0 else "Negative"),
                                           tr(finding.severity.value), finding.rule_id, message))
                    item.setForeground(1, QColor(diagnostic_colors[finding.severity]))
                    item.setData(0, USER_ROLE, (i, finding))
                    item.setToolTip(3, f"<qt>{escape(message)}</qt>")
                    if (i, finding) == tuple(selected_key or ()):
                        self.diagnostics.setCurrentItem(item)
        if self.diagnostics.topLevelItemCount() and not self.diagnostics.currentItem():
            self.diagnostics.setCurrentItem(self.diagnostics.topLevelItem(0))
        total = self.diagnostics.topLevelItemCount()
        self.diagnostics_summary.setText(tr("{count} diagnostic" if total == 1 else "{count} diagnostics", count=total)
                                         if total else tr("No diagnostics"))
        current = self.diagnostics.currentItem()
        self.fix_button.setEnabled(bool(current and current.data(0, USER_ROLE)[1].fix))
        self.safe_button.setEnabled(any(d.batch_safe for editor in self.editors for d in editor.findings))
        self._render_structure()
        self._revision_changed(self.revision_list.currentItem())
        self._status()

    def _render_structure(self):
        self.structure.clear()
        editor = self.active_editor
        if editor.document_ast is None:
            return

        def add(parent, node):
            if node.kind in (Kind.SPACE, Kind.SYNTAX, Kind.SEPARATOR):
                return
            info = editor.dictionary.get(tag_key(node.raw_text)) if node.kind == Kind.TAG else None
            category = info.category_label if info else "Unknown" if node.kind == Kind.TAG else ""
            label = node.raw_text.replace("\n", " ⏎ ").replace("\r", "")[:200]
            item = QTreeWidgetItem(parent, (tr(node.kind.value), tr(category), label))
            item.setData(0, USER_ROLE, (node.start_offset, node.end_offset))
            if info and info.color:
                item.setForeground(1, QColor(info.color))
            for child in node.children:
                add(item, child)

        for node in editor.document_ast.children:
            add(self.structure, node)
        self.structure.expandToDepth(0)

    def _goto_structure(self, item, *_):
        editor = self.active_editor
        if editor.document_ast.raw_text == editor.raw:
            self.editors_tabs.setCurrentWidget(editor)
            editor.select_offsets(*item.data(0, USER_ROLE))
            editor.setFocus()

    def _status(self):
        editor = self.active_editor
        count = sum(len(editor.findings) for editor in self.editors)
        lines = editor.document().blockCount()
        self.editor_status.setText(tr(
            "{characters:,} characters   ·   {lines:,} lines   ·   {count} diagnostics   ·   Expansion: {status}",
            characters=len(editor.raw), lines=lines,
            count=count, status=tr(self._preview_status),
        ))

    def _go_to_diagnostic(self, item, *_):
        index, finding = item.data(0, USER_ROLE)
        editor = self.editors[index]
        self.fix_button.setEnabled(finding.fix is not None)
        if editor.document_ast.raw_text == editor.raw:
            self.editors_tabs.setCurrentIndex(index)
            editor.select_offsets(finding.start, finding.end)
            editor.setFocus()

    def _open_diagnostic_menu(self, point):
        item = self.diagnostics.itemAt(point)
        if item:
            index, finding = item.data(0, USER_ROLE)
            menu = QMenu(self)
            self._diagnostic_menu(menu, self.editors[index], finding)
            menu.exec(self.diagnostics.mapToGlobal(point))
            menu.deleteLater()

    def _diagnostic_menu(self, menu, editor, finding):
        menu.addSeparator()
        if finding.fix:
            self._action(menu, "Fix This Occurrence", lambda: self._apply_fix(editor, finding))
        if finding.batch_safe:
            self._action(menu, "Fix All Safe Occurrences…", lambda: self.preview_safe_fixes(finding.rule_id))
        self._action(menu, "Disable This Rule", lambda: self._disable_rule(finding.rule_id))
        severity = menu.addMenu(tr("Change Severity"))
        for level in Severity:
            self._action(severity, level.value, lambda level=level: self._set_rule(finding.rule_id, level.value))
        self._action(menu, "Open Rule Settings…", lambda: self.open_settings(finding.rule_id))

    def _set_rule(self, rule_id, level):
        self.preferences.setdefault("lint_rules", {})[rule_id] = level
        self.library.save_settings({"lint_rules": self.preferences["lint_rules"]})
        self.analyze()

    def _disable_rule(self, rule_id):
        self._set_rule(rule_id, "Off")

    def fix_selected(self):
        item = self.diagnostics.currentItem()
        if item:
            index, finding = item.data(0, USER_ROLE)
            self._apply_fix(self.editors[index], finding)

    def _apply_fix(self, editor, finding):
        if editor.document_ast.raw_text != editor.raw:
            self.analyze()
            return
        edit = finding.fix
        if edit and editor.raw[edit.start:edit.end] == edit.expected:
            editor.replace_raw(edit.start, edit.end, edit.replacement)
            self.analyze()

    def preview_selection_commas(self, editor, first, last):
        if editor.selection_offsets() != (first, last):
            return
        before = editor.raw
        after = normalize_commas(before, self.runtime, selection=(first, last))
        if before == after:
            self.statusBar().showMessage(tr("No safe comma or spacing fixes in the selection"), 3000)
            return
        end = last + len(after) - len(before)
        selection = after[first:end]
        diff = view_diff(before[first:last], selection)
        if preview(self._prompt_dialog_parent(), "Fix Commas and Spaces in Selection", diff) and editor.raw == before:
            editor.replace_raw(first, last, selection)
            editor.select_offsets(first, end)
            editor.setFocus()
            self.analyze()

    def preview_safe_fixes(self, rule_id=None):
        self.analyze()
        before = [editor.raw for editor in self.editors]
        after = []
        for editor in self.editors:
            fixed = safe_fixes(editor.raw, editor.findings, rule_id)
            if fixed != editor.raw and rule_id is None:
                # Removing an empty tag can expose spacing at the surviving comma.
                document = parse(fixed, self.runtime)
                remaining = describe(document, self.runtime, self.model, editor.dictionary,
                                     self.preferences.get("lint_rules"), editor.underscore_allowlist,
                                     check_spacing=self._full_prompt_check)
                fixed = safe_fixes(fixed, remaining)
            after.append(fixed)
        self._preview_both("Preview Safe Fixes", before, after, "No safe fixes to apply")

    def preview_underscore_cleanup(self):
        self.analyze()
        before = [editor.raw for editor in self.editors]
        after = [normalize_underscores(editor.document_ast, editor.dictionary, editor.underscore_allowlist)
                 for editor in self.editors]
        self._preview_both("Replace Tag Underscores", before, after, "No matching tags need underscore cleanup")

    def _preview_both(self, title, before, after, no_changes):
        if before == after:
            self.statusBar().showMessage(tr(no_changes), 3000)
            return
        diff = "\n\n".join(f"{tr(label)}\n{view_diff(old, new)}"
                           for label, old, new in zip(("Positive", "Negative"), before, after) if old != new)
        if preview(self._prompt_dialog_parent(), title, diff):
            for editor, old, new in zip(self.editors, before, after):
                if editor.raw == old:
                    editor.replace_source(new)
            self.analyze()

    def format_prompt(self, operation):
        self.analyze()
        editor = self.active_editor
        before = editor.raw
        after = {
            "commas": lambda: normalize_commas(before, self.runtime),
            "spaces": lambda: normalize_inline_whitespace(before, self.runtime),
            "newlines": lambda: normalize_line_endings(before),
            "dynamic": lambda: format_dynamic_prompt(before, self.runtime),
            "sort": lambda: sort_categories(before, self.runtime, self.model, editor.dictionary),
        }[operation]()
        if before == after:
            self.statusBar().showMessage(tr("No formatting changes"), 3000)
        elif preview(self._prompt_dialog_parent(), "Formatting Preview", view_diff(before, after)) and before == editor.raw:
            editor.replace_source(after)
            self.analyze()

    def open_settings(self, rule_id=None):
        dialog = SettingsDialog(self, self.preferences, rule_id)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            previous_language = preferred_language(self.preferences)
            self.preferences = dialog.settings
            self.library.save_settings(self.preferences)
            self._apply_preferences()
            self.analyze()
            if preferred_language(self.preferences) != previous_language:
                self.statusBar().showMessage(tr("Restart PromptNote to apply the language change."), 7000)

    def refresh_shelves(self):
        old = self.shelf_filter.currentData()
        with QSignalBlocker(self.shelf_filter):
            self.shelf_filter.clear()
            self.shelf_filter.addItem(tr("All Shelves"), None)
            for row in self.library.shelves():
                self.shelf_filter.addItem(row["name"], row["id"])
            self.shelf_filter.setCurrentIndex(max(0, self.shelf_filter.findData(old)))
        self.refresh_assets()

    def refresh_assets(self):
        query = self.asset_search.text()
        view = self.asset_filter.currentData()
        shelf = self.shelf_filter.currentData()
        rows = self.library.search_assets(query, view=view, shelf=shelf)
        prior = self.asset_list.currentItem()
        old_id = prior.data(USER_ROLE)["id"] if prior else None
        self.asset_list.clear()
        for row in rows:
            flag = "★ " if row["favorite"] else "◆ " if row["pinned"] else ""
            category = tr(row["category_label"] or row["type"])
            item = QListWidgetItem(f'{flag}{row["name"]}  ·  {category}', self.asset_list)
            if row["category_color"]:
                item.setForeground(QColor(row["category_color"]))
            item.setData(USER_ROLE, dict(row))
            item.setToolTip("\n".join(content for content in (row["name"], category, row["translation"],
                                                               row["alias"], row["notes"]) if content))
            if row["id"] == old_id:
                self.asset_list.setCurrentItem(item)
        empty_message = ("No matching entries." if query.strip() or view != "All Entries" or shelf is not None
                         else "Use Register to save a tag or snippet.")
        self.asset_empty.setText("" if rows else tr(empty_message))
        self.asset_empty.setVisible(not rows)

    def _insert_current_asset(self):
        item = self.asset_list.currentItem() or self.asset_list.item(0)
        if item:
            self.insert_asset(item.data(USER_ROLE))

    def _asset_menu(self, point):
        item = self.asset_list.itemAt(point)
        if item is None:
            return
        self.asset_list.setCurrentItem(item)
        row = item.data(USER_ROLE)
        asset = self.library.get_asset(row["id"])
        menu = QMenu(self)
        self._action(menu, "Insert Entry", lambda: self.insert_asset(row))
        if asset.type == "Character" and asset.metadata:
            self._action(menu, "Insert Character Parts…", lambda: self.insert_character(asset))
        self._action(menu, "Edit Entry…", lambda: self.edit_asset(asset.id))
        self._action(menu, "Remove Favorite" if asset.favorite else "Favorite",
                     lambda: self._toggle_asset(asset, "favorite"))
        self._action(menu, "Unpin" if asset.pinned else "Pin", lambda: self._toggle_asset(asset, "pinned"))
        self._action(menu, "Add to Shelf…", self.add_to_shelf)
        self._action(menu, "Delete Entry…", lambda: self.delete_asset(asset.id))
        menu.exec(self.asset_list.mapToGlobal(point))
        menu.deleteLater()

    def _toggle_asset(self, asset, field):
        self.library.save_asset(replace(asset, **{field: int(not getattr(asset, field))}),
                                self.library.asset_categories(asset.id))
        self.refresh_assets()

    def add_to_shelf(self):
        item = self.asset_list.currentItem()
        if item is None:
            return
        names = [row["name"] for row in self.library.shelves()]
        label, ok = QInputDialog.getItem(self, tr("Add to Shelf"), tr("Shelf"), names, 0, True)
        if ok and label.strip():
            self.library.add_to_shelf(label.strip(), item.data(USER_ROLE)["id"])
            self.refresh_shelves()

    def edit_asset(self, asset_id=None, *, initial=""):
        asset = self.library.get_asset(asset_id) if asset_id else Asset(
            type="Snippet" if initial else "Tag", positive=initial,
        )
        selected = self.library.asset_categories(asset_id) if asset_id else ()
        dialog = AssetDialog(self._prompt_dialog_parent(), asset, self.library.categories(), selected)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            try:
                self.library.save_asset(dialog.asset, dialog.memberships)
            except (sqlite3.Error, ValueError) as error:
                self._error("Could not save entry", error)
                return
            self.refresh_assets()
            self._invalidate_preview()
            self.analyze()

    def delete_asset(self, identifier):
        if QMessageBox.question(self, tr("Delete Entry"), tr("Delete this registered entry?")) == QMessageBox.StandardButton.Yes:
            self.library.delete_asset(identifier)
            self.refresh_assets()
            self._invalidate_preview()
            self.analyze()

    def manage_category(self):
        rows = self.library.categories()
        new_category = tr("New Category")
        categories = {}
        for row in rows:
            label = tr(row["label"])
            if label == new_category or label in categories:
                label = f'{label} ({row["id"]})'
            categories[label] = row
        names = [new_category, *categories]
        choice, ok = QInputDialog.getItem(self, tr("Manage Categories"), tr("Category"), names, 0, False)
        if not ok:
            return
        row = categories.get(choice)
        name, ok = QInputDialog.getText(self, tr("Category"), tr("Display name"), text=row["label"] if row else "")
        if ok and name.strip():
            from PySide6.QtWidgets import QColorDialog
            color = QColorDialog.getColor(QColor(row["color"] or "#9cc9c1") if row else QColor("#9cc9c1"), self)
            if color.isValid():
                self.library.save_category(name.strip(), color.name(), row["id"] if row else None)
                self.refresh_assets()
                self.analyze()

    def insert_character(self, asset):
        dialog = QDialog(self)
        dialog.setWindowTitle(tr("Insert Character Parts"))
        layout = QVBoxLayout(dialog)
        selected = []
        for key in ("identity", "appearance", "outfit", "accessories", "lora", "triggers"):
            value = asset.metadata.get(key)
            if isinstance(value, list):
                value = ", ".join(str(part) for part in value)
            if isinstance(value, str) and value:
                box = QCheckBox(f"{tr(key.capitalize())} · {value}")
                box.setChecked(True)
                layout.addWidget(box)
                selected.append((box, value))
        if not selected:
            return
        layout.addWidget(dialog_buttons(dialog))
        if dialog.exec() == QDialog.DialogCode.Accepted:
            separator = self.model.separator or self.runtime.separator
            text = separator.join(value for box, value in selected if box.isChecked())
            if text:
                self.insert_asset({**asdict(asset), "positive": text})

    def insert_asset(self, row, editor=None, completion_span=None):
        target = editor or self.active_editor
        policy = SeparatorPolicy(self.runtime, self.model)
        kind = row["type"]
        positive, negative = row["positive"], row["negative"]
        if kind in ("Wildcard", "Template"):
            if "wildcard" not in self.runtime.capabilities:
                self.statusBar().showMessage(tr("Wildcard expansion is inactive in {runtime}",
                                                runtime=tr(self.runtime.name)), 3500)
            positive = "__" + row["name"].strip().removeprefix("__").removesuffix("__") + "__"
        elif kind == "LoRA" and not positive:
            positive = f'<lora:{row["name"]}:1>'
        elif kind == "Embedding" and not positive:
            positive = f'embedding:{row["name"]}'
        positive_target = self.positive if negative else target
        for dest, fragment in ((positive_target, positive), (self.negative, negative)):
            if not fragment:
                continue
            completion = completion_span if dest is target else None
            first, last = completion if completion is not None else dest.selection_offsets()
            if dest is not target:
                # Applying a paired fragment preserves an inactive field's selection.
                first = last
            raw_copy = row.get("insertion") == "raw"
            inserted = policy.insert(dest.raw, first, last, fragment, raw=raw_copy or completion is not None)
            if not raw_copy and not negative and kind not in ("Snippet", "Quality Preset", "Negative Preset"):
                dest.insert_tag_fragment(first, last, fragment, inserted)
            else:
                dest.replace_raw(first, last, inserted)
        self.library.mark_used(row["id"])
        self.refresh_assets()
        self.analyze()
        self.editors_tabs.setCurrentWidget(target)
        target.setFocus()

    def complete(self, editor):
        start, stop = editor.selection_offsets()
        if start != stop:
            return
        raw = editor.raw
        before = raw[:start]
        filter_prefix = ""
        match = re.search(r"<lora:([^<>,:\r\n]*)$", before)
        if match:
            first, query, filter_prefix = match.start(), match[1], "/lora "
        elif (match := re.search(r"__((?:(?!__)[\w./*?-])*)$", before)) is not None:
            first, query, filter_prefix = match.start(), match[1], "/wc "
        else:
            document = editor.document_ast
            if document is None or document.raw_text != raw:
                document = parse(raw, self.runtime)
            if any(node.start_offset < start <= node.end_offset and node.kind in
                   (Kind.UNKNOWN, Kind.COMMENT, Kind.ESCAPE, Kind.NETWORK, Kind.EMBEDDING)
                   for node in document.walk()):
                editor.completer.popup().hide()
                return
            match = re.search(r"[^,\r\n()\[\]{}|<>，、:]*$", before)
            value = before[max(match.start(), editor.completion_start(start)):]
            query = value.lstrip()
            first = start - len(query)
        if not query.strip() and not filter_prefix:
            editor.completer.popup().hide()
            return
        self._completion_id += 1
        sequence = self._completion_id
        path = self.path

        def work():
            db = Library(path)
            try:
                return [dict(row) for row in db.search_assets(filter_prefix + query, completion=True, limit=18)]
            finally:
                db.close()

        def show(rows):
            if sequence == self._completion_id and editor.raw == raw and editor.selection_offsets() == (start, start):
                editor.show_completion(first, start, rows)

        self._start_job(work, show, "Autocomplete")

    def _start_job(self, function, success, title, on_failure=None):
        job = Job(function)
        self.jobs.add(job)

        def finished(result):
            self.jobs.discard(job)
            if not self._closing:
                success(result)

        def failed(error):
            self.jobs.discard(job)
            if not self._closing:
                if on_failure:
                    on_failure()
                self._error(title, error)

        job.signals.done.connect(finished, Qt.ConnectionType.QueuedConnection)
        job.signals.failed.connect(failed, Qt.ConnectionType.QueuedConnection)
        self.thread_pool.start(job)

    def import_csv(self):
        file, _ = QFileDialog.getOpenFileName(self, tr("Import Tag Dictionary CSV"), "",
                                             file_filters("CSV (*.csv)", "All files (*)"))
        if not file:
            return
        path = self.path

        def work():
            library = Library(path)
            try:
                with Path(file).open(encoding="utf-8-sig", newline="") as handle:
                    return library.import_tags(csv.reader(handle), Path(file).name)
            finally:
                library.close()

        def done(count):
            self.refresh_assets()
            self.analyze()
            self.statusBar().showMessage(tr("Imported {count:,} dictionary tags", count=count), 4500)

        self.statusBar().showMessage(tr("Importing tags…"))
        self._start_job(work, done, "Tag import failed")

    def load_tag_catalog(self):
        if self.library.catalog_settings().get("danbooru_catalog_revision") == DANBOORU_REVISION:
            return
        path = self.path

        def work():
            library = Library(path)
            try:
                return import_danbooru(library)
            finally:
                library.close()

        def done(count):
            self.refresh_assets()
            self.analyze()
            label = tr("Imported {count:,} Danbooru tags", count=count) if count else tr("Danbooru tags ready")
            self.statusBar().showMessage(label, 5000)

        self.statusBar().showMessage(tr("Importing Danbooru tags…"))
        self._start_job(work, done, "Danbooru tag import failed")

    def import_wildcard(self):
        file, _ = QFileDialog.getOpenFileName(
            self, tr("Import Wildcard File"), "", file_filters("Wildcard files (*.txt *.yaml *.yml *.json)")
        )
        if not file:
            return

        def done(wildcards):
            count = 0
            for name, resource in wildcards.items():
                present = self.library.resource("Wildcard", name)
                if present:
                    continue
                self.library.save_asset(Asset(type="Wildcard", name=name, category="wildcard",
                                              positive="\n".join(resource.values), source=resource.source,
                                              context="DYNAMIC_TEMPLATE",
                                              metadata={"values": list(resource.values), "sha256": resource.digest,
                                                        "imported_text": "\n".join(resource.values)}))
                count += 1
            self.refresh_assets()
            self._invalidate_preview()
            self.statusBar().showMessage(tr("Imported {count} wildcards · {existing} already registered",
                                            count=count, existing=len(wildcards) - count), 4500)

        self._start_job(lambda: read_wildcard_file(Path(file)), done, "Wildcard import failed")

    def _invalidate_preview(self):
        self._preview_id += 1
        if self._preview_pack is not None or self._preview_status == "Running":
            self._preview_status = "Stale"
        self._preview_pack = None
        self.freeze_button.setEnabled(False)
        self.trace_button.setEnabled(False)
        self.result_picker.setEnabled(False)
        if self._preview_status == "Stale":
            self.expansion_label.setText(tr("Prompt or options changed. Run Preview to refresh."))
        self._status()

    def run_expansion(self):
        self._show_inspector(self.expansion_tab)
        if self._preview_status == "Running":
            return
        seed = self.seed.text().strip()
        if re.fullmatch(r"[+-]?\d{1,20}", seed) is None:
            self.expansion_label.setText(tr("Enter an integer seed of up to 20 digits."))
            return
        parent = self._prompt()
        runtime = self.runtime
        limit = self.result_limit.value()
        sampler = Sampler(self.sampler.currentData())
        options = int(seed), sampler, limit
        self._preview_id += 1
        preview_id = self._preview_id
        self._preview_status = "Running"
        self._preview_pack = None
        self.freeze_button.setEnabled(False)
        self.expansion_label.setText(tr("Expanding prompt…"))
        self._status()

        def run():
            db = Library(self.path)
            try:
                sources = db.wildcards()
            finally:
                db.close()
            wildcards = {}
            for asset in sources:
                name = asset.name.strip().removeprefix("__").removesuffix("__")
                metadata = asset.metadata
                source = asset.source or f"library:{name}"
                if isinstance(metadata.get("values"), list) and metadata.get("sha256") and metadata.get("imported_text") == asset.positive:
                    wildcards[name] = Wildcard(tuple(metadata["values"]), source, metadata["sha256"])
                else:
                    wildcards[name] = Wildcard.from_text(asset.positive, source)
            count = min(limit, 12) if sampler == Sampler.CYCLIC else 1
            return tuple(expand(text, runtime, wildcards, seed=int(seed), sampler=sampler, limit=limit, count=count)
                         for text in (parent.positive, parent.negative))

        def done(result):
            if preview_id != self._preview_id or self._preview_status != "Running" or options != (
                int(self.seed.text()), Sampler(self.sampler.currentData()), self.result_limit.value()
            ):
                return
            if (parent.positive, parent.negative, parent.runtime, parent.model) != (
                self.positive.raw, self.negative.raw, self.runtime.id, self.model.id
            ):
                return
            self._preview_pack = result
            self._preview_status = "Preview available"
            sizes = [len(side.outputs) for side in result]
            count = min(limit, sizes[0] * sizes[1] if sampler == Sampler.COMBINATORIAL else max(sizes))
            with QSignalBlocker(self.result_picker):
                self.result_picker.clear()
                for i in range(count):
                    self.result_picker.addItem(tr("Result {number}", number=i + 1))
            self.result_picker.setEnabled(self.result_picker.count() > 1)
            self.trace_button.setEnabled(True)
            # A missing reference or unsupported expression cannot be frozen as a resolved prompt.
            self.freeze_button.setEnabled(not any(side.diagnostics for side in result))
            self._show_expansion()
            self._status()

        def failed():
            if preview_id == self._preview_id and self._preview_status == "Running":
                self._preview_status = "Failed"
                self.expansion_label.setText(tr("Expansion failed."))
                self._status()

        self._start_job(run, done, "Expansion failed", failed)

    def _expanded_pair(self):
        if self._preview_pack is None:
            return "", ""
        index = max(0, self.result_picker.currentIndex())
        positive, negative = self._preview_pack
        if positive.sampler == Sampler.COMBINATORIAL and negative.outputs:
            pi, ni = divmod(index, len(negative.outputs))
            return positive.outputs[pi], negative.outputs[ni]
        return tuple(side.outputs[index % len(side.outputs)] if side.outputs else "" for side in self._preview_pack)

    def _show_expansion(self):
        if self._preview_pack is None:
            return
        positive, negative = self._expanded_pair()
        self.expansion_text.setPlainText(f"{tr('Positive')}\n{positive}\n\n{tr('Negative')}\n{negative}")
        statuses = []
        for label, side in zip(("Positive", "Negative"), self._preview_pack):
            count = tr("{count} preview", count=len(side.outputs))
            if side.truncated:
                count += tr(" · limit reached")
            elif side.estimated is not None:
                count = tr("{count} combinations", count=side.estimated)
            if side.diagnostics:
                count += tr(" · {count} warnings", count=len(side.diagnostics))
            statuses.append(f"{tr(label)}: {count}")
        if self._preview_pack[0].sampler == Sampler.COMBINATORIAL:
            sizes = [len(side.outputs) for side in self._preview_pack]
            if sizes[0] * sizes[1] > self.result_picker.count():
                statuses.append(tr("Pairs shown: {count} · limit reached", count=self.result_picker.count()))
        self.expansion_label.setText("    |    ".join(statuses))

    def show_trace(self):
        if self._preview_pack is None:
            return
        dialog = QDialog(self._prompt_dialog_parent())
        dialog.setWindowTitle(tr("Expansion Details"))
        dialog.resize(760, 500)
        layout = QVBoxLayout(dialog)
        text = readonly()
        lines = []
        for label, source, side in zip(("Positive", "Negative"), (self.positive.raw, self.negative.raw), self._preview_pack):
            lines.extend([tr(label), tr("Source: {source}", source=source)])
            lines.extend(f"{tr(stage)}  {before}  →  {after}" for stage, before, after in side.trace)
            lines.extend(f"{name}  {location}  SHA256 {digest}" for name, location, digest in side.references)
            lines.extend(f"{issue.rule_id}  {translated_detail(issue.message)}" for issue in side.diagnostics)
            lines.append("")
        text.setPlainText("\n".join(lines))
        layout.addWidget(text)
        layout.addWidget(button("Close", dialog.accept))
        dialog.exec()

    def freeze(self):
        if not self._preview_pack or not self.freeze_button.isEnabled():
            return
        parent = self._prompt()
        positive, negative = self._expanded_pair()
        title, ok = QInputDialog.getText(self._prompt_dialog_parent(), tr("Freeze Expansion"), tr("Variant title"),
                                         text=parent.title + tr(" — Frozen"))
        if ok and title.strip():
            entries = self._preview_pack
            details = {"seed": entries[0].seed, "runtime": entries[0].runtime, "sampler": entries[0].sampler,
                       "references": [side.references for side in entries], "positive": positive, "negative": negative}
            self._make_variant(replace(parent, id=None, title=title.strip(), positive=positive,
                                       negative=negative), details)

    def import_prompt(self):
        file, _ = QFileDialog.getOpenFileName(self, tr("Import Prompt"), "",
                                             file_filters("Prompt files (*.txt *.md *.json)", "All files (*)"))
        if file:
            self.open_prompt_file(Path(file))

    def open_prompt_file(self, path):
        if self._closing:
            return
        try:
            raw = path.read_bytes().decode("utf-8-sig")
            prompt = Prompt(title=path.stem, positive=raw)
            if path.suffix.casefold() == ".json":
                content = json.loads(raw)
                if not isinstance(content, dict):
                    raise ValueError("Expected a PromptNote JSON object.")
                prompt = replace(prompt, **{key: content[key] for key in Prompt.__dataclass_fields__
                                            if key in content and key != "id"})
                if any(not isinstance(getattr(prompt, key), str) for key in (
                    "title", "folder", "tags", "runtime", "model", "positive", "negative", "notes", "remark1", "remark2"
                )):
                    raise ValueError("Expected text fields in the prompt JSON.")
                if not isinstance(prompt.rating, int) or not 0 <= prompt.rating <= 5 or prompt.favorite not in (0, 1):
                    raise ValueError("Invalid rating or favorite value in the prompt JSON.")
                legacy_remarks = {}
                for field, profile_key, profiles in (("remark1", "runtime", self.runtimes),
                                                     ("remark2", "model", self.models)):
                    if field not in content and profile_key in content:
                        key = getattr(prompt, profile_key)
                        profile = profiles.get(key)
                        legacy_remarks[field] = profile.name if profile else key
                prompt = replace(prompt, **legacy_remarks)
            elif path.suffix.casefold() == ".md":
                prompt = replace(prompt, **import_markdown(raw))
            if self._confirm_leave():
                self.load_prompt(prompt, imported=True)
        except (OSError, ValueError, TypeError) as error:
            self._error("Prompt import failed", error)

    def export_prompt(self):
        file, selected = QFileDialog.getSaveFileName(
            self, tr("Export Prompt"), "", file_filters("PromptNote JSON (*.json)", "Markdown (*.md)", "Plain text (*.txt)"),
        )
        if not file:
            return
        prompt = self._prompt()
        if "JSON" in selected:
            text = json.dumps({key: value for key, value in asdict(prompt).items() if key != "id"},
                              ensure_ascii=False, indent=2)
        elif "Markdown" in selected:
            text = export_markdown(prompt)
        else:
            text = self.active_editor.raw
        try:
            Path(file).write_bytes(text.encode("utf-8"))
        except OSError as error:
            self._error("Export failed", error)

    def backup(self):
        file, _ = QFileDialog.getSaveFileName(self, tr("Back Up Library"), "promptnote-backup.sqlite3",
                                              file_filters("SQLite database (*.sqlite3)"))
        if file:
            try:
                self.library.backup(Path(file))
            except (OSError, sqlite3.Error, ValueError) as error:
                self._error("Backup failed", error)
            else:
                self.statusBar().showMessage(tr("Library backup saved"), 4000)

    def _error(self, title, message):
        QMessageBox.warning(self._prompt_dialog_parent(), tr(title), translated_detail(str(message)))
