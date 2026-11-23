from dataclasses import asdict, replace
import json

from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QCheckBox, QColorDialog, QComboBox, QDialog, QDialogButtonBox, QDoubleSpinBox, QFileDialog, QFormLayout,
    QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem, QMessageBox, QPlainTextEdit,
    QPushButton, QSpinBox, QTabWidget, QVBoxLayout, QWidget,
)
from PySide6.QtCore import QSignalBlocker, Qt

from .browser import FOLDER_ICON_CUSTOM_RANGE, FOLDER_ICON_MARGIN_RANGE, FOLDER_ICON_PRESETS, read_thumbnail
from .core.lint import FragmentContext, RULES, Severity
from .core.semantic import ASSET_CATEGORY, ASSET_TYPES, category_id
from .custom_lint import CUSTOM_RULE_PREFIX, CUSTOM_RULE_SEVERITY, CustomLintRule, read_custom_rules
from .editor import DIAGNOSTIC_COLORS, EDITOR_FONT_SIZE_RANGE, SYNTAX_COLORS, EditorOptions, PromptEditor
from .file_drop import accept_file_drop, dropped_local_file
from .i18n import LANGUAGES, file_filters, preferred_language, tr, translated_detail


def dialog_buttons(dialog, *, apply=False):
    flags = QDialogButtonBox.StandardButton.Cancel
    flags |= QDialogButtonBox.StandardButton.Apply if apply else QDialogButtonBox.StandardButton.Ok
    buttons = QDialogButtonBox(flags)
    if apply:
        buttons.button(QDialogButtonBox.StandardButton.Apply).clicked.connect(dialog.accept)
    else:
        buttons.accepted.connect(dialog.accept)
    buttons.rejected.connect(dialog.reject)
    return buttons


def preview(parent, title, content):
    dialog = QDialog(parent)
    dialog.setWindowTitle(tr(title))
    dialog.resize(780, 480)
    layout = QVBoxLayout(dialog)
    text = QPlainTextEdit(content)
    text.setReadOnly(True)
    text.setFont(parent.editor_font)
    layout.addWidget(text)
    layout.addWidget(dialog_buttons(dialog, apply=True))
    return dialog.exec() == QDialog.DialogCode.Accepted


class ThumbnailDialog(QDialog):
    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowTitle(tr("Set Thumbnail"))
        self.setAcceptDrops(True)
        self.resize(420, 235)
        self.thumbnail = None

        layout = QVBoxLayout(self)
        target = QLabel(tr("Drop an image file here"))
        target.setObjectName("ThumbnailDropTarget")
        target.setAlignment(Qt.AlignmentFlag.AlignCenter)
        target.setWordWrap(True)
        target.setMinimumHeight(130)
        layout.addWidget(target, 1)
        self.error = QLabel()
        self.error.setTextFormat(Qt.TextFormat.PlainText)
        self.error.setWordWrap(True)
        self.error.hide()
        layout.addWidget(self.error)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        self.browse = buttons.addButton(tr("Open Folder and Choose Image…"), QDialogButtonBox.ButtonRole.ActionRole)
        self.browse.clicked.connect(self._browse)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def dragEnterEvent(self, event):
        if dropped_local_file(event) is not None:
            accept_file_drop(event)
        else:
            event.ignore()

    def dropEvent(self, event):
        path = dropped_local_file(event)
        if path is not None and self._load_thumbnail(str(path)):
            accept_file_drop(event)
        else:
            event.ignore()

    def _browse(self):
        filename, _ = QFileDialog.getOpenFileName(self, tr("Set Thumbnail"), "",
                                                   file_filters("Image files (*.png *.jpg *.jpeg *.webp *.bmp *.gif)"))
        if filename:
            self._load_thumbnail(filename)

    def _load_thumbnail(self, filename):
        try:
            self.thumbnail = read_thumbnail(filename)
        except (OSError, ValueError) as error:
            self.error.setText(f'{tr("Could not read image")}\n{error}')
            self.error.show()
            return False
        self.accept()
        return True


class AssetDialog(QDialog):
    def __init__(self, parent, asset, categories, selected=()):
        super().__init__(parent)
        self.setWindowTitle(tr("Edit Entry") if asset.id else tr("Register Entry"))
        self.resize(650, 650)
        self.original = asset
        self.asset = asset
        self.memberships = []
        layout = QVBoxLayout(self)
        tabs = QTabWidget()
        layout.addWidget(tabs)

        form_page = QWidget()
        form = QFormLayout(form_page)
        self.kind = QComboBox()
        for kind in ASSET_TYPES:
            self.kind.addItem(tr(kind), kind)
        self.kind.setCurrentIndex(max(0, self.kind.findData(asset.type)))
        self.name = QLineEdit(asset.name)
        self.category = QComboBox()
        self.category.addItem(tr("Uncategorized"), None)
        for row in categories:
            self.category.addItem(tr(row["label"]), row["id"])
        self.category.setCurrentIndex(max(0, self.category.findData(asset.category)))
        self.positive = PromptEditor("Positive fragment or wildcard values, one per line")
        self.positive.load_source(asset.positive)
        self.negative = PromptEditor("Negative fragment")
        self.negative.load_source(asset.negative)
        self.flags = QHBoxLayout()
        self.favorite = QCheckBox(tr("Favorite"))
        self.favorite.setChecked(bool(asset.favorite))
        self.pinned = QCheckBox(tr("Pinned"))
        self.pinned.setChecked(bool(asset.pinned))
        self.deprecated = QCheckBox(tr("Deprecated"))
        self.deprecated.setChecked(bool(asset.deprecated))
        for box in (self.favorite, self.pinned, self.deprecated):
            self.flags.addWidget(box)
        self.flags.addStretch()
        form.addRow(tr("Type"), self.kind)
        form.addRow(tr("Name"), self.name)
        form.addRow(tr("Primary category"), self.category)
        form.addRow(tr("Positive"), self.positive)
        form.addRow(tr("Negative"), self.negative)
        form.addRow(self.flags)
        tabs.addTab(form_page, tr("Content"))

        details_page = QWidget()
        details = QFormLayout(details_page)
        self.alias = QLineEdit(asset.alias)
        self.translation = QLineEdit(asset.translation)
        self.source = QLineEdit(asset.source)
        self.notes = QPlainTextEdit(asset.notes)
        self.context = QComboBox()
        for context in FragmentContext:
            self.context.addItem(tr(context.value), context.value)
        self.context.setCurrentIndex(max(0, self.context.findData(asset.context)))
        self.insertion = QComboBox()
        self.insertion.addItem(tr("Insert copy"), "copy")
        self.insertion.addItem(tr("Raw copy"), "raw")
        if asset.insertion not in ("copy", "raw"):
            self.insertion.addItem(asset.insertion, asset.insertion)
        self.insertion.setCurrentIndex(max(0, self.insertion.findData(asset.insertion)))
        self.extra_categories = QListWidget()
        for row in categories:
            item = QListWidgetItem(tr(row["label"]), self.extra_categories)
            item.setData(Qt.ItemDataRole.UserRole, row["id"])
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Checked if row["id"] in selected else Qt.CheckState.Unchecked)
        details.addRow(tr("Aliases, comma-separated"), self.alias)
        details.addRow(tr("Translations"), self.translation)
        details.addRow(tr("Source"), self.source)
        details.addRow(tr("Context"), self.context)
        details.addRow(tr("Insertion"), self.insertion)
        details.addRow(tr("Additional categories"), self.extra_categories)
        details.addRow(tr("Notes"), self.notes)
        tabs.addTab(details_page, tr("Dictionary"))

        bundle_page = QWidget()
        bundle = QVBoxLayout(bundle_page)
        self.bundle = QPlainTextEdit(json.dumps(asset.metadata, ensure_ascii=False, indent=2))
        self.bundle.setFont(parent.editor_font)
        self.bundle_hint = QLabel()
        self.bundle_hint.setWordWrap(True)
        bundle.addWidget(self.bundle_hint)
        bundle.addWidget(self.bundle)
        tabs.addTab(bundle_page, tr("Bundle data"))
        self.kind.currentIndexChanged.connect(lambda: self._set_type(self.kind.currentData()))
        self._update_bundle_hint(asset.type)
        layout.addWidget(dialog_buttons(self))

    def _update_bundle_hint(self, kind):
        keys = {
            "Character": "identity, series, species, appearance, outfit, accessories, lora, triggers, exclusion",
            "Situation": "participants, action, interaction, pose, expression, location, background, camera, lighting",
            "LoRA": "filename, base_model, triggers, weight, path",
            "Embedding": "filename, base_model, triggers, path",
        }.get(kind, "Use a JSON object for additional fields.")
        self.bundle_hint.setText(tr(keys))

    def _set_type(self, kind):
        key = ASSET_CATEGORY.get(kind, category_id(kind))
        if self.category.currentData() is None:
            self.category.setCurrentIndex(max(0, self.category.findData(key)))
        self._update_bundle_hint(kind)

    def accept(self):
        name = self.name.text().strip()
        if not name:
            self.name.setFocus()
            return
        try:
            metadata = json.loads(self.bundle.toPlainText())
            if not isinstance(metadata, dict):
                raise ValueError("Bundle data must be a JSON object.")
        except ValueError as error:
            QMessageBox.warning(self, tr("Invalid bundle data"), translated_detail(str(error)))
            return
        kind = self.kind.currentData()
        positive, negative = self.positive.raw, self.negative.raw
        if kind == "Tag" and not positive:
            positive = name
        self.asset = replace(self.original, name=name, type=kind, category=self.category.currentData(),
                             positive=positive, negative=negative, alias=self.alias.text(),
                             translation=self.translation.text(), notes=self.notes.toPlainText(),
                             source=self.source.text(), favorite=int(self.favorite.isChecked()),
                             pinned=int(self.pinned.isChecked()), deprecated=int(self.deprecated.isChecked()),
                             context=self.context.currentData(), insertion=self.insertion.currentData(), metadata=metadata)
        self.memberships = []
        for i in range(self.extra_categories.count()):
            item = self.extra_categories.item(i)
            if item.checkState() == Qt.CheckState.Checked:
                self.memberships.append(item.data(Qt.ItemDataRole.UserRole))
        super().accept()


class CustomRuleDialog(QDialog):
    def __init__(self, parent, rule=None):
        super().__init__(parent)
        self.setWindowTitle(tr("Edit Check Rule" if rule else "Add Check Rule"))
        self.resize(540, 250)
        self.rule = rule or CustomLintRule()
        form = QFormLayout(self)
        self.name = QLineEdit(self.rule.name)
        self.mode = QComboBox()
        for text, regex in (("Plain Text", False), ("Regular Expression", True)):
            self.mode.addItem(tr(text), regex)
        self.mode.setCurrentIndex(self.mode.findData(self.rule.regex))
        self.pattern = QLineEdit(self.rule.pattern)
        self.match_case = QCheckBox(tr("Match case"))
        self.match_case.setChecked(self.rule.match_case)
        self.message = QLineEdit(self.rule.message)
        self.message.setPlaceholderText(tr("Use the rule name if left blank"))
        self.error = QLabel()
        self.error.setTextFormat(Qt.TextFormat.PlainText)
        self.error.setWordWrap(True)
        self.error.hide()
        form.addRow(tr("Name"), self.name)
        form.addRow(tr("Match type"), self.mode)
        form.addRow(tr("Text to match"), self.pattern)
        form.addRow(self.match_case)
        form.addRow(tr("Message"), self.message)
        form.addRow(self.error)
        form.addRow(dialog_buttons(self))

    def accept(self):
        rule = CustomLintRule(self.name.text().strip(), self.pattern.text(), self.mode.currentData(),
                              self.match_case.isChecked(), self.message.text().strip())
        if not rule.name or not rule.pattern:
            self.error.setText(tr("Enter a rule name and text to match."))
            self.error.show()
            (self.name if not rule.name else self.pattern).setFocus()
            return
        expression = rule.expression()
        if not expression.isValid():
            self.error.setText(tr("Invalid regular expression ({error})", error=expression.errorString()))
            self.error.show()
            self.pattern.setFocus()
            return
        self.rule = rule
        super().accept()


class SettingsDialog(QDialog):
    def __init__(self, parent, settings, focus_rule=None):
        super().__init__(parent)
        self.setWindowTitle(tr("PromptNote Settings"))
        self.resize(640, 510)
        self.settings = dict(settings)
        layout = QVBoxLayout(self)
        tabs = QTabWidget()
        layout.addWidget(tabs)

        editor_page = QWidget()
        editor_form = QFormLayout(editor_page)
        options = EditorOptions.from_settings(settings)
        self.language = QComboBox()
        for label, code in LANGUAGES:
            self.language.addItem(label, code)
        self.language.setCurrentIndex(self.language.findData(preferred_language(settings)))
        self.font = QLineEdit(settings.get("font", "Cascadia Mono"))
        self.size = QSpinBox()
        self.size.setRange(*EDITOR_FONT_SIZE_RANGE)
        self.size.setValue(settings.get("font_size", 12))
        self.auto = QCheckBox(tr("Show suggestions while typing"))
        self.auto.setChecked(settings.get("autocomplete", True))
        self.line_numbers = QCheckBox(tr("Show line numbers"))
        self.line_numbers.setChecked(options.show_line_numbers)
        self.step = QDoubleSpinBox()
        self.step.setDecimals(3)
        self.step.setRange(0, 10)
        self.step.setSingleStep(0.01)
        self.step.setSpecialValueText(tr("Use the default"))
        self.step.setValue(settings.get("weight_step", 0))
        self.allow = QLineEdit(", ".join(settings.get("underscore_allowlist", [])))
        self.append_comma = QCheckBox(tr("Comma"))
        self.append_comma.setChecked(options.append_tag_comma)
        self.append_space = QCheckBox(tr("Space"))
        self.append_space.setChecked(options.append_tag_space)
        separators = QHBoxLayout()
        separators.addWidget(self.append_comma)
        separators.addWidget(self.append_space)
        separators.addStretch()
        self.trim_trailing_spaces = QCheckBox(tr("Trim trailing spaces on Enter"))
        self.trim_trailing_spaces.setChecked(options.trim_trailing_spaces)
        self.shift_tags = QCheckBox(tr("Edit underscores with Shift+click"))
        self.shift_tags.setChecked(options.shift_tag_underscores)
        self.shift_add = QCheckBox(tr("Allow adding underscores back"))
        self.shift_add.setChecked(options.shift_add_underscores)
        self.shift_add.setEnabled(self.shift_tags.isChecked())
        self.shift_tags.toggled.connect(self.shift_add.setEnabled)
        editor_form.addRow(tr("Language / 言語"), self.language)
        editor_form.addRow(tr("Editor font"), self.font)
        editor_form.addRow(tr("Font size"), self.size)
        editor_form.addRow(self.line_numbers)
        editor_form.addRow(tr("Autocomplete"), self.auto)
        editor_form.addRow(tr("After tag completion (Tab)"), separators)
        editor_form.addRow(self.trim_trailing_spaces)
        editor_form.addRow(self.shift_tags)
        editor_form.addRow(self.shift_add)
        editor_form.addRow(tr("Weight step"), self.step)
        editor_form.addRow(tr("Underscore exceptions"), self.allow)
        tabs.addTab(editor_page, tr("Editor"))

        library_page = QWidget()
        library_form = QFormLayout(library_page)
        self.confirm_thumbnail_drop = QCheckBox(tr("Confirm before registering a dropped thumbnail"))
        self.confirm_thumbnail_drop.setChecked(settings.get("confirm_thumbnail_drop", True))
        library_form.addRow(self.confirm_thumbnail_drop)
        self.show_folder_badge = QCheckBox(tr("Show folder icon in the lower-left corner"))
        self.show_folder_badge.setChecked(settings.get("show_folder_badge", True))
        library_form.addRow(self.show_folder_badge)
        self.folder_icon_sizes = {}
        labels = {"small": "Small (75%)", "medium": "Medium (100%)", "large": "Large (150%)", "custom": "Custom"}
        for position, label in (("center", "Center folder icon without thumbnail"), ("badge", "Lower-left folder icon size")):
            preset = QComboBox()
            for value in (*FOLDER_ICON_PRESETS, "custom"):
                preset.addItem(tr(labels[value]), value)
            index = preset.findData(settings.get(f"folder_{position}_icon_size", "medium"))
            preset.setCurrentIndex(index if index >= 0 else preset.findData("medium"))
            scale = QSpinBox()
            scale.setRange(*FOLDER_ICON_CUSTOM_RANGE)
            scale.setSuffix(" %")
            scale.setValue(settings.get(f"folder_{position}_icon_custom", 100))
            scale.setEnabled(preset.currentData() == "custom")
            preset.currentIndexChanged.connect(lambda _, combo=preset, spin=scale: spin.setEnabled(combo.currentData() == "custom"))
            row = QHBoxLayout()
            row.addWidget(preset, 1)
            row.addWidget(scale)
            library_form.addRow(tr(label), row)
            self.folder_icon_sizes[position] = preset, scale
        self.folder_icon_margins = {}
        for edge, label in (("left", "Folder icon left margin"), ("bottom", "Folder icon bottom margin")):
            margin = QSpinBox()
            margin.setRange(*FOLDER_ICON_MARGIN_RANGE)
            margin.setSpecialValueText(tr("Automatic"))
            margin.setSuffix(" px")
            margin.setValue(settings.get(f"folder_badge_{edge}", -1))
            library_form.addRow(tr(label), margin)
            self.folder_icon_margins[edge] = margin
        tabs.addTab(library_page, tr("Library"))

        lint_page = QWidget()
        lint_layout = QHBoxLayout(lint_page)
        self.rule_list = QListWidget()
        self.rule_levels = dict(settings.get("lint_rules", {}))
        self.custom_rules = read_custom_rules(settings)
        for rule_id, rule in RULES.items():
            item = self._add_rule_item(rule_id, rule_id)
            item.setToolTip(tr(rule.title))
        for rule_id, rule in self.custom_rules.items():
            self._add_rule_item(rule_id, rule.name)
        left = QVBoxLayout()
        left.addWidget(self.rule_list, 1)
        controls = QHBoxLayout()
        self.add_rule = QPushButton(tr("Add Rule…"))
        self.edit_rule = QPushButton(tr("Edit Rule…"))
        self.remove_rule = QPushButton(tr("Remove Rule"))
        self.add_rule.clicked.connect(lambda: self._edit_custom_rule(add=True))
        self.edit_rule.clicked.connect(lambda: self._edit_custom_rule())
        self.remove_rule.clicked.connect(self._remove_custom_rule)
        for control in (self.add_rule, self.edit_rule, self.remove_rule):
            controls.addWidget(control)
        left.addLayout(controls)
        lint_layout.addLayout(left, 1)
        right = QVBoxLayout()
        self.rule_label = QLabel()
        self.rule_label.setTextFormat(Qt.TextFormat.PlainText)
        self.rule_label.setWordWrap(True)
        self.level = QComboBox()
        for level in ("Default", "Off", *(severity.value for severity in Severity)):
            self.level.addItem(tr(level), level)
        right.addWidget(self.rule_label)
        level_form = QFormLayout()
        level_form.addRow(tr("Severity"), self.level)
        right.addLayout(level_form)
        right.addStretch()
        lint_layout.addLayout(right, 1)
        self.rule_list.currentItemChanged.connect(self._show_rule)
        self.rule_list.itemDoubleClicked.connect(lambda *_: self._edit_custom_rule())
        self.level.currentIndexChanged.connect(self._set_rule)
        focused = next((i for i in range(self.rule_list.count())
                        if self.rule_list.item(i).data(Qt.ItemDataRole.UserRole) == focus_rule), 0)
        self.rule_list.setCurrentRow(focused)
        tabs.addTab(lint_page, tr("Lint Rules"))

        colors_page = QWidget()
        colors = QFormLayout(colors_page)
        self.category_colors = QCheckBox(tr("Color tags by category"))
        self.category_colors.setChecked(options.semantic_category_colors)
        self.body_colors = QCheckBox(tr("Tint body-part words"))
        self.body_colors.setChecked(options.body_part_colors)
        self.branch_backgrounds = QCheckBox(tr("Tint prompt branches (hold Ctrl to show nesting)"))
        self.branch_backgrounds.setChecked(options.branch_backgrounds)
        self.match_brackets = QCheckBox(tr("Highlight matching brackets"))
        self.match_brackets.setChecked(options.match_brackets)
        self.color_bracket_levels = QCheckBox(tr("Color brackets by nesting level"))
        self.color_bracket_levels.setChecked(options.color_bracket_levels)
        self.literal_colors = QComboBox()
        for label, mode in (("Off", "off"), ("Color word only", "word"), ("Color and following noun", "noun")):
            self.literal_colors.addItem(tr(label), mode)
        self.literal_colors.setCurrentIndex(max(0, self.literal_colors.findData(options.tag_color_mode)))
        colors.addRow(tr("Named colors"), self.literal_colors)
        colors.addRow(self.body_colors)
        colors.addRow(self.category_colors)
        colors.addRow(self.branch_backgrounds)
        colors.addRow(self.match_brackets)
        colors.addRow(self.color_bracket_levels)
        self.colors = {key: dict(settings.get(key, {})) for key in ("syntax_colors", "diagnostic_colors")}
        self.color_groups = QComboBox()
        self.color_groups.addItem(tr("Syntax"), "syntax_colors")
        self.color_groups.addItem(tr("Diagnostic"), "diagnostic_colors")
        self.color_names = QComboBox()
        self.color_button = QPushButton(tr("Choose color…"))
        self.color_button.clicked.connect(self._choose_color)
        self.color_groups.currentIndexChanged.connect(self._show_colors)
        self.color_names.currentIndexChanged.connect(self._color_sample)
        colors.addRow(tr("Layer"), self.color_groups)
        colors.addRow(tr("Item"), self.color_names)
        colors.addRow(self.color_button)
        self._show_colors()
        tabs.addTab(colors_page, tr("Colors"))
        if focus_rule:
            tabs.setCurrentWidget(lint_page)
        layout.addWidget(dialog_buttons(self))

    def _add_rule_item(self, key, label):
        item = QListWidgetItem(label, self.rule_list)
        item.setData(Qt.ItemDataRole.UserRole, key)
        return item

    def _show_rule(self, item, _previous=None):
        key = item.data(Qt.ItemDataRole.UserRole) if item is not None else None
        custom = self.custom_rules.get(key)
        self.edit_rule.setEnabled(custom is not None)
        self.remove_rule.setEnabled(custom is not None)
        self.level.setEnabled(key is not None)
        details = ""
        if custom is not None:
            mode = tr("Regular Expression" if custom.regex else "Plain Text")
            severity = tr(CUSTOM_RULE_SEVERITY.value)
            details = f"{custom.name}\n\n{mode}\n{custom.pattern}"
            if custom.message:
                details += f"\n\n{custom.message}"
            details += "\n\n" + tr("Default severity ({severity})", severity=severity)
        elif key in RULES:
            rule = RULES[key]
            details = f"{tr(rule.title)}\n\n" + tr("Default severity ({severity})", severity=tr(rule.severity.value))
        self.rule_label.setText(details)
        with QSignalBlocker(self.level):
            self.level.setCurrentIndex(max(0, self.level.findData(self.rule_levels.get(key, "Default"))))

    def _set_rule(self, index):
        item = self.rule_list.currentItem()
        if item is None:
            return
        key = item.data(Qt.ItemDataRole.UserRole)
        value = self.level.itemData(index)
        if value == "Default":
            self.rule_levels.pop(key, None)
        else:
            self.rule_levels[key] = value

    def _edit_custom_rule(self, *, add=False):
        item = None if add else self.rule_list.currentItem()
        key = item.data(Qt.ItemDataRole.UserRole) if item is not None else None
        if not add and key not in self.custom_rules:
            return
        dialog = CustomRuleDialog(self, self.custom_rules.get(key))
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return

        rule = dialog.rule
        if item is None:
            number = 1
            while f"{CUSTOM_RULE_PREFIX}{number:03d}" in self.custom_rules:
                number += 1
            key = f"{CUSTOM_RULE_PREFIX}{number:03d}"
            item = self._add_rule_item(key, rule.name)
        else:
            item.setText(rule.name)
        self.custom_rules[key] = rule
        self.rule_list.setCurrentItem(item)
        self._show_rule(item)

    def _remove_custom_rule(self):
        item = self.rule_list.currentItem()
        if item is not None and (key := item.data(Qt.ItemDataRole.UserRole)) in self.custom_rules:
            del self.custom_rules[key]
            self.rule_levels.pop(key, None)
            self.rule_list.takeItem(self.rule_list.row(item))

    def _show_colors(self):
        self.color_names.clear()
        for key in SYNTAX_COLORS if self.color_groups.currentIndex() == 0 else DIAGNOSTIC_COLORS:
            self.color_names.addItem(tr(key), key)

    def _color(self):
        group = self.color_groups.currentData()
        name = self.color_names.currentData()
        defaults = SYNTAX_COLORS if group == "syntax_colors" else DIAGNOSTIC_COLORS
        return self.colors[group].get(name, defaults.get(name, "#ffffff"))

    def _color_sample(self):
        self.color_button.setText(f"{tr('Choose color…')}  {self._color()}")
        self.color_button.setStyleSheet(f"color: {self._color()}")

    def _choose_color(self):
        color = QColorDialog.getColor(QColor(self._color()), self)
        if color.isValid():
            self.colors[self.color_groups.currentData()][self.color_names.currentData()] = color.name()
            self._color_sample()

    def accept(self):
        options = EditorOptions(
            append_tag_comma=self.append_comma.isChecked(),
            append_tag_space=self.append_space.isChecked(),
            trim_trailing_spaces=self.trim_trailing_spaces.isChecked(),
            shift_tag_underscores=self.shift_tags.isChecked(),
            shift_add_underscores=self.shift_add.isChecked(),
            semantic_category_colors=self.category_colors.isChecked(),
            body_part_colors=self.body_colors.isChecked(),
            tag_color_mode=self.literal_colors.currentData(),
            branch_backgrounds=self.branch_backgrounds.isChecked(),
            match_brackets=self.match_brackets.isChecked(),
            color_bracket_levels=self.color_bracket_levels.isChecked(),
            show_line_numbers=self.line_numbers.isChecked(),
        )
        self.settings.update({
            "ui_language": self.language.currentData(),
            "font": self.font.text().strip() or "Cascadia Mono", "font_size": self.size.value(),
            "autocomplete": self.auto.isChecked(), "weight_step": self.step.value(),
            "confirm_thumbnail_drop": self.confirm_thumbnail_drop.isChecked(),
            "show_folder_badge": self.show_folder_badge.isChecked(),
            "underscore_allowlist": [tag.strip() for tag in self.allow.text().split(",") if tag.strip()],
            "lint_rules": self.rule_levels,
            "custom_lint_rules": {key: asdict(rule) for key, rule in self.custom_rules.items()},
            **self.colors, **asdict(options),
        })
        for position, (preset, scale) in self.folder_icon_sizes.items():
            self.settings[f"folder_{position}_icon_size"] = preset.currentData()
            self.settings[f"folder_{position}_icon_custom"] = scale.value()
        for edge, margin in self.folder_icon_margins.items():
            self.settings[f"folder_badge_{edge}"] = margin.value()
        super().accept()
