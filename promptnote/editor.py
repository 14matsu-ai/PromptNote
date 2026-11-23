from bisect import bisect_right
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from html import escape
from json import loads
import re

from PySide6.QtCore import QEvent, QMimeData, QPoint, QRect, QStringListModel, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QGuiApplication, QKeySequence, QPainter, QSyntaxHighlighter, QTextCharFormat, QTextCursor
from PySide6.QtWidgets import QCompleter, QInputDialog, QMenu, QPlainTextEdit, QTextEdit, QToolTip, QWidget

from .core.ast import Kind
from .core.insertion import tag_suffix
from .core.lint import Edit, Severity, editable_tags, toggle_tag_underscores
from .core.parser import parse
from .core.semantic import simple_tag, tag_key
from .core.tag_colors import tag_color_spans
from .file_drop import PROMPT_SUFFIXES, accept_file_drop, dropped_local_file
from .i18n import tr, translated_diagnostic


SYNTAX_COLORS = {
    "Attention": "#83abea", "WeightedAttention": "#83abea", "Weight": "#ebb87a",
    "PromptSchedule": "#6ebdcc", "AlternatingPrompt": "#6ebdcc", "DynamicChoice": "#c3a1f2",
    "WeightedChoice": "#c3a1f2", "MultiChoice": "#c3a1f2", "WildcardReference": "#d3abe9",
    "WildcardGlob": "#d3abe9", "VariableAssignment": "#8ac6ee", "VariableReference": "#8ac6ee",
    "TemplateCall": "#d3abe9", "WrapExpression": "#c3a1f2", "NetworkReference": "#ec9d80",
    "LoRAReference": "#ec9d80", "HypernetworkReference": "#ec9d80", "EmbeddingReference": "#8cd5b8",
    "BreakNode": "#edbd7d", "Comment": "#8b9aa9", "EscapedCharacter": "#8ad3c1",
    "Separator": "#a8b6c4", "Syntax": "#a8b6c4", "UnknownNode": "#98a6b7",
}
DIAGNOSTIC_COLORS = {Severity.ERROR: "#ef8f92", Severity.WARNING: "#eab575",
                     Severity.STYLE: "#8cc6ef", Severity.INFO: "#a3b4c7"}
BRANCH_GROUPS = frozenset({Kind.CHOICE, Kind.WEIGHTED_CHOICE, Kind.MULTI, Kind.WRAP,
                           Kind.ALTERNATING, Kind.SCHEDULE})
BRANCH_TINTS = ("#ad91ef", "#64c6b7")
BRANCH_DELIMITER_TINT = "#bbb8ed"
BRACKET_PAIRS = {"(": ")", "[": "]", "{": "}"}
BRACKET_COLORS = ("#89d9ed", "#c6a6f8", "#f2c584", "#9bdcb1", "#f3a4ae")
EDITOR_FONT_SIZE_RANGE = (8, 32)
LINE_NUMBER_LEFT_PADDING = 6
LINE_NUMBER_RIGHT_PADDING = 12
NEWLINE = re.compile(r"\r\n|[\r\u2028\u2029]")


@dataclass(frozen=True, slots=True)
class EditorOptions:
    append_tag_comma: bool = True
    append_tag_space: bool = True
    trim_trailing_spaces: bool = True
    shift_tag_underscores: bool = True
    shift_add_underscores: bool = True
    semantic_category_colors: bool = True
    body_part_colors: bool = True
    tag_color_mode: str = "noun"
    branch_backgrounds: bool = True
    match_brackets: bool = True
    color_bracket_levels: bool = False
    show_line_numbers: bool = False

    @classmethod
    def from_settings(cls, settings):
        defaults = cls()
        values = {key: settings.get(key, getattr(defaults, key)) for key in cls.__dataclass_fields__}
        if values["tag_color_mode"] == "tag":
            values["tag_color_mode"] = "noun"
        return cls(**values)


class SourceMap:
    """Map Python source offsets to Qt's normalized UTF-16 text positions."""
    def __init__(self, raw):
        self.view = NEWLINE.sub("\n", raw)
        self.positions = [0]
        self.offsets = [0]
        position = 0
        offset = 0
        while offset < len(raw):
            character = raw[offset]
            width = 2 if ord(character) > 0xFFFF else 1
            if character == "\r" and raw[offset + 1:offset + 2] == "\n":
                self.positions.append(position)
                offset += 1
            offset += 1
            position += width
            self.positions.append(position)
            self.offsets.extend([offset] * width)

    def offset(self, position):
        position = min(max(0, position), len(self.offsets) - 1)
        return self.offsets[position]


class Highlighter(QSyntaxHighlighter):
    def __init__(self, document):
        super().__init__(document)
        self.spans = []
        self.ends = []
        self.matched_brackets = ()

    def update_spans(self, spans, matched_brackets=None):
        self.spans = spans
        self.ends = [end for _, end, _ in spans]
        self.matched_brackets = matched_brackets or ()
        self.rehighlight()

    def update_bracket_match(self, pair):
        updated = pair or ()
        affected = set(self.matched_brackets) | set(updated)
        self.matched_brackets = updated
        blocks = {}
        for position in affected:
            block = self.document().findBlock(position)
            if block.isValid():
                blocks[block.position()] = block
        for block in blocks.values():
            self.rehighlightBlock(block)

    def highlightBlock(self, text):
        start = self.currentBlock().position()
        end = start + self.currentBlock().length() - 1
        index = bisect_right(self.ends, start)
        while index < len(self.spans):
            left, right, color = self.spans[index]
            if left >= end:
                break
            self.setFormat(max(start, left) - start, min(end, right) - max(start, left), QColor(color))
            index += 1
        for position in self.matched_brackets:
            if start <= position < end:
                offset = position - start
                bracket_format = self.format(offset)
                bracket_format.setFontWeight(QFont.Weight.Bold)
                self.setFormat(offset, 1, bracket_format)


class LineNumberArea(QWidget):
    def __init__(self, editor):
        super().__init__(editor)
        self.editor = editor
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)

    def paintEvent(self, event):
        self.editor.paint_line_numbers(self, event.rect())


class PromptEditor(QPlainTextEdit):
    sourceChanged = Signal()
    fontSizeChanged = Signal(int)
    completeRequested = Signal(object)
    completionAccepted = Signal(object, int, int)
    assetRequested = Signal(str)
    selectionCommaFixRequested = Signal(int, int)
    diagnosticMenuRequested = Signal(object, object)
    promptFileDropped = Signal(object)

    def __init__(self, placeholder):
        super().__init__()
        self.setPlaceholderText(tr(placeholder))
        self.setTabChangesFocus(True)
        self._raw = ""
        self._mapping = SourceMap("")
        self._loading = False
        self._pending_change = None
        self._undo_states = {0: ""}
        self._undo_steps = 0
        self.auto_completion = True
        self.runtime = None
        self.model = None
        self.weight_step = None
        self.underscore_allowlist = ()
        self.options = EditorOptions()
        self.accept_prompt_files = False
        self.line_number_area = LineNumberArea(self)
        self.line_number_area.hide()
        self._line_number_width = 0
        self.blockCountChanged.connect(self._update_line_number_geometry)
        self.updateRequest.connect(self._update_line_numbers)
        self._expanded_underscore_tags = set()
        self._space_delimited_prefix = ""
        self.document_ast = None
        self.findings = []
        self.dictionary = {}
        self.resources = {}
        self.highlighter = Highlighter(self.document())
        self._branch_selections = []
        self._diagnostic_selections = []
        self._bracket_pairs = {}
        self._bracket_selections = []
        self._matched_brackets = None
        self._show_branch_depth = False
        self._wheel_delta = 0
        self._wheel_modifier = Qt.KeyboardModifier.NoModifier
        self.document().contentsChange.connect(self._track_change)
        self.cursorPositionChanged.connect(self._update_bracket_match)
        self.selectionChanged.connect(self._update_bracket_match)
        self.completion_timer = QTimer(self, singleShot=True, interval=160)
        self.completion_timer.timeout.connect(lambda: self.completeRequested.emit(self))
        self.completer = QCompleter(self)
        self.completion_model = QStringListModel(self.completer)
        self.completer.setModel(self.completion_model)
        self.completer.setWidget(self)
        self.completer.setCompletionMode(QCompleter.CompletionMode.UnfilteredPopupCompletion)
        self.completer.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        self.completer.activated[str].connect(self._complete)
        self.candidates = {}
        self.completion_span = (0, 0)

    @property
    def raw(self):
        return self._raw

    def set_options(self, options):
        self.options = options
        self._update_line_number_geometry()

    def _update_line_number_geometry(self, *_):
        width = 0
        if self.options.show_line_numbers:
            digits = len(str(max(1, self.blockCount())))
            number_width = self.fontMetrics().horizontalAdvance("9" * digits)
            width = LINE_NUMBER_LEFT_PADDING + number_width + LINE_NUMBER_RIGHT_PADDING
        if width != self._line_number_width:
            self._line_number_width = width
            self.setViewportMargins(width, 0, 0, 0)
        viewport = self.viewport().geometry()
        self.line_number_area.setGeometry(viewport.left() - width, viewport.top(), width, viewport.height())
        self.line_number_area.setVisible(width > 0)

    def _update_line_numbers(self, rect, dy):
        if self._line_number_width:
            self._update_line_number_geometry()
            if dy:
                self.line_number_area.scroll(0, dy)
            else:
                self.line_number_area.update(0, rect.y(), self._line_number_width, rect.height())

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._update_line_number_geometry()

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() == QEvent.Type.FontChange and hasattr(self, "line_number_area"):
            self._update_line_number_geometry()

    def paint_line_numbers(self, area, dirty_rect):
        painter = QPainter(area)
        painter.fillRect(dirty_rect, QColor("#171f2a"))
        painter.setFont(self.font())
        painter.setPen(QColor("#9aadc0"))
        block = self.firstVisibleBlock()
        height = self.fontMetrics().height()
        number_width = area.width() - LINE_NUMBER_RIGHT_PADDING
        align = Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        while block.isValid():
            top = round(self.blockBoundingGeometry(block).translated(self.contentOffset()).top())
            if top > dirty_rect.bottom():
                break
            if block.isVisible() and top + height >= dirty_rect.top():
                bounds = QRect(0, top, number_width, height)
                painter.drawText(bounds, align, str(block.blockNumber() + 1))
            block = block.next()

    def _handle_prompt_file_drop(self, event):
        if not self.accept_prompt_files or not event.mimeData().hasUrls():
            return False
        path = dropped_local_file(event)
        if path is not None and path.suffix.lower() in PROMPT_SUFFIXES:
            accept_file_drop(event)
            if event.type() == QEvent.Type.Drop:
                self.promptFileDropped.emit(path)
        else:
            event.ignore()
        return True

    def dragEnterEvent(self, event):
        if not self._handle_prompt_file_drop(event):
            super().dragEnterEvent(event)

    def dragMoveEvent(self, event):
        if not self._handle_prompt_file_drop(event):
            super().dragMoveEvent(event)

    def dropEvent(self, event):
        if not self._handle_prompt_file_drop(event):
            super().dropEvent(event)

    def load_source(self, raw):
        self._loading = True
        try:
            self.completion_timer.stop()
            self.completer.popup().hide()
            self._raw = raw
            self._expanded_underscore_tags.clear()
            self._space_delimited_prefix = ""
            self._mapping = SourceMap(raw)
            self._bracket_pairs.clear()
            self._bracket_selections.clear()
            self._matched_brackets = None
            self.setPlainText(self._mapping.view)
            self.highlighter.update_spans([])
            self._branch_selections.clear()
            self._diagnostic_selections.clear()
            self.setExtraSelections([])
            self._undo_states = {0: raw}
            self._undo_steps = 0
        finally:
            self._loading = False

    def _track_change(self, position, removed, added):
        if self._loading or not (removed or added):
            return
        old = self._mapping
        cursor = QTextCursor(self.document())
        cursor.setPosition(min(position, self.document().characterCount() - 1))
        cursor.setPosition(min(position + added, self.document().characterCount() - 1),
                           QTextCursor.MoveMode.KeepAnchor)
        inserted = cursor.selectedText().replace("\u2029", "\n")
        first, last = old.offset(position), old.offset(position + removed)
        if self._pending_change is not None:
            requested = self._pending_change
            if NEWLINE.sub("\n", requested) == inserted:
                inserted = requested
        self._raw = self._raw[:first] + inserted + self._raw[last:]
        self._mapping = SourceMap(self._raw)
        steps = self.document().availableUndoSteps()
        if not self.document().isRedoAvailable():
            for index in tuple(self._undo_states):
                if index > self._undo_steps:
                    del self._undo_states[index]
            self._undo_states[steps] = self._raw
        elif steps in self._undo_states:
            target = self._undo_states[steps]
            view = self.document().toRawText().replace("\u2029", "\n")
            if NEWLINE.sub("\n", target) == view:
                self._raw, self._mapping = target, SourceMap(target)
        self._undo_steps = steps
        self._update_bracket_match()
        self.sourceChanged.emit()

    def undo(self):
        super().undo()
        self._recover_undo_source()

    def redo(self):
        states = self._undo_states.copy()
        super().redo()
        self._undo_states.update(states)
        self._recover_undo_source()

    def _recover_undo_source(self):
        state = self._undo_states.get(self.document().availableUndoSteps())
        if state is None or state == self.raw:
            return
        mapping = SourceMap(state)
        if mapping.view == self.document().toRawText().replace("\u2029", "\n"):
            self._raw, self._mapping = state, mapping
            self.sourceChanged.emit()

    def selection_offsets(self):
        cursor = self.textCursor()
        return self._mapping.offset(cursor.selectionStart()), self._mapping.offset(cursor.selectionEnd())

    def select_offsets(self, first, last):
        cursor = self.textCursor()
        cursor.setPosition(self._mapping.positions[first])
        cursor.setPosition(self._mapping.positions[last], QTextCursor.MoveMode.KeepAnchor)
        self.setTextCursor(cursor)
        self.ensureCursorVisible()

    def replace_raw(self, first, last, replacement):
        if self.raw[first:last] == replacement:
            return
        prior = self.raw
        wanted = prior[:first] + replacement + prior[last:]
        self.select_offsets(first, last)
        cursor = self.textCursor()
        self._pending_change = replacement
        try:
            cursor.beginEditBlock()
            cursor.insertText(NEWLINE.sub("\n", replacement))
            cursor.endEditBlock()
        finally:
            self._pending_change = None
        if self.raw != wanted:
            self._raw = wanted
            self._mapping = SourceMap(wanted)
            self._undo_states[self.document().availableUndoSteps()] = wanted
            self.sourceChanged.emit()
        self.setTextCursor(cursor)

    def replace_source(self, raw):
        first = 0
        old = self.raw
        shortest = min(len(old), len(raw))
        while first < shortest and old[first] == raw[first]:
            first += 1
        tail = 0
        while tail < shortest - first and old[-tail - 1] == raw[-tail - 1]:
            tail += 1
        # Editing half of an existing CRLF is not representable as a Qt selection.
        if 0 < first < len(old) and old[first - 1:first + 1] == "\r\n":
            first -= 1
        last = len(old) - tail
        if 0 < last < len(old) and old[last - 1:last + 1] == "\r\n":
            tail -= 1
        self.replace_raw(first, len(old) - tail, raw[first:len(raw) - tail])

    def insert_tag_fragment(self, first, last, fragment, inserted):
        if (self.runtime is not None and (self.options.append_tag_comma or self.options.append_tag_space)
                and fragment == fragment.strip() and inserted.endswith(fragment)
                and simple_tag(parse(fragment, self.runtime).children) is not None):
            source = self.raw[:first] + inserted + self.raw[last:]
            offset = first + len(inserted)
            suffix = self._completed_suffix(source, offset)
            if suffix is not None:
                end, delimiter = suffix
                self._replace_through_delimiter(first, last + end - offset, inserted + delimiter)
                return
        self.replace_raw(first, last, inserted)

    def _completed_suffix(self, raw, offset, *, typed_comma=False):
        if self.runtime is not None:
            return tag_suffix(raw, offset, self.runtime, comma=self.options.append_tag_comma and not typed_comma,
                              space=self.options.append_tag_space)
        return None

    def _replace_through_delimiter(self, first, last, text):
        self.completion_timer.stop()
        self.completer.popup().hide()
        self.replace_raw(first, last, text)
        offset = first + len(text)
        self.select_offsets(offset, offset)
        if (not self.options.append_tag_comma and self.options.append_tag_space
                and text.endswith((" ", "\t")) and not text.rstrip(" \t").endswith((",", "，", "、"))):
            self._space_delimited_prefix = self.raw[:offset]
        else:
            self._space_delimited_prefix = ""

    def completion_start(self, offset):
        prefix = self._space_delimited_prefix
        if (not self.options.append_tag_comma and self.options.append_tag_space
                and len(prefix) <= offset and self.raw.startswith(prefix)):
            return len(prefix)
        return 0

    def _finish_typed_tag(self, *, typed_comma=False):
        first, last = self.selection_offsets()
        if first != last or (typed_comma and not self.options.append_tag_space):
            return False
        raw = self.raw
        if typed_comma:
            raw = raw[:first] + "," + raw[first:]
        suffix = self._completed_suffix(raw, first, typed_comma=typed_comma)
        if suffix is None:
            return False
        end, delimiter = suffix
        self._replace_through_delimiter(first, end - int(typed_comma), delimiter)
        return True

    def _insert_trimmed_newline(self):
        first, last = self.selection_offsets()
        start = first
        while start > 0 and self.raw[start - 1] in " \t":
            start -= 1
        if start == first:
            return False
        self.completion_timer.stop()
        self.replace_raw(start, last, "\n")
        return True

    def insertFromMimeData(self, source):
        if source.hasText():
            first, last = self.selection_offsets()
            self.replace_raw(first, last, source.text())
        else:
            super().insertFromMimeData(source)

    def createMimeDataFromSelection(self):
        first, last = self.selection_offsets()
        data = QMimeData()
        data.setText(self.raw[first:last])
        return data

    def update_analysis(self, document, findings, dictionary, resources, syntax_colors, diagnostic_colors):
        self.document_ast, self.findings = document, findings
        self.dictionary, self.resources = dictionary, resources
        positions = self._mapping.positions
        spans = []
        backgrounds = []
        self._bracket_pairs = {}
        self._bracket_selections = []

        def visit(node, color="", depth=0, tint="", bracket_depth=0):
            base = syntax_colors.get(node.kind.value, "")
            if node.children:
                if self.options.match_brackets or self.options.color_bracket_levels:
                    bracket_depth += self._record_brackets(node, positions, bracket_depth)
                if self.options.branch_backgrounds and node.kind in BRANCH_GROUPS:
                    option = 0
                    for child in node.children:
                        child_tint = BRANCH_DELIMITER_TINT
                        if child.kind in (Kind.OPTION, Kind.WEIGHT):
                            child_tint = BRANCH_TINTS[option % len(BRANCH_TINTS)]
                            option += 1
                        visit(child, base or color, depth + 1, child_tint, bracket_depth)
                else:
                    for child in node.children:
                        visit(child, base or color, depth, tint, bracket_depth)
                return

            first, last = positions[node.start_offset], positions[node.end_offset]
            if first == last:
                return
            if depth:
                # Merge adjacent leaves in the same option to keep its background continuous.
                start = first
                if backgrounds and backgrounds[-1][1:] == (first, depth, tint):
                    start = backgrounds.pop()[0]
                backgrounds.append((start, last, depth, tint))
            if node.kind == Kind.TAG:
                tag = dictionary.get(tag_key(node.raw_text))
                for start, end, foreground in tag_color_spans(
                    node.raw_text, tag, categories=self.options.semantic_category_colors,
                    body_parts=self.options.body_part_colors, named_colors=self.options.tag_color_mode,
                ):
                    spans.append((positions[node.start_offset + start], positions[node.start_offset + end], foreground))
            else:
                if node.kind == Kind.SYNTAX:
                    base = color or base
                if base:
                    spans.append((first, last, base))

        visit(document)
        self._matched_brackets = self._brackets_at_cursor()
        self.highlighter.update_spans(spans, self._matched_brackets)
        self._branch_selections = [(self._extra_selection(first, last), depth, tint)
                                   for first, last, depth, tint in backgrounds]
        self._diagnostic_selections = []
        for finding in sorted(findings, key=lambda item: (item.severity == Severity.ERROR, item.severity == Severity.WARNING)):
            extra = self._extra_selection(positions[finding.start], positions[finding.end])
            extra.format.setUnderlineStyle(QTextCharFormat.UnderlineStyle.WaveUnderline)
            extra.format.setUnderlineColor(QColor(diagnostic_colors[finding.severity]))
            self._diagnostic_selections.append(extra)
        self._refresh_extra_selections()

    def _record_brackets(self, node, positions, depth):
        left, right = node.children[0], node.children[-1]
        if left.kind != Kind.SYNTAX or right.kind != Kind.SYNTAX:
            return False
        prefix = int(left.raw_text.startswith(("${", "%{")))
        opening = left.raw_text[prefix:prefix + 1]
        if opening not in BRACKET_PAIRS or right.raw_text != BRACKET_PAIRS[opening]:
            return False
        pair = (positions[left.start_offset + prefix], positions[right.start_offset])
        for position in pair:
            self._bracket_pairs[position] = pair
            if self.options.color_bracket_levels:
                selection = self._extra_selection(position, position + 1)
                selection.format.setForeground(QColor(BRACKET_COLORS[depth % len(BRACKET_COLORS)]))
                self._bracket_selections.append(selection)
        return True

    def _brackets_at_cursor(self):
        if (not self.options.match_brackets or not self._bracket_pairs
                or self.document_ast.raw_text != self.raw):
            return None
        cursor = self.textCursor()
        first, last = cursor.selectionStart(), cursor.selectionEnd()
        if cursor.hasSelection():
            pair = self._bracket_pairs.get(first)
            return pair if pair and (last == first + 1 or pair == (first, last - 1)) else None
        return self._bracket_pairs.get(first) or self._bracket_pairs.get(first - 1)

    def _update_bracket_match(self):
        pair = self._brackets_at_cursor()
        if pair != self._matched_brackets:
            self._matched_brackets = pair
            self.highlighter.update_bracket_match(pair)
            self._refresh_extra_selections()

    def _extra_selection(self, first, last):
        extra = QTextEdit.ExtraSelection()
        extra.cursor = QTextCursor(self.document())
        extra.cursor.setPosition(first)
        extra.cursor.setPosition(last, QTextCursor.MoveMode.KeepAnchor)
        return extra

    def _refresh_extra_selections(self):
        backgrounds = []
        for selection, depth, tint in self._branch_selections:
            color = QColor(tint)
            opacity = 43
            if self._show_branch_depth:
                opacity = min(107, opacity + 16 * (depth - 1))
            if tint == BRANCH_DELIMITER_TINT:
                opacity += 22
            color.setAlpha(opacity)
            selection.format.setBackground(color)
            backgrounds.append(selection)
        matches = []
        for position in self._matched_brackets or ():
            selection = self._extra_selection(position, position + 1)
            selection.format.setBackground(QColor("#426281"))
            selection.format.setForeground(QColor("#eff8ff"))
            matches.append(selection)
        self.setExtraSelections(backgrounds + self._bracket_selections + matches + self._diagnostic_selections)

    def _set_branch_depth_visible(self, visible):
        if visible != self._show_branch_depth:
            self._show_branch_depth = visible
            if self._branch_selections:
                self._refresh_extra_selections()

    def viewportEvent(self, event):
        if event.type() == QEvent.Type.ToolTip:
            offset = self._mapping.offset(self.cursorForPosition(event.pos()).position())
            messages = self.hover_at(offset)
            if messages:
                QToolTip.showText(event.globalPos(), "<qt>" + "<br>".join(map(escape, messages)) + "</qt>", self)
            else:
                QToolTip.hideText()
            return True
        return super().viewportEvent(event)

    def hover_at(self, offset):
        if self.document_ast is None or self.document_ast.raw_text != self.raw:
            return []
        messages = []
        for node in self.document_ast.walk():
            if not node.start_offset <= offset < node.end_offset:
                continue
            info = self.dictionary.get(tag_key(node.raw_text)) if node.kind == Kind.TAG else None
            if info:
                messages += [info.canonical_name or node.raw_text, tr(info.category_label), info.translation,
                             ", ".join(info.aliases), tr("Used {count} times", count=info.usage), info.source, info.notes]
            if node.kind in (Kind.LORA, Kind.EMBEDDING):
                asset = self.resources.get((node.kind, node.name))
                messages += [node.name]
                if asset:
                    messages += [asset["notes"], asset["source"]]
                    metadata = loads(asset["metadata"])
                    messages += [str(metadata[key]) for key in ("filename", "base_model", "triggers", "weight", "path")
                                 if metadata.get(key)]
        for finding in self.findings:
            if finding.start <= offset < finding.end:
                messages.append(f"{finding.rule_id}  {translated_diagnostic(finding)}")
                if finding.fix:
                    messages.append(tr("Quick fix → {replacement}", replacement=finding.fix.replacement or tr("remove")))
        edit = self._underscore_edit_at(offset)
        if edit is not None:
            messages.append(tr("Shift+click → {replacement}", replacement=edit.replacement))
        return [message for message in messages if message]

    def _underscore_edit_at(self, offset):
        if self.runtime is None or not self.options.shift_tag_underscores:
            return None
        document = self.document_ast
        if document is None or document.raw_text != self.raw:
            document = parse(self.raw, self.runtime)
        for tag in editable_tags(document):
            if tag.start_offset <= offset < tag.end_offset:
                key = tag_key(tag.raw_text)
                replacement = toggle_tag_underscores(
                    tag.raw_text, self.dictionary, self.underscore_allowlist,
                    add_underscores=(self.options.shift_add_underscores
                                     and (key in self.dictionary or key in self._expanded_underscore_tags)),
                )
                if replacement is not None:
                    return Edit(tag.start_offset, tag.end_offset, replacement, tag.raw_text)
                break
        return None

    def mousePressEvent(self, event):
        if (event.button() == Qt.MouseButton.LeftButton
                and event.modifiers() == Qt.KeyboardModifier.ShiftModifier):
            offset = self._mapping.offset(self.cursorForPosition(event.position().toPoint()).position())
            edit = self._underscore_edit_at(offset)
            if edit is not None:
                if "_" in edit.expected:
                    self._expanded_underscore_tags.add(tag_key(edit.replacement))
                self.replace_raw(edit.start, edit.end, edit.replacement)
                event.accept()
                return
        super().mousePressEvent(event)

    def wheelEvent(self, event):
        modifier = event.modifiers()
        zoom = modifier == Qt.KeyboardModifier.ControlModifier
        weight = modifier == Qt.KeyboardModifier.ShiftModifier and self.textCursor().hasSelection()
        if not (zoom or weight) or event.angleDelta().x():
            self._wheel_delta = 0
            super().wheelEvent(event)
            return
        if modifier != self._wheel_modifier:
            self._wheel_delta = 0
            self._wheel_modifier = modifier
        self._wheel_delta += event.angleDelta().y()
        steps = int(self._wheel_delta / 120)
        self._wheel_delta -= steps * 120
        if steps and weight and not self.change_weight(steps, selection_only=True):
            super().wheelEvent(event)
            return
        if steps and zoom:
            font = self.font()
            previous = font.pointSize()
            minimum, maximum = EDITOR_FONT_SIZE_RANGE
            size = max(minimum, min(maximum, previous + steps))
            if size != previous:
                font.setPointSize(size)
                self.setFont(font)
                self.fontSizeChanged.emit(size)
        event.accept()

    def show_completion(self, first, last, candidates):
        if not candidates or not self.hasFocus():
            self.completer.popup().hide()
            return
        labels = {}
        for row in candidates:
            details = " · ".join(part for part in (tr(row["category_label"] or row["type"]), row["translation"]) if part)
            label = f'{row["name"]}    {details}'
            labels.setdefault(label, row)
        self.candidates = labels
        self.completion_span = first, last
        self.completion_model.setStringList(list(labels))
        self.completer.setCompletionPrefix("")
        rect = self.cursorRect()
        # The caret is viewport-relative, while QCompleter anchors to the editor.
        rect.translate(self.viewport().mapTo(self, QPoint()))
        rect.adjust(0, -6, 0, 6)
        rect.setWidth(max(292, min(480, self.completer.popup().sizeHintForColumn(0) + 28)))
        self.completer.complete(rect)
        self.completer.popup().setCurrentIndex(self.completer.completionModel().index(0, 0))

    def _complete(self, label):
        row = self.candidates.get(label)
        if row is not None:
            self.completionAccepted.emit(row, *self.completion_span)

    def event(self, event):
        # QWidget normally gives Tab to focus navigation before keyPressEvent.
        if (event.type() == QEvent.Type.KeyPress and event.key() == Qt.Key.Key_Tab
                and event.modifiers() == Qt.KeyboardModifier.NoModifier
                and not self.completer.popup().isVisible() and self._finish_typed_tag()):
            event.accept()
            return True
        return super().event(event)

    def keyPressEvent(self, event):
        key = event.key()
        if key == Qt.Key.Key_Control:
            self._set_branch_depth_visible(True)
        popup = self.completer.popup()
        if popup.isVisible():
            if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Tab, Qt.Key.Key_Backtab):
                label = popup.currentIndex().data()
                popup.hide()
                if label:
                    self._complete(label)
                return
            if key == Qt.Key.Key_Escape:
                popup.hide()
                return
        if event.matches(QKeySequence.StandardKey.Undo):
            self.undo()
            return
        if event.matches(QKeySequence.StandardKey.Redo):
            self.redo()
            return
        if event.modifiers() == Qt.KeyboardModifier.ControlModifier:
            if key in (Qt.Key.Key_Up, Qt.Key.Key_Down):
                self.change_weight(1 if key == Qt.Key.Key_Up else -1)
                return
            if key == Qt.Key.Key_Space:
                self.completeRequested.emit(self)
                return
        if event.text() == "," and self._finish_typed_tag(typed_comma=True):
            return
        if (key in (Qt.Key.Key_Return, Qt.Key.Key_Enter)
                and event.modifiers() in (Qt.KeyboardModifier.NoModifier, Qt.KeyboardModifier.KeypadModifier)
                and self.runtime is not None and self.options.trim_trailing_spaces and self._insert_trimmed_newline()):
            return
        super().keyPressEvent(event)
        if event.text() or key in (Qt.Key.Key_Backspace, Qt.Key.Key_Delete):
            self.completer.popup().hide()
            if self.auto_completion:
                self.completion_timer.start()

    def keyReleaseEvent(self, event):
        if event.key() in (Qt.Key.Key_Control, Qt.Key.Key_Shift):
            self._wheel_delta = 0
        if event.key() == Qt.Key.Key_Control:
            self._set_branch_depth_visible(False)
        super().keyReleaseEvent(event)

    def focusInEvent(self, event):
        self._set_branch_depth_visible(bool(QGuiApplication.keyboardModifiers() & Qt.KeyboardModifier.ControlModifier))
        super().focusInEvent(event)

    def focusOutEvent(self, event):
        self._wheel_delta = 0
        self._set_branch_depth_visible(False)
        super().focusOutEvent(event)

    def weight_target(self, *, selection_only=False):
        if self.isReadOnly() or self.runtime is None or "attention" not in self.runtime.capabilities:
            return None
        first, last = self.selection_offsets()
        if selection_only and first == last:
            return None
        ast = parse(self.raw, self.runtime)
        if first != last:
            while first < last and self.raw[first] in " \t":
                first += 1
            while last > first and self.raw[last - 1] in " \t":
                last -= 1
            if first == last:
                return None
        for node in ast.walk():
            matches = (node.start_offset <= first <= node.end_offset if first == last
                       else (node.start_offset, node.end_offset) == (first, last))
            if (matches and node.kind in (Kind.TAG, Kind.ATTENTION, Kind.WEIGHTED)
                    and self.runtime.supports(node) and (selection_only or simple_tag((node,)) is not None)):
                return node.start_offset, node.end_offset, node
        if selection_only and self._can_wrap_weight(ast, first, last):
            return first, last, None
        return None

    @staticmethod
    def _can_wrap_weight(document, first, last):
        for node in document.walk():
            if (node.end_offset <= first or last <= node.start_offset
                    or first <= node.start_offset and node.end_offset <= last):
                continue
            # A range inside a group may cover its text, but cannot move its delimiters or weight.
            if any(child.kind in (Kind.SYNTAX, Kind.WEIGHT) and child.start_offset < last and first < child.end_offset
                   for child in node.children):
                return False
            if not node.children and node.kind not in (Kind.TAG, Kind.TEXT, Kind.SPACE):
                return False
        return True

    def change_weight(self, direction=0, *, explicit=False, remove=False, selection_only=False):
        target = self.weight_target(selection_only=selection_only)
        if target is None:
            return False
        first, last, node = target
        if node is None:
            content = self.raw[first:last]
        elif node.kind in (Kind.ATTENTION, Kind.WEIGHTED):
            children = node.children[1:-1]
            if node.kind == Kind.WEIGHTED:
                children = children[:-2]
            content = "".join(part.raw_text for part in children)
        else:
            content = node.raw_text
        if remove:
            replacement = content
        else:
            weight = Decimal(str(node.weight if node is not None and node.weight is not None else 1.0))
            if explicit:
                value, ok = QInputDialog.getText(self, tr("Set weight"), tr("Weight"), text=str(weight))
                if not ok:
                    return False
                try:
                    weight = Decimal(value)
                except InvalidOperation:
                    return False
                if not weight.is_finite() or abs(weight) > 1000 or abs(weight.as_tuple().exponent) > 12:
                    return False
            else:
                step = self.weight_step if self.weight_step is not None else self.model.weight_step
                increment = Decimal(str(step))
                if node is not None and node.feature == "bracket_attention":
                    weight = weight.quantize(increment)
                weight += increment * direction
            value = format(weight, "f")
            if "." in value:
                value = value.rstrip("0").rstrip(".")
            replacement = f"({content}:{value})"
        end = first + len(replacement)
        if node is None:
            candidate = self.raw[:first] + replacement + self.raw[last:]
            if not any(part.kind == Kind.WEIGHTED and (part.start_offset, part.end_offset) == (first, end)
                       for part in parse(candidate, self.runtime).walk()):
                return False
        self.replace_raw(first, last, replacement)
        self.select_offsets(first, end)
        return True

    def contextMenuEvent(self, event):
        menu = QMenu(self)
        menu.addAction(tr("Undo"), self.undo).setEnabled(self.document().isUndoAvailable())
        menu.addAction(tr("Redo"), self.redo).setEnabled(self.document().isRedoAvailable())
        menu.addSeparator()
        has_selection = self.textCursor().hasSelection()
        menu.addAction(tr("Cut"), self.cut).setEnabled(has_selection)
        menu.addAction(tr("Copy"), self.copy).setEnabled(has_selection)
        menu.addAction(tr("Paste"), self.paste).setEnabled(self.canPaste())
        menu.addAction(tr("Select All"), self.selectAll).setEnabled(bool(self.raw))
        target = self.weight_target()
        if target:
            menu.addSeparator()
            menu.addAction(tr("Increase Weight"), lambda: self.change_weight(1))
            menu.addAction(tr("Decrease Weight"), lambda: self.change_weight(-1))
            menu.addAction(tr("Set Weight…"), lambda: self.change_weight(explicit=True))
            if target[2].kind in (Kind.ATTENTION, Kind.WEIGHTED):
                menu.addAction(tr("Remove Weight"), lambda: self.change_weight(remove=True))
        first, last = self.selection_offsets()
        if first != last:
            if self.runtime is not None and not self.isReadOnly():
                menu.addSeparator()
                menu.addAction(tr("Fix Commas and Spaces in Selection…"),
                               lambda: self.selectionCommaFixRequested.emit(first, last))
            menu.addAction(tr("Register Selection…"), lambda: self.assetRequested.emit(self.raw[first:last]))
            if self.runtime and "choice" in self.runtime.capabilities:
                menu.addAction(tr("Convert to Dynamic Choice"), lambda: self.replace_raw(first, last, "{" + self.raw[first:last] + "|}"))
        offset = self._mapping.offset(self.cursorForPosition(event.pos()).position())
        for finding in self.findings:
            if self.document_ast.raw_text == self.raw and finding.start <= offset < finding.end:
                self.diagnosticMenuRequested.emit(menu, finding)
                break
        menu.exec(event.globalPos())
        menu.deleteLater()
