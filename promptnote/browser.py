import re
from dataclasses import dataclass, field

from PySide6.QtCore import QBuffer, QEvent, QIODevice, QMimeData, QRect, QRectF, QSignalBlocker, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QDrag, QIcon, QImage, QImageReader, QKeySequence, QPainter, QPixmap, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QCheckBox, QComboBox, QHBoxLayout, QLabel, QLineEdit, QListView, QListWidget,
    QListWidgetItem, QMenu, QPushButton, QSizePolicy, QSplitter, QStyle, QStyledItemDelegate, QStyleOptionViewItem,
    QTreeWidget, QTreeWidgetItem,
    QVBoxLayout, QWidget,
)

from .i18n import tr
from .file_drop import PROMPT_SUFFIXES, THUMBNAIL_SUFFIXES, accept_file_drop, dropped_local_file


ROLE = Qt.ItemDataRole.UserRole
THUMBNAIL_ROLE = ROLE + 1
NAME_ROLE = ROLE + 2
PAGE_SIZE = 60
TILE_IMAGE = QSize(84, 118)
TILE_GAP = 5
CAPTION_GAP = 2
FOLDER_ICON_PRESETS = {"small": 75, "medium": 100, "large": 150}
FOLDER_ICON_CUSTOM_RANGE = (25, 300)
FOLDER_ICON_MARGIN_RANGE = (-1, 128)


@dataclass(slots=True)
class FolderVisit:
    path: tuple[str, ...] | None
    page: int = field(default=0, compare=False)
    scroll: int = field(default=0, compare=False)
    selection: tuple | None = field(default=None, compare=False)


def folder_path_for(name):
    if not name:
        return ()
    return tuple(part for part in re.split(r"[/\\]+", name) if part) or (name,)


def folder_icon_scale(settings, position):
    preset = settings.get(f"folder_{position}_icon_size", "medium")
    if preset == "custom":
        low, high = FOLDER_ICON_CUSTOM_RANGE
        percent = max(low, min(high, settings.get(f"folder_{position}_icon_custom", 100)))
    else:
        percent = FOLDER_ICON_PRESETS.get(preset, 100)
    return percent / 100


def preview_pixmap(image):
    if image:
        pixmap = QPixmap()
        if pixmap.loadFromData(image, "PNG"):
            return pixmap
    return None


def read_thumbnail(filename):
    reader = QImageReader(filename)
    reader.setAutoTransform(True)
    size = reader.size()
    maximum = QSize(256, 256)
    if size.isValid() and (size.width() > maximum.width() or size.height() > maximum.height()):
        reader.setScaledSize(size.scaled(maximum, Qt.AspectRatioMode.KeepAspectRatio))
    image = reader.read()
    if image.isNull():
        raise ValueError(reader.errorString())
    if image.width() > maximum.width() or image.height() > maximum.height():
        image = image.scaled(maximum, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
    image = image.convertToFormat(QImage.Format.Format_ARGB32)
    buffer = QBuffer()
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    if not image.save(buffer, "PNG"):
        raise ValueError(tr("Could not encode the thumbnail."))
    return bytes(buffer.data())


def drag_name(view, name):
    if name:
        data = QMimeData()
        data.setText(name)
        drag = QDrag(view)
        drag.setMimeData(data)
        drag.exec(Qt.DropAction.CopyAction)


def copy_browser_text(text):
    QApplication.clipboard().setText(text)


class BrowserFolders(QTreeWidget):
    def startDrag(self, supported_actions):
        if item := self.currentItem():
            drag_name(self, item.data(0, NAME_ROLE))


class BrowserCards(QListWidget):
    def startDrag(self, supported_actions):
        if item := self.currentItem():
            drag_name(self, item.data(NAME_ROLE))


class PromptTileDelegate(QStyledItemDelegate):
    fill_frame = False
    type_icon = QIcon()
    folder_center_scale = 1.0
    folder_badge_scale = 1.0
    folder_badge_left = -1
    folder_badge_bottom = -1
    show_folder_badge = True

    def sizeHint(self, option, index):
        return QSize(TILE_IMAGE.width(), TILE_IMAGE.height() + CAPTION_GAP + option.fontMetrics.height() + 3)

    def _paint_thumbnail(self, painter, frame, pixmap):
        source = QRectF(pixmap.rect())
        target = QRectF(frame)
        ratios = (target.width() / source.width(), target.height() / source.height())
        if self.fill_frame:
            scale = max(ratios)
            crop = QRectF(0, 0, target.width() / scale, target.height() / scale)
            crop.moveCenter(source.center())
            source = crop
        else:
            scale = min(ratios)
            fitting = QRectF(0, 0, source.width() * scale, source.height() * scale)
            fitting.moveCenter(target.center())
            target = fitting
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        painter.drawPixmap(target, pixmap, source)

    def _paint_badge(self, painter, frame, icon, *, folder):
        if folder:
            size = max(8, min(round(16 * self.folder_badge_scale), min(frame.width(), frame.height()) - 4))
            left = 2 if self.folder_badge_left < 0 else min(self.folder_badge_left, frame.width() - size)
            bottom = 2 if self.folder_badge_bottom < 0 else min(self.folder_badge_bottom, frame.height() - size)
        else:
            size, left, bottom = 15, 2, 2
        badge = QRect(frame.left() + left, frame.bottom() - bottom - size + 1, size, size)
        painter.fillRect(badge, QColor(20, 30, 42, 220))
        inset = max(1, round(size / 8))
        icon.paint(painter, badge.adjusted(inset, inset, -inset, -inset))

    def paint(self, painter, option, index):
        tile = QStyleOptionViewItem(option)
        self.initStyleOption(tile, index)
        selected = bool(tile.state & QStyle.StateFlag.State_Selected)
        hovered = bool(tile.state & QStyle.StateFlag.State_MouseOver)
        frame = QRect(tile.rect.topLeft(), TILE_IMAGE)
        caption = QRect(frame.left(), frame.bottom() + 1 + CAPTION_GAP,
                        frame.width(), tile.fontMetrics.height() + 3)
        pixmap = index.data(THUMBNAIL_ROLE)
        entry = index.data(ROLE)
        folder = entry is not None and entry[0] == "folder"

        painter.save()
        painter.fillRect(frame, QColor("#111923" if pixmap else "#253343" if folder else "#202b38"))
        if pixmap:
            self._paint_thumbnail(painter, frame, pixmap)
        else:
            scale = self.folder_center_scale if folder else 1.0
            size = min(round(38 * scale), min(frame.width(), frame.height()) - 8)
            icon_frame = QRect(0, 0, size, size)
            icon_frame.moveCenter(frame.center())
            tile.icon.paint(painter, icon_frame)
        if folder and self.show_folder_badge:
            self._paint_badge(painter, frame, tile.icon, folder=True)
        elif not folder and pixmap:
            self._paint_badge(painter, frame, self.type_icon, folder=False)
        painter.setPen(QColor("#82cbbd" if selected else "#577185" if hovered else "#394b5e"))
        painter.drawRect(frame.adjusted(0, 0, -1, -1))
        if selected or hovered:
            painter.fillRect(caption, QColor("#294351" if selected else "#263440"))
        painter.setFont(tile.font)
        painter.setPen(QColor("#ecf7f7" if selected else "#dbe6f1"))
        caption.adjust(2, 0, -2, 0)
        title = tile.fontMetrics.elidedText(tile.text, Qt.TextElideMode.ElideMiddle, caption.width())
        flags = int(Qt.AlignmentFlag.AlignCenter) | int(Qt.TextFlag.TextSingleLine)
        painter.drawText(caption, flags, title)
        painter.restore()


class PromptBrowser(QWidget):
    promptActivated = Signal(int)
    promptMenuRequested = Signal(int, object)
    promptFileDropped = Signal(object)
    thumbnailFileDropped = Signal(object, object)
    folderThumbnailRequested = Signal(object, bool)
    historyViewRequested = Signal(bool)

    def __init__(self, library, thumbnail_mode="fit"):
        super().__init__()
        self.library = library
        self.active_prompt = None
        self.page = 0
        self._folder_names = None
        self._tag_rows = None
        self._folders = {}
        self._items = {}
        # None represents the live editor. FolderVisit(None) represents All Prompts.
        self._history: list[FolderVisit | None] = [None]
        self._history_index = 0
        self.folder_icon = self.style().standardIcon(QStyle.StandardPixmap.SP_DirIcon)
        self.prompt_icon = self.style().standardIcon(QStyle.StandardPixmap.SP_FileIcon)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(6, 5, 6, 5)
        layout.setSpacing(4)
        controls = QHBoxLayout()
        self.back = QPushButton(tr("Back"))
        self.back.clicked.connect(lambda: self.navigate_history(-1))
        self.forward = QPushButton(tr("Forward"))
        self.forward.clicked.connect(lambda: self.navigate_history(1))
        self.up = QPushButton(tr("Up a Folder"))
        self.up.clicked.connect(self._go_up)
        self.location = QLabel()
        self.location.setTextFormat(Qt.TextFormat.PlainText)
        self.location.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.search = QLineEdit()
        self.search.setPlaceholderText(tr("Search saved prompts"))
        self.search.setClearButtonEnabled(True)
        self.favorites = QCheckBox(tr("Favorites only"))
        self.thumbnail_mode = QComboBox()
        self.thumbnail_mode.setAccessibleName(tr("Thumbnail display"))
        self.thumbnail_mode.addItem(tr("Fit Image"), "fit")
        self.thumbnail_mode.addItem(tr("Fill Frame"), "fill")
        self.thumbnail_mode.setCurrentIndex(max(0, self.thumbnail_mode.findData(thumbnail_mode)))
        controls.addWidget(self.back)
        controls.addWidget(self.forward)
        controls.addWidget(self.up)
        controls.addWidget(self.location, 1)
        controls.addWidget(self.search, 1)
        controls.addWidget(self.favorites)
        controls.addWidget(self.thumbnail_mode)
        layout.addLayout(controls)

        split = QSplitter(Qt.Orientation.Horizontal)
        split.setChildrenCollapsible(False)
        split.setHandleWidth(4)
        self.tree = BrowserFolders()
        self.tree.setObjectName("PromptFolders")
        self.tree.setHeaderLabel(tr("Folders"))
        self.tree.setUniformRowHeights(True)
        self.tree.setIndentation(14)
        self.tree.setIconSize(QSize(16, 16))
        self.tree.setMinimumWidth(144)
        self.tree.setDragDropMode(QAbstractItemView.DragDropMode.DragOnly)
        self.tree.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.tree.customContextMenuRequested.connect(self._tree_menu)
        split.addWidget(self.tree)
        self.grid = BrowserCards()
        self.grid.setObjectName("PromptGrid")
        self.grid.setViewMode(QListView.ViewMode.IconMode)
        self.grid.setFlow(QListView.Flow.LeftToRight)
        self.grid.setWrapping(True)
        self.grid.setResizeMode(QListView.ResizeMode.Adjust)
        self.grid.setMovement(QListView.Movement.Static)
        self.grid.setDragDropMode(QAbstractItemView.DragDropMode.DragOnly)
        self.grid.setIconSize(TILE_IMAGE)
        self.grid.setGridSize(QSize(TILE_IMAGE.width() + TILE_GAP,
                                    TILE_IMAGE.height() + CAPTION_GAP + self.grid.fontMetrics().height() + 3 + TILE_GAP))
        self.grid.setUniformItemSizes(True)
        self.grid.setMouseTracking(True)
        self.tile_delegate = PromptTileDelegate(self.grid)
        self.tile_delegate.type_icon = self.prompt_icon
        self.grid.setItemDelegate(self.tile_delegate)
        self.thumbnail_mode.currentIndexChanged.connect(self._update_thumbnail_mode)
        self._update_thumbnail_mode()
        self.grid.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.grid.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        split.addWidget(self.grid)
        tag_panel = QWidget()
        tag_panel.setObjectName("Pane")
        tag_panel.setMinimumWidth(145)
        tag_layout = QVBoxLayout(tag_panel)
        tag_layout.setContentsMargins(8, 7, 8, 7)
        tag_layout.setSpacing(4)
        tag_heading = QLabel(tr("Library Tags"))
        tag_heading.setObjectName("Section")
        self.tag_list = QListWidget()
        self.tag_list.setObjectName("PromptTagList")
        self.tag_list.setAccessibleName(tag_heading.text())
        self.tag_list.setUniformItemSizes(True)
        self.tag_list.setAlternatingRowColors(True)
        tag_layout.addWidget(tag_heading)
        tag_layout.addWidget(self.tag_list, 1)
        split.addWidget(tag_panel)
        split.setStretchFactor(1, 1)
        split.setSizes([190, 900, 185])
        layout.addWidget(split, 1)

        footer = QHBoxLayout()
        self.empty = QLabel(tr("No prompts in this view."))
        self.empty.setObjectName("Muted")
        self.previous = QPushButton(tr("Previous Page"))
        self.next = QPushButton(tr("Next Page"))
        self.page_label = QLabel()
        self.previous.clicked.connect(lambda: self._change_page(-1))
        self.next.clicked.connect(lambda: self._change_page(1))
        footer.addWidget(self.empty)
        footer.addStretch(1)
        footer.addWidget(self.previous)
        footer.addWidget(self.page_label)
        footer.addWidget(self.next)
        layout.addLayout(footer)

        self.search_timer = QTimer(self, singleShot=True, interval=150)
        self.search_timer.timeout.connect(self._change_filter)
        self.search.textChanged.connect(lambda: self.search_timer.start())
        self.favorites.toggled.connect(self._change_filter)
        self.tag_list.currentItemChanged.connect(self._change_filter)
        self.tree.currentItemChanged.connect(self._folder_changed)
        self.grid.itemActivated.connect(self._activate)
        self.grid.customContextMenuRequested.connect(self._prompt_menu)
        self._update_history_buttons()
        shortcut = QShortcut(QKeySequence("Alt+Up"), self)
        shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        shortcut.activated.connect(self._go_up)
        for target in (self, self.tree.viewport(), self.grid.viewport()):
            target.setAcceptDrops(True)
        for widget in (self, *self.findChildren(QWidget)):
            widget.installEventFilter(self)

    def eventFilter(self, watched, event):
        if (event.type() in (QEvent.Type.DragEnter, QEvent.Type.DragMove, QEvent.Type.Drop)
                and event.mimeData().hasUrls()):
            self._handle_file_drop(watched, event)
            return True
        if watched in (self.tree, self.grid) and event.type() == QEvent.Type.KeyPress and event.matches(QKeySequence.StandardKey.Copy):
            item = watched.currentItem()
            name = (item.data(0, NAME_ROLE) if watched is self.tree else item.data(NAME_ROLE)) if item else None
            if name:
                copy_browser_text(name)
                return True
        return super().eventFilter(watched, event)

    def _handle_file_drop(self, watched, event):
        path = dropped_local_file(event)
        suffix = path.suffix.lower() if path is not None else ""
        if suffix in PROMPT_SUFFIXES:
            accept_file_drop(event)
            if event.type() == QEvent.Type.Drop:
                self.promptFileDropped.emit(path)
            return
        if suffix in THUMBNAIL_SUFFIXES:
            # Keep receiving drag moves when the image enters over an empty part of the browser.
            if event.type() == QEvent.Type.DragEnter:
                accept_file_drop(event)
                return
            position = watched.mapToGlobal(event.position().toPoint())
            target = self._thumbnail_target_at(position)
            if target is not None:
                accept_file_drop(event)
                if event.type() == QEvent.Type.Drop:
                    self.thumbnailFileDropped.emit(target, path)
                return
        event.ignore()

    def _thumbnail_target_at(self, position):
        for view in (self.grid, self.tree):
            viewport = view.viewport()
            point = viewport.mapFromGlobal(position)
            if viewport.rect().contains(point):
                item = view.itemAt(point)
                if item is not None:
                    return item.data(ROLE)[1] if view is self.grid else item.data(0, ROLE)
        return None

    def _update_thumbnail_mode(self, *_):
        self.tile_delegate.fill_frame = self.thumbnail_mode.currentData() == "fill"
        self.grid.viewport().update()

    def apply_folder_icon_settings(self, settings):
        delegate = self.tile_delegate
        delegate.folder_center_scale = folder_icon_scale(settings, "center")
        delegate.folder_badge_scale = folder_icon_scale(settings, "badge")
        delegate.folder_badge_left = settings.get("folder_badge_left", -1)
        delegate.folder_badge_bottom = settings.get("folder_badge_bottom", -1)
        delegate.show_folder_badge = settings.get("show_folder_badge", True)
        self.grid.viewport().update()

    def refresh(self, active_prompt):
        self.active_prompt = active_prompt
        names = self.library.folders()
        if names != self._folder_names:
            self._build_tree(names)
        self._refresh_tags()
        self._update_history_buttons()
        self._render_page(scroll_top=False)

    def _selected_tag(self):
        item = self.tag_list.currentItem()
        return item.data(ROLE) if item else None

    def _refresh_tags(self):
        rows = [tuple(row) for row in self.library.prompt_tag_counts()]
        if rows == self._tag_rows:
            return
        self._tag_rows = rows
        selected = self._selected_tag()
        with QSignalBlocker(self.tag_list):
            self.tag_list.clear()
            active = QListWidgetItem(tr("All Tags"), self.tag_list)
            for key, name, count in rows:
                item = QListWidgetItem(f"{name}  ·  {count}", self.tag_list)
                item.setData(ROLE, key)
                item.setToolTip(name)
                if key == selected:
                    active = item
            self.tag_list.setCurrentItem(active)
        if self._selected_tag() != selected:
            self.page = 0

    def _folder_path(self):
        item = self.tree.currentItem()
        return item.data(0, ROLE) if item else None

    def _build_tree(self, names):
        selected = self._folder_path()
        expanded = {path for path, item in self._items.items() if item.isExpanded()}
        self._folder_names = names
        self._folders = {(): [""]}
        with QSignalBlocker(self.tree):
            self.tree.clear()
            root = QTreeWidgetItem(self.tree, [tr("All Prompts")])
            root.setFlags(root.flags() & ~Qt.ItemFlag.ItemIsDragEnabled)
            self._items = {None: root}
            self._add_folder((), tr("Unfiled"), root)
            for name in names:
                path = folder_path_for(name)
                parent = root
                for depth, part in enumerate(path, 1):
                    section = path[:depth]
                    if section not in self._items:
                        self._add_folder(section, part, parent)
                    parent = self._items[section]
                self._folders.setdefault(path, []).append(name)
            for path in expanded & self._items.keys():
                self._items[path].setExpanded(True)
            root.setExpanded(True)
            if selected not in self._items:
                self.page = 0
                if self._history[self._history_index] is not None:
                    self._history[self._history_index] = FolderVisit(None)
            self.tree.setCurrentItem(self._items.get(selected, root))
        history = []
        current = 0
        for index, visit in enumerate(self._history):
            if visit is not None and visit.path not in self._items:
                continue
            if not history or history[-1] != visit:
                history.append(visit)
            elif index <= self._history_index:
                history[-1] = visit
            if index <= self._history_index:
                current = len(history) - 1
        self._history, self._history_index = history, current

    def _add_folder(self, path, label, parent):
        item = QTreeWidgetItem(parent, [label])
        item.setData(0, ROLE, path)
        item.setData(0, NAME_ROLE, label)
        item.setIcon(0, self.folder_icon)
        item.setToolTip(0, " / ".join(path) if path else label)
        self._items[path] = item

    def _go_up(self):
        path = self._folder_path()
        if path is not None:
            self.tree.setCurrentItem(self._items[path[:-1] if len(path) > 1 else None])

    def _remember_folder(self):
        visit = self._history[self._history_index]
        if visit is None:
            return
        visit.page = self.page
        visit.scroll = self.grid.verticalScrollBar().value()
        item = self.grid.currentItem()
        visit.selection = item.data(ROLE) if item else None

    def record_view(self, browser):
        if browser:
            self._record_visit(FolderVisit(self._folder_path()))
        else:
            self._record_visit(None)

    def _record_visit(self, visit):
        if visit != self._history[self._history_index]:
            self._remember_folder()
            self._history_index += 1
            self._history[self._history_index:] = [visit]
            self._update_history_buttons()

    def _folder_changed(self, *_):
        self.record_view(True)
        self._change_filter()

    def navigate_history(self, step):
        index = self._history_index + step
        if not 0 <= index < len(self._history):
            return
        self._remember_folder()
        self._history_index = index
        visit = self._history[index]
        self.historyViewRequested.emit(visit is not None)
        if visit is not None:
            self._restore_folder(visit)
        self._update_history_buttons()

    def _restore_folder(self, visit):
        self.search_timer.stop()
        with QSignalBlocker(self.tree):
            item = self._items[visit.path]
            self.tree.setCurrentItem(item)
            self.tree.scrollToItem(item)
        self.page = visit.page
        self._render_page()
        if visit.selection is not None:
            for row in range(self.grid.count()):
                item = self.grid.item(row)
                if item.data(ROLE) == visit.selection:
                    self.grid.setCurrentItem(item)
                    break
        self.grid.doItemsLayout()
        self.grid.verticalScrollBar().setValue(visit.scroll)

    def _update_history_buttons(self):
        self.back.setEnabled(self._history_index > 0)
        self.forward.setEnabled(self._history_index + 1 < len(self._history))

    def _change_filter(self, *_):
        self.search_timer.stop()
        self.page = 0
        self._render_page()

    def _change_page(self, step):
        self.page += step
        self._render_page()

    def _render_page(self, *, scroll_top=True):
        path = self._folder_path()
        folders = None if path is None else self._folders.get(path, ())
        query = self.search.text()
        tag = self._selected_tag()
        while True:
            rows = self.library.search_prompts(query, folders=folders, tag=tag, favorite=self.favorites.isChecked(),
                                               limit=PAGE_SIZE + 1, offset=self.page * PAGE_SIZE)
            if rows or self.page == 0:
                break
            self.page -= 1
        previews = self.library.prompt_thumbnails([row["id"] for row in rows[:PAGE_SIZE]])
        scroll = 0 if scroll_top else self.grid.verticalScrollBar().value()
        self.grid.clear()
        if self.page == 0 and tag is None and not query.strip() and not self.favorites.isChecked():
            parent = self.tree.currentItem()
            children = [parent.child(index) for index in range(parent.childCount())]
            covers = self.library.folder_thumbnails([child.data(0, ROLE) for child in children])
            for child in children:
                child_path = child.data(0, ROLE)
                item = QListWidgetItem(child.icon(0), child.text(0), self.grid)
                item.setData(ROLE, ("folder", child_path))
                item.setData(NAME_ROLE, child.text(0))
                item.setToolTip(child.toolTip(0))
                if pixmap := preview_pixmap(covers.get(child_path)):
                    item.setData(THUMBNAIL_ROLE, pixmap)
        for row in rows[:PAGE_SIZE]:
            pixmap = preview_pixmap(previews.get(row["id"]))
            icon = QIcon(pixmap) if pixmap else self.prompt_icon
            title = ("★ " if row["favorite"] else "") + row["title"]
            item = QListWidgetItem(icon, title, self.grid)
            item.setData(ROLE, ("prompt", row["id"]))
            item.setData(NAME_ROLE, row["title"])
            if pixmap:
                item.setData(THUMBNAIL_ROLE, pixmap)
            item.setToolTip("\n".join(value for value in (row["title"], row["folder"], row["tags"]) if value))
            if row["id"] == self.active_prompt:
                self.grid.setCurrentItem(item)
        self.grid.verticalScrollBar().setValue(scroll)
        self.empty.setVisible(self.grid.count() == 0)
        self.up.setEnabled(path is not None)
        location = " / ".join(path) if path else tr("All Prompts" if path is None else "Unfiled")
        self.location.setText(location)
        self.location.setToolTip(location)
        self.previous.setEnabled(self.page > 0)
        self.next.setEnabled(len(rows) > PAGE_SIZE)
        self.page_label.setText(tr("Page {page}", page=self.page + 1))

    def _activate(self, item):
        kind, value = item.data(ROLE)
        if kind == "folder":
            folder = self._items[value]
            self.tree.setCurrentItem(folder)
            self.tree.scrollToItem(folder)
        else:
            self.promptActivated.emit(value)

    def _prompt_menu(self, point):
        item = self.grid.itemAt(point)
        if item is not None:
            kind, value = item.data(ROLE)
            position = self.grid.viewport().mapToGlobal(point)
            if kind == "prompt":
                self.promptMenuRequested.emit(value, position)
            else:
                self._folder_menu(item.data(NAME_ROLE), value, position)

    def _tree_menu(self, point):
        item = self.tree.itemAt(point)
        if item is not None and item.data(0, NAME_ROLE):
            self._folder_menu(item.data(0, NAME_ROLE), item.data(0, ROLE), self.tree.viewport().mapToGlobal(point))

    def _folder_menu(self, name, path, position):
        menu = QMenu(self)
        menu.addAction(tr("Copy Folder Name"), lambda: copy_browser_text(name))
        if path:
            menu.addAction(tr("Copy Folder Path"), lambda: copy_browser_text("/".join(path)))
        menu.addSeparator()
        menu.addAction(tr("Set Thumbnail…"), lambda: self.folderThumbnailRequested.emit(path, False))
        if self.library.folder_thumbnails([path]):
            menu.addAction(tr("Remove Thumbnail"), lambda: self.folderThumbnailRequested.emit(path, True))
        menu.exec(position)
        menu.deleteLater()
