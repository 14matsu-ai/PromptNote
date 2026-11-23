DARK = """
QWidget { background: #171d25; color: #e2e9f2; }
QMainWindow, QWidget#Workspace { background: #131921; }
QWidget#Toolbar { background: #202a36; border-bottom: 1px solid #354353; }
QWidget#Pane { background: #19212b; }
QWidget#Metadata { background: #202a36; border: 1px solid #344352; border-radius: 6px; }
QLabel#Brand { font-size: 19pt; font-weight: 650; color: #edf4fb; background: transparent; }
QLabel#Section { font-weight: 650; font-size: 11pt; color: #cbd8e6; background: transparent; }
QLabel#Muted { color: #a1b3c7; background: transparent; }
QLabel#ThumbnailDropTarget { background: #14212a; color: #c9e3e5; border: 1px dashed #73969e; border-radius: 6px; padding: 10px; }
QLabel { background: transparent; }
QPushButton { background: #293646; border: 1px solid #405268; border-radius: 5px; padding: 5px 10px; min-height: 20px; }
QPushButton:hover { background: #34465a; border-color: #6e8aa5; }
QPushButton:disabled { color: #748397; background: #212b37; border-color: #344351; }
QToolButton#InputAidHelp { background: transparent; color: #a1b3c7; border: 1px solid transparent; padding: 0; }
QToolButton#InputAidHelp:hover, QToolButton#InputAidHelp:focus { color: #eff6fc; }
QToolButton#InputAidHelp:focus { border-color: #80b8bd; border-radius: 3px; }
QPushButton#Primary { background: #91d7bd; color: #102e28; font-weight: 650; border-color: #91d7bd; }
QPushButton#Primary:hover { background: #b0ead6; }
QWidget#PromptTabActions { background: transparent; }
QWidget#PromptTabActions QPushButton { padding: 3px 7px; min-height: 19px; }
QPushButton#CopyPrompt { background: #7dbaff; color: #10243a; font-weight: 650; border-color: #7dbaff; }
QPushButton#CopyPrompt:hover { background: #acd4ff; border-color: #acd4ff; }
QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox { background: #121923; border: 1px solid #394859; border-radius: 4px; padding: 5px 7px; min-height: 19px; }
QLineEdit:focus, QPlainTextEdit:focus, QComboBox:focus { border-color: #80b8bd; }
QPlainTextEdit { background: #111922; border: 1px solid #3b4c5f; border-radius: 5px; padding: 7px; selection-background-color: #395777; }
QListWidget, QTreeWidget, QAbstractItemView { background: #131b25; border: 1px solid #364659; border-radius: 4px; alternate-background-color: #1b2632; outline: 0; }
QListWidget::item, QTreeWidget::item { min-height: 26px; padding: 2px 5px; }
QListWidget#PromptList::item, QListWidget#PromptTagList::item { min-height: 0; padding: 1px 6px; }
QTreeWidget#PromptFolders::item { min-height: 0; padding: 1px 3px; }
QTreeWidget#PromptFolders QHeaderView::section { padding: 2px 5px; }
QAbstractItemView::item:selected { background: #30485b; color: #f1f9ff; }
QHeaderView::section { background: #253140; padding: 5px; color: #bdccdb; border: none; border-right: 1px solid #3c4d60; }
QTabWidget::pane { border: 1px solid #37485a; top: -1px; border-radius: 4px; }
QTabBar::tab { background: #202b38; color: #a9bbcf; padding: 6px 15px; min-height: 19px; border: 1px solid #37485a; border-bottom: none; margin-right: 3px; border-top-left-radius: 5px; border-top-right-radius: 5px; }
QTabBar::tab:selected { background: #2c4050; color: #d7f0ec; border-top: 2px solid #8ed0bb; }
QTabWidget#PromptTabs QTabBar::tab { padding: 5px 9px; }
QMenuBar { background: #202a36; padding-left: 5px; }
QMenuBar::item { padding: 5px 9px; }
QMenuBar::item:selected, QMenu::item:selected { background: #344c62; }
QMenu { background: #242f3c; border: 1px solid #405269; }
QMenu::item { padding: 5px 24px; }
QMenu::separator { height: 1px; background: #455469; margin: 4px; }
QSplitter::handle { background: #303f50; }
QSplitter::handle:hover { background: #719aab; }
QStatusBar { background: #202a36; color: #b7c8d9; }
QScrollBar:vertical { width: 10px; background: #17202b; }
QScrollBar:horizontal { height: 10px; background: #17202b; }
QScrollBar::handle { background: #475b70; border-radius: 4px; min-width: 22px; min-height: 22px; }
QToolTip { color: #eff6fc; background: #27384a; border: 1px solid #546e88; padding: 4px; }
"""
