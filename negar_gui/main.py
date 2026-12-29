#!/usr/bin/env python3

"""negar-gui.

Usage:
    negar-gui -h
    negar-gui -v
    negar-gui

Options:
    -h, --help          Show this screen.
    -v, --version       Show the version of Negar-GUI and of every package it needs, then exit
"""

# Standard library imports
import json
import logging
import os
import platform
import re
import shutil
import struct
import sys
import tempfile
from pathlib import Path
from threading import Event, Thread

# Third-party library import
import PyQt6.QtCore  # noqa: F401  # first, so qdarktheme binds to PyQt6 and not to an installed PySide6
import qdarktheme
import requests
import toml
from docopt import docopt
from negar.constants import INFO
from negar.constants import __version__ as negar__version
from negar.virastar import ImmutableWords, PersianEditor
from pyperclip import copy as pyclipcopy
from PyQt6 import QtGui
from PyQt6.QtCore import (
    QAbstractTableModel,
    QByteArray,
    QCoreApplication,
    QEvent,
    QPoint,
    QSize,
    Qt,
    QTimer,
    QTranslator,
    QUrl,
    pyqtSignal,
)
from PyQt6.QtGui import QColor, QDesktopServices, QGuiApplication, QIcon, QPalette, QPixmap, QTextCursor
from PyQt6.QtNetwork import QNetworkAccessManager, QNetworkRequest
from PyQt6.QtWidgets import (
    QApplication,
    QDialog,
    QFileDialog,
    QHeaderView,
    QLabel,
    QMainWindow,
    QMenu,
    QMessageBox,
    QProgressDialog,
    QPushButton,
    QTextEdit,
)
from pyuca import Collator
from qrcode import ERROR_CORRECT_L, QRCode
from redlines import Redlines

# Local application imports
sys.path.append(
    Path(__file__).parent.parent.as_posix()
)  # lets `python negar_gui/main.py` find the package, as gui.py does
# The following is neccessary for ICONs
import negar_gui.resources.resource_rc  # noqa: F401
from negar_gui.services import keyboard_layout, llm_providers, ocr, tts, usage_log, zir_o_zebar
from negar_gui.constants import LOGO, SETTING_FILE, __version__
from negar_gui.dialogs import (
    LLMProviderDialog,
    NewPromptsDialog,
    PromptsDialog,
    UsageReportDialog,
    bidi_text,
    localize_digits,
)
from negar_gui.ui.Ui_about import Ui_AboutDialog
from negar_gui.ui.Ui_help import Ui_HelpDialog
from negar_gui.ui.Ui_hwin import Ui_Dialog
from negar_gui.ui.Ui_mwin import Ui_MainWindow
from negar_gui.ui.Ui_uwin import Ui_uwWindow

_translate = QCoreApplication.translate
if getattr(sys, "frozen", False):
    NEGARGUIPATH = Path(sys._MEIPASS).as_posix()
else:
    NEGARGUIPATH = (Path(__file__).parent / "resources").as_posix()

if sys.argv[1:2] == ["--tts-worker"]:  # the standalone exe runs Read Aloud's engine as a copy of itself
    tts.worker(sys.argv[2])
    sys.exit()

collator = Collator()

# Configure the logging module
logging.basicConfig(
    level=logging.INFO,
    format=r"[%(asctime)s-%(levelname)s] %(message)s",
    datefmt="%H:%M:%S",
)


def init_decorator(func):
    def wrapper(*args, **kwargs):
        func(*args, **kwargs)
        self, parent = args[0], kwargs.pop("parent", None)
        # before any showMaximized(): its showEvent already needs the widgets connectSlots() creates
        self.connectSlots()
        # Maximize Frame Size if either height or width exceeds real screen dimensions
        # screen = QApplication.desktop().screenGeometry()
        screen = QApplication.primaryScreen().geometry()
        h, w = screen.height(), screen.width()
        if self.width() > w or self.height() > h:
            self.showMaximized()
        # set layout direction automatically
        if parent:
            try:
                self.centralwidget.setLayoutDirection(parent.layoutDirection())
            except:  # QDialog  has no centralwidget
                pass

    return wrapper


LINE_HEIGHT = 120  # percent, in the editors
LATIN_LINE_HEIGHT = 150  # the Latin letters need a row of their own under each line

# The logo's copper; darker on light so text and buttons keep a 4.5:1 contrast.
ACCENT = {"[dark]": {"primary": "#d89e76"}, "[light]": {"primary": "#8f5226"}}


# In a container "auto" can't see the host theme; `make docker-run` passes it as NEGAR_HOST_THEME.
def _host_aware(setup_theme):
    def wrapper(theme="dark", **kwargs):
        host = os.environ.get("NEGAR_HOST_THEME")
        theme = host if theme == "auto" and host in ("dark", "light") else theme
        return setup_theme(theme, custom_colors=ACCENT, **kwargs)

    return wrapper


if hasattr(qdarktheme, "setup_theme"):  # absent in some qdarktheme builds (main() stubs it)
    qdarktheme.setup_theme = _host_aware(qdarktheme.setup_theme)


OCR_CHOICES = (("Persian", "fas"), ("English", "eng"), ("Deutsch", "deu"))  # any combination; fewer is more accurate


def _u16(text, i):
    """Qt text positions count UTF-16 units: an emoji is 2 there but 1 in Python."""
    return len(text[:i].encode("utf-16-le")) // 2


class TableModel(QAbstractTableModel):
    def __init__(self, data):
        super().__init__()
        self._data = data

    def data(self, index, role):
        if role == Qt.ItemDataRole.TextAlignmentRole:
            return Qt.AlignmentFlag.AlignVCenter
        elif role == Qt.ItemDataRole.DisplayRole:
            try:
                return self._data[index.row()][index.column()]
            except:
                return ""
        return None

    def rowCount(self, index):
        del index
        return len(self._data)

    def columnCount(self, index):
        """Take the first sub-list, and returns the length.

        (only works if all rows are an equal length).
        """
        del index
        return len(self._data[0])

    def headerData(self, section, orientation, role):
        """Section is the index of the column/row."""
        if role == Qt.ItemDataRole.DisplayRole:
            if orientation == Qt.Orientation.Horizontal:
                return ""
            if orientation == Qt.Orientation.Vertical:
                return str(section + 1)
        return None


class WindowSettings(QMainWindow):
    _settings = {}

    @property
    def settings(self):
        return self._settings

    @settings.setter
    def settings(self, value):
        self._settings = value

    def __save_settings(self):
        self.settings.update(
            {
                "window_size": {"width": self.width(), "height": self.height()},
                "window_position": {"x": self.x(), "y": self.y()},
            }
        )

        with SETTING_FILE.open("w") as toml_file:
            toml.dump(self.settings, toml_file)
        SETTING_FILE.chmod(0o600)  # it stores LLM API keys

        logging.info("Settings Saved on Close!")

    def __load_settings(self):
        try:
            with SETTING_FILE.open() as toml_file:
                self.settings.update(toml.load(toml_file))
            window_size = QSize(
                self.settings["window_size"]["width"],
                self.settings["window_size"]["height"],
            )
            window_position = QPoint(
                self.settings["window_position"]["x"],
                self.settings["window_position"]["y"],
            )
            self.resize(window_size)
            self.move(window_position)
        except FileNotFoundError:
            logging.error("Settings File Not Found!")
        except KeyError as err:
            logging.error("KeyError[%s]: Settings File Broken!" % err)

    def closeEvent(self, event):
        del event
        self.__save_settings()

    def showEvent(self, event):
        # This method is called when the window is being shown
        # You can perform initialization tasks here
        del event
        self.__load_settings()


class ImmutableWordsWindow(QMainWindow, Ui_uwWindow):
    @init_decorator
    def __init__(self, parent=None):
        self.parent = parent
        super().__init__(parent)
        self.setupUi(self)
        self.setup_table()
        # if parent: self.centralwidget.setLayoutDirection(parent.layoutDirection())

    def setup_table(self, col=8):
        self.untouch_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        data = sorted(list(ImmutableWords().get()), key=collator.sort_key)
        data = [data[i * col : (i + 1) * col] for i in range(int(len(data) // col) + 1)]
        model = TableModel(data)
        self.untouch_table.setModel(model)

    def connectSlots(self):
        self.untouch_word.textChanged.connect(self.untouch_add_enabler)
        self.untouch_button.clicked.connect(self.untouch_add)

    def untouch_add_enabler(self):
        """Enable `Add` button when a single word is entered in the immutable text input."""
        word_list = self.untouch_word.text().split()
        self.untouch_button.setEnabled(len(word_list) == 1)

    def untouch_add(self):
        """Add a new word into immutable words."""
        word = [self.untouch_word.text().strip()]
        ImmutableWords.add(word)
        self.untouch_word.clear()
        self.setup_table()  # updates immutable words list

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Escape:
            self.close()
        elif event.key() == Qt.Key.Key_F11:
            if self.isMaximized():
                self.showNormal()
            else:
                self.showMaximized()
        else:
            super().keyPressEvent(event)

    def closeEvent(self, event):
        del event
        if self.parent:
            self.parent.show()
            self.parent.edit_text()


class HelpDialog(QDialog, Ui_HelpDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setupUi(self)
        self.buttonBox.buttons()[0].setText(_translate("Dialog", "Close"))
        self.reload()

    def reload(self):
        """(Re)load the help page in the current UI language."""
        self.setLayoutDirection(QApplication.layoutDirection())
        lang = "fa" if QApplication.layoutDirection() == Qt.LayoutDirection.RightToLeft else "en"
        self.browser.setHtml((Path(NEGARGUIPATH) / "help" / f"{lang}.html").read_text(encoding="utf-8"))


class AboutDialog(QDialog, Ui_AboutDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setupUi(self)
        self.setLayoutDirection(QApplication.layoutDirection())
        self.logo_label.setPixmap(QPixmap(LOGO).scaledToWidth(96, Qt.TransformationMode.SmoothTransformation))
        self.title_label.setStyleSheet("font-size: 18pt; font-weight: bold;")
        self.buttonBox.buttons()[0].setText(_translate("Dialog", "Close"))
        self.info_label.setText(
            self.info_label.text().format(
                version=__version__,
                core=negar__version,
                python=platform.python_version(),
                qt=PyQt6.QtCore.QT_VERSION_STR,
                system=platform.system(),
            )
        )
        self.links_label.setText(self.links_label.text().format(repo="https://github.com/javadr/negar-gui"))


class HelpWindow(QDialog, Ui_Dialog):
    @init_decorator
    def __init__(self, parent=None, title=None, label=None):
        self.parent = parent
        super().__init__(parent)
        self.setupUi(self)
        self.buttonBox.buttons()[0].setText(_translate("Dialog", "Close"))
        self.setWindowTitle(title)

        if isinstance(label, str):
            self.label.setText(label)
        if isinstance(label, QPixmap):
            self.label.setPixmap(label)
            # self.setFixedSize(QSize(600,600))

    def connectSlots(self):
        pass

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Escape:
            self.close()
        else:
            super().keyPressEvent(event)


class MyWindow(WindowSettings, QMainWindow, Ui_MainWindow):
    tts_chunk = pyqtSignal(int, str, int)  # (generation, wav path, sentence number), from the synthesis thread
    tts_progress = pyqtSignal(int, int)  # (generation, percent downloaded; -1 while loading the models)
    tts_done = pyqtSignal(int, str)  # (generation, error text or "")
    update_found = pyqtSignal(str, str)  # (name, pip package), from the update check thread

    @init_decorator
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setupUi(self)
        self.markdown_chkbox.stateChanged.connect(self._rerender_output)
        # editor -> the Read Aloud button above it
        self._box_speak_btns = {
            self.input_editor: self.input_speak_btn,
            self.output_editor: self.output_speak_btn,
        }
        for menu in self.menubar.findChildren(QMenu):
            menu.installEventFilter(self)
        self.input_editor.viewport().installEventFilter(self)
        self.output_editor.viewport().installEventFilter(self)
        self._restore_keyboard = None
        self.actionPersian_Keyboard = QtGui.QAction(self, checkable=True, checked=True)
        self.menuSetting.insertAction(self.menuLanguage.menuAction(), self.actionPersian_Keyboard)
        self.actionMark_Misspellings = QtGui.QAction(self, checkable=True, checked=True)
        self.actionShow_Vowels = QtGui.QAction(self, checkable=True)
        self.actionShow_Latin = QtGui.QAction(self, checkable=True)
        for action in (self.actionMark_Misspellings, self.actionShow_Vowels, self.actionShow_Latin):
            self.menuSetting.insertAction(self.menuLanguage.menuAction(), action)
        self.actionManage_Prompts.triggered.connect(self._manage_prompts)
        self.actionAI_Provider.triggered.connect(self._llm_provider_dialog)
        self.actionUsage_Report.triggered.connect(lambda: UsageReportDialog(self).exec())
        self.actionScreen_Reader.setIcon(QIcon(":/images/icons/ocr_screen.svg"))
        self.actionScreen_Reader.triggered.connect(self.read_screen)
        self.actionClipboard_Reader.setIcon(QIcon(":/images/icons/ocr_clipboard.svg"))
        self.actionClipboard_Reader.triggered.connect(self.read_clipboard_image)
        self.menuOCRPrompt.menuAction().setIcon(QIcon(":/images/icons/ocr_prompt.svg"))
        self.actionRead_Aloud.triggered.connect(lambda: self.read_aloud())
        for ed, b in self._box_speak_btns.items():
            b.clicked.connect(lambda _, ed=ed: self.read_aloud(ed))
        self._last_box = self.output_editor  # the box Read Aloud reads: clicking a toolbar button moves focus off it
        self._tts_ed = None
        self._tts_set_text(False)
        QApplication.instance().focusChanged.connect(
            lambda _, new: new in self._box_speak_btns and setattr(self, "_last_box", new)
        )
        self.tts_chunk.connect(self._tts_on_chunk)
        self.tts_progress.connect(self._tts_on_progress)
        self.tts_done.connect(self._tts_on_done)
        self._tts_gen, self._tts_stop, self._tts_queue, self._tts_dir, self._tts_player = 0, None, [], None, None
        self._tts_dlg, self._tts_busy, self._tts_ed, self._tts_spans = None, False, None, []
        self._tts_actions = QtGui.QActionGroup(self)  # which engine reads aloud; exclusive, saved in the settings
        self.menuVoice = self.menuSpeech.addMenu("")
        for name in tts.ENGINES:
            a = self.menuVoice.addAction("")
            a.setCheckable(True)
            a.setData(name)
            self._tts_actions.addAction(a)
        self._tts_actions.triggered.connect(lambda a: self._set_tts_engine(a.data()))
        self._set_tts_engine(tts.DEFAULT_ENGINE, preload=False)
        self._ocr_actions = []
        for _, code in OCR_CHOICES:
            a = self.menuOCR.addAction("")
            a.setCheckable(True)
            a.setData(code)
            a.triggered.connect(self._ocr_toggled)
            self._ocr_actions.append(a)
        self._set_ocr_langs(["fas", "eng"])
        self.setWindowIcon(QIcon(LOGO))
        _ai_icon = QIcon(":/images/icons/ai.svg")
        self.llm_btn.setIcon(_ai_icon)
        # self.input_editor.setFocus(True)
        self.input_editor.setFocus(Qt.FocusReason.OtherFocusReason)
        # Translator
        # main language is defined via self.settings["settings"]["language"] by WindowsSettings
        self.trans = QTranslator()
        self.editing_options = []
        self.clipboard = QApplication.clipboard()
        self.fileDialog = QFileDialog()
        self.filename = None  # will be defined later
        self.cleaned_text = ""  # Stores the cleaned text, as output_editor may also contain comparative text
        self._llm_nam = QNetworkAccessManager()
        self._llm_icon_base = self.llm_btn.icon().pixmap(32, 32)
        self._llm_spin_angle = 0
        self._llm_spin_timer = QTimer()
        self._llm_spin_timer.setInterval(100)
        self._llm_spin_timer.timeout.connect(self._llm_spin_tick)
        self._status_label = QLabel()
        self._status_timer = QTimer(self, singleShot=True)
        self._status_timer.timeout.connect(self._status_label.clear)
        self.statusBar.addWidget(self._status_label, 1)
        self._statusBar()
        # Checks for new release
        self.update_found.connect(self._announce_update)
        Thread(target=self.updateCheck, daemon=True).start()

        self.options_action_menu = (
            self.actionFix_Dashes,
            self.actionFix_three_dots,
            self.actionFix_English_quotes,
            self.actionFix_hamzeh,
            self.actionUse_Persian_yeh_to_show_hamzeh,
            self.actionFix_spacing_braces_and_quotes,
            self.actionFix_Arabic_numbers,
            self.actionFix_English_numbers,
            self.actionFix_non_Persian_chars,
            self.actionFix_prefix_spacing,
            self.actionFix_prefix_separating,
            self.actionFix_suffix_spacing,
            self.actionFix_suffix_separating,
            self.actionFix_aggressive_punctuation,
            self.actionCleanup_kashidas,
            self.actionCleanup_extra_marks,
            self.actionCleanup_spacing,
            self.actionTrim_Leading_Trailing_Whitespaces,
            self.actionExaggerating_ZWNJ,
        )

    def updateCheck(self):
        """Look for newer releases; runs in a thread, so it reports through a signal and never touches the window."""

        def version(v):
            return [int(n) for n in v.split(".")]

        for name, package, current, repo_file in (
            ("negar", "python-negar", negar__version, "shahinism/python-negar/master/negar/constants.py"),
            ("negar-gui", "negar-gui", __version__, "javadr/negar-gui/master/negar_gui/constants.py"),
        ):
            try:
                text = requests.get(f"https://raw.githubusercontent.com/{repo_file}", timeout=10).text
            except requests.RequestException:  # offline
                continue
            latest = re.search(r'__version__ = "(\d+(?:\.\d+)+)"', text)
            if latest and version(latest[1]) > version(current):
                self.update_found.emit(name, package)

    def _announce_update(self, name, package):
        self._statusBar_tr(
            "MainWindow", "New version is available for {}. Use `pip install --upgrade {}` to update", 0, name, package
        )

    def eventFilter(self, obj, event):
        if (
            event.type() == QEvent.Type.Wheel
            and event.modifiers() == Qt.KeyboardModifier.ControlModifier
            and obj in (self.input_editor.viewport(), self.output_editor.viewport())
        ):
            self.wheelEvent(event)
            return True
        # keep menus open when toggling checkable items; close via ESC/outside click
        if isinstance(obj, QMenu) and event.type() == QEvent.Type.MouseButtonRelease:
            action = obj.actionAt(event.position().toPoint())
            if action and action.isCheckable() and action.isEnabled():
                action.trigger()
                return True
        return super().eventFilter(obj, event)

    def connectSlots(self):
        for editor in (self.input_editor, self.output_editor):
            editor.textChanged.connect(lambda ed=editor: self._space_lines(ed))
            self._space_lines(editor)
        self.autoedit_handler()
        # connect to slots
        self.input_editor.textChanged.connect(lambda: self.autoedit_chkbox.isChecked() and self._real_time_edit())
        self.autoedit_chkbox.stateChanged.connect(self.autoedit_handler)
        self.comparative_output_chkbox.stateChanged.connect(self.autoedit_handler)
        self.edit_btn.clicked.connect(self.edit_text)
        self.actionOpen.triggered.connect(self.open_file_slot)
        self.actionSave.triggered.connect(self.save_file_slot)
        self.actionExport.triggered.connect(self.export_file_slot)
        self.actionExit.triggered.connect(self.close)
        self.font_slider.valueChanged.connect(self._set_font_size)
        self.actionIncrease_Font_Size.triggered.connect(
            lambda: self.font_slider.setValue(self.font_slider.value() + 1),
        )
        self.actionDecrease_Font_Size.triggered.connect(
            lambda: self.font_slider.setValue(self.font_slider.value() - 1),
        )
        # keypad "+" sends Key_Plus, not Key_Equal; Qt falls back to non-keypad matches
        self.actionIncrease_Font_Size.setShortcuts(["Ctrl+=", "Ctrl++"])
        # stylesheet-styled QSlider draws only the handle in RTL; keep it LTR (small→big = left→right)
        self.font_slider.setLayoutDirection(Qt.LayoutDirection.LeftToRight)
        self.actionPersian.triggered.connect(
            lambda: (
                self.settings.update({"settings": {"language": "Persian"}}),
                self.set_ui_language(),
            )
        )
        self.actionEnglish.triggered.connect(
            lambda: (
                self.settings.update({"settings": {"language": "English"}}),
                self.set_ui_language(),
            )
        )

        self.actionNegar_Help.triggered.connect(self.show_help)
        self.actionAbout_Negar.setShortcut("CTRL+H")
        self.actionAbout_Negar.triggered.connect(
            lambda: HelpWindow(
                parent=self,
                title=_translate("Dialog", "About Negar"),
                label=self.edit_text(INFO),
            ).show()
        )
        self.actionAbout_Negar_GUI.triggered.connect(self.about_negar_gui)
        self.actionDonate.triggered.connect(
            lambda: QDesktopServices.openUrl(QUrl("https://github.com/javadr/negar-gui#donation")),
        )
        self.actionReport_Bugs.triggered.connect(
            lambda: QDesktopServices.openUrl(QUrl("https://github.com/javadr/negar-gui/issues")),
        )
        # connecting the option menu items to their handlers
        for menu_item in self.options_action_menu:
            menu_item.triggered.connect(lambda: (self.option_control(), self.autoedit_handler()))

        self.actionUntouchable_Words.triggered.connect(
            lambda: (ImmutableWordsWindow(parent=self).show(), MAIN_WINDOW.hide())
        )
        self.screen_btn.clicked.connect(self.actionScreen_Reader.trigger)
        self.clipboard_btn.clicked.connect(self.actionClipboard_Reader.trigger)
        self._retranslate_ocr()
        self.prompt_combo.activated.connect(lambda i: self._set_llm_prompt(self.prompt_combo.itemData(i)))
        self._build_llm_menu()
        self.llm_btn.clicked.connect(self.llm_fix_text_slot)
        self.llm_btn.setShortcut("Ctrl+Shift+A")
        self.actionCopy.triggered.connect(self.copy_slot)
        self.copy_btn.clicked.connect(self.copy_slot)
        self.reset_btn.clicked.connect(self.reset_slot)

        self.actionInteractive_Clipboard.triggered.connect(
            lambda: (
                self.clipboard.dataChanged.connect(self.onClipboardChanged)
                if self.actionInteractive_Clipboard.isChecked()
                else self.clipboard.dataChanged.disconnect(self.onClipboardChanged)
            )
        )
        self.actionQr_Code.triggered.connect(lambda: self.qrcode())
        self.input_qrcode_btn.clicked.connect(lambda: self.qrcode(original=True))
        self.actionPersian_Keyboard.toggled.connect(self._persian_keyboard)
        # the marks are in another font than the vowels and the Latin letters, which can be shown together
        for action in (self.actionShow_Vowels, self.actionShow_Latin):
            action.toggled.connect(lambda on: on and self.actionMark_Misspellings.setChecked(False))
            self.actionMark_Misspellings.toggled.connect(lambda on, a=action: on and a.setChecked(False))
            action.triggered.connect(self._change_font)
        self.actionMark_Misspellings.triggered.connect(self._change_font)

        self.vertical_btn.clicked.connect(
            lambda: (
                self.actionSide_by_Side_View.setChecked(True),
                self._grid_layout("v"),
            )
        )
        self.horizontal_btn.clicked.connect(
            lambda: (
                self.actionSide_by_Side_View.setChecked(False),
                self._grid_layout("h"),
            )
        )
        # fmt: off
        self.actionSide_by_Side_View.triggered.connect(
            lambda: self._grid_layout("v")
            if self.actionSide_by_Side_View.isChecked()
            else self._grid_layout("h")
        )
        # fmt: on
        self.actionFull_Screen_Input.triggered.connect(self.full_screen_input_slot)

        self.action_dark.triggered.connect(
            lambda: (
                qdarktheme.setup_theme("dark"),
                self.settings.update({"view": {"theme": "dark"}}),
            )
        )
        self.action_Light.triggered.connect(
            lambda: (
                qdarktheme.setup_theme("light"),
                self.settings.update({"view": {"theme": "light"}}),
            )
        )
        self.action_Auto.triggered.connect(
            lambda: (
                qdarktheme.setup_theme("auto"),
                self.settings.update({"view": {"theme": "auto"}}),
            )
        )

        self.input_editor.verticalScrollBar().valueChanged.connect(self._sync_inout_scroll)
        self.output_editor.verticalScrollBar().valueChanged.connect(self._sync_inout_scroll)

        def check(value: bool):
            return lambda: (
                [checkbox.setChecked(value) for checkbox in self.options_action_menu],
                self.option_control(),
                self.autoedit_handler(),
            )

        self.actionSelect_All.triggered.connect(check(True))
        self.actionUnselect_All.triggered.connect(check(False))
        # fmt: off
        self.actionInvert_Selection.triggered.connect(
            lambda: (
                [
                    checkbox.setChecked(not checkbox.isChecked())
                    for checkbox in self.options_action_menu
                ],
                self.option_control(),
                self.autoedit_handler(),
            )
        )
        # fmt: on

    ####################### SLOTs ###############################
    def _sync_inout_scroll(self, value):
        max_in_scroll = self.input_editor.verticalScrollBar().maximum()
        max_out_scroll = self.output_editor.verticalScrollBar().maximum()
        sender = self.sender()
        if sender == self.input_editor.verticalScrollBar() and max_in_scroll != 0:
            new_value = int(value / max_in_scroll * max_out_scroll)
            self.output_editor.verticalScrollBar().valueChanged.disconnect(self._sync_inout_scroll)
            self.output_editor.verticalScrollBar().setValue(new_value)
            self.output_editor.verticalScrollBar().valueChanged.connect(self._sync_inout_scroll)

        elif sender == self.output_editor.verticalScrollBar() and max_out_scroll != 0:
            new_value = int(value / max_out_scroll * max_in_scroll)
            self.input_editor.verticalScrollBar().valueChanged.disconnect(self._sync_inout_scroll)
            self.input_editor.verticalScrollBar().setValue(new_value)
            self.input_editor.verticalScrollBar().valueChanged.connect(self._sync_inout_scroll)

    def show_help(self):
        if not hasattr(self, "_help_dialog"):
            self._help_dialog = HelpDialog(self)
        self._help_dialog.setWindowTitle(_translate("HelpDialog", "Negar-GUI Help"))
        self._help_dialog.reload()
        self._help_dialog.show()
        self._help_dialog.raise_()
        self._help_dialog.activateWindow()

    def about_negar_gui(self):
        AboutDialog(self).exec()

    def full_screen_input_slot(self):
        (
            self._grid_full_input()
            if self.actionFull_Screen_Input.isChecked()
            else self._grid_layout("v")
            if self.actionSide_by_Side_View.isChecked()
            else self._grid_layout("h")
        )

    def _grid_layout(self, layout="h"):
        assert layout in ("v", "h"), "Layout must be 'v' or 'h'"
        horizontal = Qt.Orientation.Horizontal  # "v" = side by side
        self.inout_splitter.setOrientation(horizontal if layout == "v" else Qt.Orientation.Vertical)
        (self.vertical_btn if layout == "v" else self.horizontal_btn).setChecked(True)
        self._move_result_buttons(self.output_pane_header)
        self.output_pane.show()
        QTimer.singleShot(0, self._fit_splitter)  # after the new orientation is laid out

    def _fit_splitter(self):
        """Split 50/50 and make the bar exactly as long as the boxes (side by side it skips the label row)."""
        self.inout_splitter.setSizes([10**6, 10**6])
        side = self.inout_splitter.orientation() == Qt.Orientation.Horizontal
        top = self.input_editor.y() if side else 0
        # re-set on every switch: Qt doesn't repolish the handle by itself when the orientation flips
        self.inout_splitter.setStyleSheet(
            f"QSplitter::handle {{ background: transparent; margin-top: {top}px; }}"
            "QSplitter::handle:hover { background: rgba(196, 125, 74, 90); }"
        )

    def _grid_full_input(self):
        self._move_result_buttons(self.input_pane_header)
        self.output_pane.hide()

    def _move_result_buttons(self, header):
        """QR and Copy act on the revision, but must stay reachable while its box is hidden."""
        header.addWidget(self.qrcode_btn)
        header.addWidget(self.copy_btn)
        self.input_qrcode_btn.setVisible(header is self.output_pane_header)  # two QR icons in one row look the same

    def _tts_set_text(self, speaking):
        """Turn the Read Aloud action and the reading box's button into Stop (or back)."""
        self.actionRead_Aloud.setText(
            _translate("MainWindow", "Stop &Reading") if speaking else _translate("MainWindow", "Read &Aloud")
        )
        speak, stop = QIcon(":/images/icons/speak.svg"), QIcon(":/images/icons/stop.svg")
        self.actionRead_Aloud.setIcon(stop if speaking else speak)
        for ed, b in self._box_speak_btns.items():
            b.setIcon(stop if speaking and ed is self._tts_ed else speak)

    def read_aloud(self, ed=None):
        """Read ed (or the focused box) aloud; a second press stops, a press on the other box switches to it."""
        if self._tts_stop:
            prev = self._tts_ed
            self._tts_halt()
            if ed is None or ed is prev:
                return
        if ed is None:
            ed = self._last_box
        text = ed.textCursor().selectedText().replace("\u2029", "\n")
        base = ed.textCursor().selectionStart()  # where the text sits in the editor, for the highlight
        if not text.strip():
            text = self.cleaned_text if ed is self.output_editor and self.cleaned_text else ed.toPlainText()
            base = 0 if text == ed.toPlainText() else None  # the output editor can show more than it reads
        if not text.strip():
            return statusbar_timeout(self, _translate("MainWindow", "There is no text to read!"))
        if not tts.available():
            return self._tts_box(QMessageBox.Icon.Information, tts.install_hint())
        try:
            from PyQt6.QtMultimedia import QAudioOutput, QMediaPlayer
        except ImportError:
            return QMessageBox.warning(self, "Negar", "QtMultimedia is not available.")
        if self._tts_player is None:
            self._tts_player = QMediaPlayer(self)
            self._tts_player.setAudioOutput(QAudioOutput(self))
            self._tts_player.mediaStatusChanged.connect(
                lambda st: st == QMediaPlayer.MediaStatus.EndOfMedia and self._tts_next()
            )
        self._tts_gen += 1
        self._tts_stop, self._tts_dir, self._tts_finished = Event(), tempfile.mkdtemp(prefix="negar-tts-"), False
        self._tts_busy = False
        self._tts_ed, self._tts_spans = (
            ed,
            [(base + _u16(text, a), base + _u16(text, b)) for a, b in tts.segments(text)] if base is not None else [],
        )
        self._tts_set_text(True)
        self._tts_dlg = dlg = QProgressDialog(
            _translate("MainWindow", "Preparing the voice model..."), _translate("MainWindow", "Cancel"), 0, 0, self
        )
        dlg.setWindowTitle("Negar")
        dlg.setWindowModality(Qt.WindowModality.NonModal)  # the window stays usable meanwhile
        dlg.setAutoClose(False)
        dlg.setAutoReset(False)
        dlg.setMinimumDuration(0)
        dlg.canceled.connect(self._tts_halt)
        dlg.show()
        Thread(target=self._tts_worker, args=(self._tts_gen, text, self._tts_stop, self._tts_dir), daemon=True).start()

    def _tts_worker(self, gen, text, stop, folder):
        def progress(done, total):
            self.tts_progress.emit(gen, done * 100 // total if total else -1)

        try:
            for path, seg in tts.synthesize(text, stop, progress, folder):
                self.tts_chunk.emit(gen, path, seg)
            self.tts_done.emit(gen, "")
        except RuntimeError as e:
            if "has been deleted" not in str(e):  # window closed while speaking: nothing left to tell
                self.tts_done.emit(gen, str(e) if isinstance(e, tts.TTSError) else f"Text-to-speech failed: {e}")
        except Exception as e:  # anything else must not die silently in the thread
            self.tts_done.emit(gen, f"Text-to-speech failed: {e}")

    def _tts_on_progress(self, gen, percent):
        if gen != self._tts_gen or not self._tts_dlg:
            return
        dlg, phase = self._tts_dlg, percent < 0
        if getattr(dlg, "_loading", None) != phase:  # relayout only when the phase changes, not per percent
            dlg._loading = phase
            dlg.setLabelText(
                _translate("MainWindow", "Loading the voice model...")
                if phase
                else _translate("MainWindow", "Downloading the voice model (one time only)...")
            )
            dlg.setRange(0, 0 if phase else 100)
        if not phase:
            dlg.setValue(percent)

    def _tts_close_dialog(self):
        if self._tts_dlg:
            self._tts_dlg.canceled.disconnect(self._tts_halt)  # hiding must not count as cancelling
            self._tts_dlg.close()
            self._tts_dlg.deleteLater()
            self._tts_dlg = None

    def _tts_highlight(self, seg):
        ed = self._tts_ed
        if ed is None:
            return
        if seg is None or seg >= len(self._tts_spans):
            return ed.setExtraSelections([])
        cur = QTextCursor(ed.document())
        cur.setPosition(self._tts_spans[seg][0])
        cur.setPosition(self._tts_spans[seg][1], QTextCursor.MoveMode.KeepAnchor)
        sel = QTextEdit.ExtraSelection()
        sel.cursor = cur
        sel.format.setBackground(QColor(216, 158, 118, 110))  # the app's accent colour
        ed.setExtraSelections([sel])
        keep = ed.textCursor()  # scroll to the sentence without touching the user's selection
        ed.setTextCursor(cur)
        ed.ensureCursorVisible()
        ed.setTextCursor(keep)

    def _tts_on_chunk(self, gen, path, seg):
        if gen != self._tts_gen:
            return
        self._tts_close_dialog()
        self._tts_queue.append((path, seg))
        if not self._tts_busy:  # the player's own state lags behind play(), and chunks now arrive within milliseconds
            self._tts_next()

    def _set_tts_engine(self, name, preload=True):
        tts.set_engine(name)
        for a in self._tts_actions.actions():
            a.setChecked(a.data() == name)
        if preload:
            tts.preload()  # the model loads while the user starts typing

    def _retranslate_tts_engines(self):
        persian = self.settings.get("settings", {}).get("language") == "Persian"  # not loaded yet at startup
        self.menuVoice.setTitle("صدا" if persian else "&Voice")
        for a in self._tts_actions.actions():
            e = tts.ENGINES[a.data()]
            a.setText(e["fa"] if persian else e["title"])

    def _tts_box(self, icon, message):
        persian = self.settings["settings"]["language"] == "Persian"
        box = QMessageBox(icon, "Negar", tts.localized(message, persian), QMessageBox.StandardButton.Ok, self)
        if persian:  # Qt's own translations are not loaded, so the stock button stays English
            box.button(QMessageBox.StandardButton.Ok).setText("تأیید")
        box.exec()

    def _tts_on_done(self, gen, error):
        if gen != self._tts_gen:
            return
        self._tts_finished = True
        if error:
            self._tts_halt()
            self._tts_box(QMessageBox.Icon.Warning, error)
        elif not self._tts_busy and not self._tts_queue:
            self._tts_halt()

    def _tts_next(self):
        self._tts_busy = bool(self._tts_queue)
        if self._tts_queue:
            path, seg = self._tts_queue.pop(0)
            self._tts_highlight(seg)
            self._tts_player.setSource(QUrl.fromLocalFile(path))
            self._tts_player.play()
        elif self._tts_finished:
            self._tts_halt()

    def _tts_halt(self):
        if self._tts_stop:
            self._tts_stop.set()
        self._tts_gen += 1  # drops anything the worker still emits
        self._tts_stop, self._tts_queue, self._tts_busy = None, [], False
        self._tts_close_dialog()
        self._tts_highlight(None)
        if self._tts_player:
            self._tts_player.stop()
            self._tts_player.setSource(QUrl())
        if self._tts_dir:
            shutil.rmtree(self._tts_dir, ignore_errors=True)
            self._tts_dir = None
        self._tts_set_text(False)
        self._statusBar()

    def read_screen(self):
        self._ocr_hidden = True
        self.hide()  # keep Negar out of the screenshot
        QTimer.singleShot(300, self._ocr_run)

    def _ocr_run(self):
        try:
            ocr.capture(self._ocr_done, self._ocr_error)
        except ocr.OCRError as e:
            self._ocr_error(e)

    def _ocr_error(self, e):
        self.show()
        QMessageBox.warning(self, "Negar", str(e))

    def read_clipboard_image(self):
        image = self.clipboard.image()
        if image.isNull():
            statusbar_timeout(self, _translate("MainWindow", "There is no image in the clipboard!"))
        else:
            self._ocr_done(image)

    def _ocr_done(self, image):
        self.show()
        self.activateWindow()
        if image is None:
            return
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            text = ocr.read_text(image, self._ocr_langs())
        except ocr.OCRError as e:
            return self._ocr_error(e)
        finally:
            QApplication.restoreOverrideCursor()
        if text:
            self.input_editor.setPlainText(text)
            key = self._llm_settings().get("ocr_prompt")
            if key in self._llm_prompts():
                self.llm_fix_text_slot(key)  # the source's bound prompt runs right after reading
            else:
                self.edit_text()
        else:
            statusbar_timeout(self, _translate("MainWindow", "No text found in the selected region!"))

    def _ocr_langs(self):
        return [a.data() for a in self._ocr_actions if a.isChecked()]

    def _set_ocr_langs(self, langs):
        for a in self._ocr_actions:
            a.setChecked(a.data() in langs)
        if not self._ocr_langs():  # a saved list from an older version, or empty: keep one language on
            self._ocr_actions[1].setChecked(True)

    def _ocr_toggled(self, checked):
        if not self._ocr_langs():  # at least one language stays on
            self.sender().setChecked(True)
        self.settings["settings"]["ocr-language"] = self._ocr_langs()

    def _retranslate_ocr(self):
        self.actionScreen_Reader.setText(_translate("MainWindow", "&Read Text from Screen"))
        self.actionClipboard_Reader.setText(_translate("MainWindow", "Read Text from Clipboard &Image"))
        self.screen_btn.setToolTip(_translate("MainWindow", "Read text from screen Ctrl+Shift+O"))
        self.clipboard_btn.setToolTip(_translate("MainWindow", "Read text from clipboard image Ctrl+Alt+O"))
        for b in self._box_speak_btns.values():
            b.setToolTip(_translate("MainWindow", "Read this box aloud (press again to stop)"))
        self.menuOCR.setTitle(_translate("MainWindow", "&OCR"))
        for a, (title, _) in zip(self._ocr_actions, OCR_CHOICES):
            a.setText(_translate("MainWindow", title))
        self._retranslate_tts_engines()

    def qrcode(self, original=False):
        # Check if Shift is held when button clicked
        modifiers = QApplication.keyboardModifiers()
        if original or modifiers == Qt.KeyboardModifier.ShiftModifier:
            text = self.input_editor.toPlainText().strip()
            qr_text = text
        else:
            text = self.output_editor.toPlainText().strip()
            qr_text = self.cleaned_text

        if len(text) == 0:
            if self.settings["settings"]["language"] == "Persian":
                statusbar_timeout(self, "هیچ متنی برای نمایش از طریق کد QR وجود ندارد!")
            else:  # English
                statusbar_timeout(self, "There is no text to be fed to the QR Code!")
            return
        qr = QRCode(
            version=1,
            error_correction=ERROR_CORRECT_L,
            box_size=10,
            border=4,
        )
        # qr.add_data(self.output_editor.toPlainText())
        qr.add_data(qr_text)
        qr.make(fit=True)
        # Follow the active theme; dark theme gives light-on-dark modules (scanners that can't read inverted codes need the light theme).
        pal = self.palette()
        img = qr.make_image(
            fill_color=pal.color(QPalette.ColorRole.WindowText).name(),
            back_color=pal.color(QPalette.ColorRole.Window).name(),
        )
        temp_path = Path(tempfile.gettempdir())
        img.save(temp_path / "negar-gui_qrcode.png")
        pixmap = QPixmap(f"{(temp_path / 'negar-gui_qrcode.png').absolute()}")
        # screen = QApplication.desktop().screenGeometry()
        screen = QApplication.primaryScreen().geometry()
        w = min(screen.height(), screen.width())
        if w - 90 < img.size[0]:
            # pixmap = pixmap.scaled(w - 90, w - 90, Qt.KeepAspectRatio)
            pixmap = pixmap.scaled(w - 90, w - 90, Qt.AspectRatioMode.KeepAspectRatio)

        qr_window = HelpWindow(parent=self, title="QR Code", label=pixmap)
        qr_window.buttonBox.setLayoutDirection(
            Qt.LayoutDirection.RightToLeft
            if self.layoutDirection() == Qt.LayoutDirection.LeftToRight
            else Qt.LayoutDirection.LeftToRight
        )
        qr_window.show()

        (Path(temp_path) / "negar-gui_qrcode.png").unlink()

    def _statusBar(self, notification="", timeout=0):
        is_persian = self.settings.get("settings", {}).get("language") == "Persian"
        message = f"\u202b{notification}\u202c" if is_persian else notification
        self._status_label.setText(message)
        self._status_timer.stop()  # it belongs to the previous message
        if timeout:
            self._status_timer.start(timeout)

    def _statusBar_tr(self, context, source, timeout=0, *args):
        text = _translate(context, source)
        if args:
            text = text.format(*args)
        self._last_tr = (context, source, args, timeout)
        self._statusBar(text, timeout)

    def open_file_slot(self):
        filename, _ = self.fileDialog.getOpenFileName(
            self,
            "Open File - A Plain Text",
            ".",
            "Text Files (*.txt);;All Files (*)",
        )
        if filename:
            with Path(filename).open(encoding="utf-8") as f:
                try:
                    self.input_editor.setPlainText(str(f.read()))
                    self.filename = Path(filename)
                    MAIN_WINDOW.setWindowTitle(f"Negar - {self.filename.name}")
                    statusbar_timeout(self, "File Opened.")
                except Exception as e:
                    self.input_editor.setPlainText(e.args[1])

    def save_file_slot(self):
        if not self.output_editor.toPlainText():
            return
        if hasattr(self, "filename") and self.filename:
            with open(self.filename, "w", encoding="utf-8") as f:
                try:
                    f.write(self._output_text())
                    statusbar_timeout(self, "File Saved.")
                except Exception as e:
                    self.output_editor.setPlainText(e.args[1])
        else:
            self.export_file_slot()

    def export_file_slot(self):
        if not self.output_editor.toPlainText():
            return
        filename, ext_type = self.fileDialog.getSaveFileName(
            self,
            "Save File",
            ".",
            "Text Files (*.txt);;All Files (*)",
        )
        ext = ".txt" if ext_type.find(".txt") and not filename.endswith(".txt") else ""
        if filename:
            with Path(f"{filename}{ext}").open("w", encoding="utf-8") as f:
                try:
                    f.write(self._output_text())
                    self.filename = Path(f"{filename}{ext}")
                    MAIN_WINDOW.setWindowTitle(f"Negar - {self.filename.name}")
                    statusbar_timeout(self, "File Saved.")
                except Exception as exception:
                    self.output_editor.setPlainText(exception.args[1])

    def set_ui_language(self):
        """Change ui language."""
        _app = QApplication.instance()
        if self.settings["settings"]["language"] == "Persian":
            self.trans.load("fa", directory=f"{NEGARGUIPATH}/ts")
            self.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
            self.centralwidget.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
            self.statusBar.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
            self._status_label.setAlignment(
                Qt.AlignmentFlag.AlignLeading | Qt.AlignmentFlag.AlignVCenter
            )  # Qt flips left/right itself in RTL
            self.menubar.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
            for menu in self.menubar.findChildren(QMenu):
                menu.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
            _app.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
        elif self.settings["settings"]["language"] == "English":
            self.trans.load("en")
            self.setLayoutDirection(Qt.LayoutDirection.LeftToRight)
            self.centralwidget.setLayoutDirection(Qt.LayoutDirection.LeftToRight)
            self.statusBar.setLayoutDirection(Qt.LayoutDirection.LeftToRight)
            self._status_label.setAlignment(Qt.AlignmentFlag.AlignLeading | Qt.AlignmentFlag.AlignVCenter)
            self.menubar.setLayoutDirection(Qt.LayoutDirection.LeftToRight)
            for menu in self.menubar.findChildren(QMenu):
                menu.setLayoutDirection(Qt.LayoutDirection.LeftToRight)
            _app.setLayoutDirection(Qt.LayoutDirection.LeftToRight)
        else:
            return
        _app.installTranslator(self.trans)
        self.retranslateUi(self)
        self.comparative_output_chkbox.setToolTip(
            _translate("MainWindow", "Show the changes Negar made, struck through and highlighted")
        )
        self.markdown_chkbox.setToolTip(
            _translate("MainWindow", "Render the output as Markdown; the text itself is not edited again")
        )
        self.actionPersian_Keyboard.setText(_translate("MainWindow", "Persian Keyboard on Startup"))
        self.actionMark_Misspellings.setText(_translate("MainWindow", "Mark Misspellings"))
        self.actionShow_Vowels.setText(_translate("MainWindow", "Show Vowels"))
        self.actionShow_Latin.setText(_translate("MainWindow", "Show Latin Pronunciation"))
        self._retranslate_ocr()
        self._build_llm_menu()
        for b in self.centralwidget.findChildren(QPushButton):  # icon-only buttons: name them for screen readers
            if not b.text():
                b.setAccessibleName(b.toolTip().split("\n")[0])
        if not self.llm_btn.isEnabled() and hasattr(self, "_llm_pending_prompt"):
            prompt_name = self.prompt_title(self._llm_pending_prompt)
            self._statusBar_tr("MainWindow", "Running {}...", 0, prompt_name)
        elif hasattr(self, "_last_tr"):
            ctx, src, args, to = self._last_tr
            self._statusBar_tr(ctx, src, to, *args)

    # def retranslateUi(self, MyWindow):
    # super(MyWindow, self).retranslateUi()
    # _translate = QtCore.QCoreApplication.translate
    # MyWindow.fileDialog.setText(_translate(self.fileDialog.name(), "Open File - A Plain Text"))

    def copy_slot(self):
        # output = self.output_editor.toPlainText()
        output = self.cleaned_text
        if output:
            # QApplication.clipboard().setText(output)
            QGuiApplication.clipboard().setText(output)
            statusbar_timeout(self, _translate("MainWindow", "Corrected text copied"))
        return output

    def reset_slot(self):
        """Empty the input through a cursor: unlike clear(), Ctrl+Z brings the text back."""
        cur = QTextCursor(self.input_editor.document())
        cur.select(QTextCursor.SelectionType.Document)
        cur.removeSelectedText()
        self.cleaned_text = ""  # without real-time edit nothing else empties it, and Copy would return the old text
        self.input_editor.setFocus()  # so Ctrl+Z reaches it

    ####################### EVENTs ###############################
    def onClipboardChanged(self):
        text = self.clipboard.text()
        if text:
            self.input_editor.setPlainText(text)
            self.edit_text()

    def _persian_keyboard(self, on):
        if on and not self._restore_keyboard:
            self._restore_keyboard = keyboard_layout.switch_to_persian()
        elif not on and self._restore_keyboard:
            self._restore_keyboard()
            self._restore_keyboard = None

    def _change_font(self):
        """Marks, vowels and Latin letters are each drawn by a bundled font; with none on, the system font is back."""
        use_bundled_font(QApplication.instance(), self.actionMark_Misspellings.isChecked())
        self.setStyleSheet(self.styleSheet())  # styled widgets (menu bar, buttons) keep the old app font until restyled
        for editor in (self.input_editor, self.output_editor):
            editor.setFont(QApplication.font())  # the vowel and Latin fonts are slow: space the lines without them
            self._space_lines(editor)
        self._apply_font_size()

    def changeEvent(self, event):
        # switch on first focus, not on show: per-window layouts (GNOME, Windows) apply to the focused window
        if (
            event.type() == QEvent.Type.ActivationChange
            and self.isActiveWindow()
            and not hasattr(self, "_keyboard_initialized")
        ):
            self._keyboard_initialized = True
            on = self.settings.get("settings", {}).get("persian-keyboard", True)
            self.actionPersian_Keyboard.setChecked(on)
            if on:
                self._persian_keyboard(True)
        super().changeEvent(event)

    def closeEvent(self, event):
        self._tts_halt()
        tts.shutdown()
        self.__save_settings()
        self._persian_keyboard(False)
        WindowSettings.closeEvent(self, event)
        del event
        # event = QEvent(QEvent.Clipboard)
        # QApplication.sendEvent(QApplication.clipboard(), event)
        if text := self.copy_slot():  # an empty one would erase what the user copied elsewhere
            pyclipcopy(text)
        # Exit the application when the main window is closed
        QApplication.instance().quit()

    def showEvent(self, event):
        if getattr(self, "_ocr_hidden", False):  # shown again after the screenshot: keep the live settings
            self._ocr_hidden = False
            return QMainWindow.showEvent(self, event)
        WindowSettings.showEvent(self, event)
        del event
        self.font_slider.blockSignals(True)  # no zoom popup while restoring settings
        self.__load_settings()
        self._build_llm_menu()  # user prompts / selection come from the loaded settings
        self.font_slider.blockSignals(False)
        saved = self.settings.get("settings", {})
        self.actionMark_Misspellings.setChecked(saved.get("mark-misspellings", True))
        self.actionShow_Vowels.setChecked(saved.get("show-vowels", False))
        self.actionShow_Latin.setChecked(saved.get("show-latin", False))
        self._change_font()
        # __load_settings rebuilds the grid (setParent(None)), which drops the focus set in __init__
        QTimer.singleShot(0, lambda: self.input_editor.setFocus(Qt.FocusReason.OtherFocusReason))

    def __load_settings(self):
        try:
            # view menu
            self.actionSide_by_Side_View.setChecked(self.settings["view"]["side-by-side"])
            self.actionFull_Screen_Input.setChecked(self.settings["view"]["full-screen-input"])
            self.full_screen_input_slot()
            self.font_slider.setValue(self.settings["view"]["font-size"])
            self.autoedit_chkbox.setChecked(self.settings["view"]["real-time-edit"])
            self.comparative_output_chkbox.setChecked(self.settings["view"]["comparative-mode"])
            qdarktheme.setup_theme(self.settings["view"]["theme"])
            # settings menu
            # fmt: off
            self.actionInteractive_Clipboard.setChecked(
                self.settings["settings"]["interactive-clipboard"]
            )
            # fmt: on
            self.set_ui_language()
            self._set_ocr_langs(self.settings["settings"].get("ocr-language", ["fas", "eng"]))
            self._set_tts_engine(self.settings["settings"].get("tts-engine", tts.DEFAULT_ENGINE))
            # connect interactive clipboard slot if it is checked
            if self.actionInteractive_Clipboard.isChecked():
                self.clipboard.dataChanged.connect(self.onClipboardChanged)
            # settings.editing-options
            sdict = self.settings["settings"]["editing-option"]
            self.actionFix_Dashes.setChecked(sdict["fix-dashes"])
            self.actionFix_three_dots.setChecked(sdict["fix-three-dots"])
            self.actionFix_English_quotes.setChecked(sdict["fix-english-quotes"])
            self.actionFix_hamzeh.setChecked(sdict["fix-hamzeh"])
            self.actionUse_Persian_yeh_to_show_hamzeh.setChecked(sdict["hamzeh-with-yeh"])
            self.actionFix_spacing_braces_and_quotes.setChecked(sdict["fix-spacing-bq"])
            self.actionFix_Arabic_numbers.setChecked(sdict["fix-arabic-num"])
            self.actionFix_English_numbers.setChecked(sdict["fix-english-num"])
            self.actionFix_non_Persian_chars.setChecked(sdict["fix-non-persian-chars"])
            self.actionFix_prefix_spacing.setChecked(sdict["fix-p-spacing"])
            self.actionFix_prefix_separating.setChecked(sdict["fix-p-separate"])
            self.actionFix_suffix_spacing.setChecked(sdict["fix-s-spacing"])
            self.actionFix_suffix_separating.setChecked(sdict["fix-s-separate"])
            self.actionFix_aggressive_punctuation.setChecked(sdict["aggressive"])
            self.actionCleanup_kashidas.setChecked(sdict["cleanup-kashidas"])
            self.actionCleanup_extra_marks.setChecked(sdict["cleanup-ex-marks"])
            self.actionCleanup_spacing.setChecked(sdict["cleanup-spacing"])
            self.actionTrim_Leading_Trailing_Whitespaces.setChecked(sdict["trim-lt-whitespaces"])
            self.actionExaggerating_ZWNJ.setChecked(sdict["exaggerating-zwnj"])
        except KeyError as err:
            self.settings.setdefault("settings", {}).setdefault("language", "English")
            logging.error("KeyError[%s]: Settings File Broken!" % err)
            self.set_ui_language()  # tooltips and button names
            QTimer.singleShot(0, self._fit_splitter)  # equal boxes on the first launch

    def __save_settings(self):
        settings = {
            "view": {
                "side-by-side": self.actionSide_by_Side_View.isChecked(),
                "full-screen-input": self.actionFull_Screen_Input.isChecked(),
                "font-size": self.font_slider.value(),
                "real-time-edit": self.autoedit_chkbox.isChecked(),
                "comparative-mode": self.comparative_output_chkbox.isChecked(),
                "theme": self.settings.get("view", {"theme": "dark"})["theme"],
            },
            "settings": {
                "interactive-clipboard": self.actionInteractive_Clipboard.isChecked(),
                "ocr-language": self._ocr_langs(),
                "tts-engine": tts.engine(),
                "persian-keyboard": self.actionPersian_Keyboard.isChecked(),
                "mark-misspellings": self.actionMark_Misspellings.isChecked(),
                "show-vowels": self.actionShow_Vowels.isChecked(),
                "show-latin": self.actionShow_Latin.isChecked(),
                "language": self.settings.get("settings", {"language": "English"})["language"],
                "editing-option": {
                    "fix-dashes": self.actionFix_Dashes.isChecked(),
                    "fix-three-dots": self.actionFix_three_dots.isChecked(),
                    "fix-english-quotes": self.actionFix_English_quotes.isChecked(),
                    "fix-hamzeh": self.actionFix_hamzeh.isChecked(),
                    "hamzeh-with-yeh": self.actionUse_Persian_yeh_to_show_hamzeh.isChecked(),
                    "fix-spacing-bq": self.actionFix_spacing_braces_and_quotes.isChecked(),
                    "fix-arabic-num": self.actionFix_Arabic_numbers.isChecked(),
                    "fix-english-num": self.actionFix_English_numbers.isChecked(),
                    "fix-non-persian-chars": self.actionFix_non_Persian_chars.isChecked(),
                    "fix-p-spacing": self.actionFix_prefix_spacing.isChecked(),
                    "fix-p-separate": self.actionFix_prefix_separating.isChecked(),
                    "fix-s-spacing": self.actionFix_suffix_spacing.isChecked(),
                    "fix-s-separate": self.actionFix_suffix_separating.isChecked(),
                    "aggressive": self.actionFix_aggressive_punctuation.isChecked(),
                    "cleanup-kashidas": self.actionCleanup_kashidas.isChecked(),
                    "cleanup-ex-marks": self.actionCleanup_extra_marks.isChecked(),
                    "cleanup-spacing": self.actionCleanup_spacing.isChecked(),
                    "trim-lt-whitespaces": self.actionTrim_Leading_Trailing_Whitespaces.isChecked(),
                    "exaggerating-zwnj": self.actionExaggerating_ZWNJ.isChecked(),
                },
            },
        }
        self.settings.update(settings)

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Escape:
            self.close()
        elif event.key() == Qt.Key.Key_F11:
            if self.isMaximized():
                self.showNormal()
            else:
                self.showMaximized()
        elif event.key() == Qt.Key.Key_S and event.modifiers() == (
            Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.AltModifier
        ):
            self.input_editor.setText(json.dumps(self.settings, indent=4))
        else:
            super().keyPressEvent(event)

    def wheelEvent(self, event):
        # modifiers = QApplication.keyboardModifiers()
        modifiers = event.modifiers()
        # if modifiers == Qt.ControlModifier:
        if modifiers == Qt.KeyboardModifier.ControlModifier:
            # smooth wheels/touchpads send <120 per event; keep the remainder instead of dropping it
            self._wheel_acc = getattr(self, "_wheel_acc", 0) + event.angleDelta().y()
            notches = int(self._wheel_acc / 120)
            self._wheel_acc -= notches * 120
            if notches:
                self.font_slider.setValue(self.font_slider.value() + notches)

    def autoedit_handler(self):
        """Edits the input text automatically if `autoedit` is checked."""
        self.edit_btn.setEnabled(not self.autoedit_chkbox.isChecked())
        self.edit_text()

    def _real_time_edit(self):
        """Every key redraws the whole output, too slow in the vowel and Latin fonts: they return once typing pauses."""
        if self.actionShow_Vowels.isChecked() or self.actionShow_Latin.isChecked():
            font = QApplication.font()
            font.setPointSize(self.font_slider.value())
            self.output_editor.setFont(font)
            if not hasattr(self, "_typing_timer"):
                self._typing_timer = QTimer(self, singleShot=True, interval=400)
                self._typing_timer.timeout.connect(self._apply_font_size)
            self._typing_timer.start()
        self.edit_text()

    def _set_font_size(self, _value=None, popup=True):
        if not popup:
            self._apply_font_size()
            return
        # relayout of big texts is slow; show the popup now, resize once the wheel/keys pause
        if not hasattr(self, "_font_timer"):
            self._font_timer = QTimer(self, singleShot=True, interval=60)
            self._font_timer.timeout.connect(self._apply_font_size)
        self._font_timer.start()
        self._show_zoom_popup(self.font_slider.value())

    def _apply_font_size(self):
        # widget font = document default font, so all existing and future text follows it
        size = self.font_slider.value()
        family = None  # vowels and Latin letters are for the texts only, not for menus and buttons
        vowels, latin = "ZirOZebar-Regular.ttf", "ZirOZebarLatin-Regular.ttf"
        if self.actionShow_Vowels.isChecked() and self.actionShow_Latin.isChecked():
            family = bundled_family(vowels, latin) or bundled_family(latin)
        elif self.actionShow_Vowels.isChecked():
            family = bundled_family(vowels)
        elif self.actionShow_Latin.isChecked():
            family = bundled_family(latin)
        for editor in (self.input_editor, self.output_editor):
            font = QApplication.font()  # not editor.font(): that keeps the old family when the font is changed
            if family:
                font.setFamily(family)
            font.setPointSize(size)
            editor.setFont(font)

    def _space_lines(self, editor):
        """Room under each line for what the font draws there. setPlainText() and the like drop the spacing, so check each change."""
        types = QtGui.QTextBlockFormat.LineHeightTypes
        height, kind = 0, types.SingleHeight
        if self.actionShow_Latin.isChecked():
            height, kind = LATIN_LINE_HEIGHT, types.ProportionalHeight
        elif self.actionShow_Vowels.isChecked() or self.actionMark_Misspellings.isChecked():
            height, kind = LINE_HEIGHT, types.ProportionalHeight
        doc = editor.document()
        if all(b.blockFormat().lineHeight() == height for b in (doc.begin(), doc.lastBlock())):
            return
        fmt = QtGui.QTextBlockFormat()
        fmt.setLineHeight(height, kind.value)
        cursor = QTextCursor(doc)
        cursor.select(QTextCursor.SelectionType.Document)
        undoable = doc.isUndoAvailable()
        editor.blockSignals(True)  # not a text change: no second edit
        if undoable:
            cursor.joinPreviousEditBlock()  # one undo reverts the text and its spacing together
        else:
            doc.setUndoRedoEnabled(False)  # nothing to undo, so the spacing must not become a step
        cursor.mergeBlockFormat(fmt)
        if undoable:
            cursor.endEditBlock()
        else:
            doc.setUndoRedoEnabled(True)
        editor.blockSignals(False)

    def _show_zoom_popup(self, size):
        if not hasattr(self, "_zoom_popup"):
            self._zoom_popup = QLabel(self)
            self._zoom_popup.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
            self._zoom_popup.setStyleSheet(
                "QLabel { background: rgba(40, 32, 28, 225); color: #f6e7dc;"
                " border: 1px solid #d89e76; border-radius: 10px;"
                " padding: 8px 16px; font-size: 13pt; }"
            )
            self._zoom_timer = QTimer(self, singleShot=True, interval=1200)
            self._zoom_timer.timeout.connect(self._zoom_popup.hide)
        default = 20  # slider default in ui/mwin.ui
        self._zoom_popup.setText(
            f"<b>{size}</b> pt&nbsp;&nbsp;<span style='color:#d89e76'>{round(size * 100 / default)}%</span>"
        )
        self._zoom_popup.adjustSize()
        top = self.input_editor.mapTo(self, QPoint(0, 0)).y() + 24  # over the editors, not the toolbar
        self._zoom_popup.move((self.width() - self._zoom_popup.width()) // 2, top)
        self._zoom_popup.raise_()
        self._zoom_popup.show()
        self._zoom_timer.start()

    def option_control(self):
        """Enable/Disable Editing features."""
        self.editing_options = []
        if not self.actionFix_Dashes.isChecked():
            self.editing_options.append("fix-dashes")
        if not self.actionFix_three_dots.isChecked():
            self.editing_options.append("fix-three-dots")
        if not self.actionFix_English_quotes.isChecked():
            self.editing_options.append("fix-english-quotes")
        if not self.actionFix_hamzeh.isChecked():
            self.editing_options.append("fix-hamzeh")
        if not self.actionUse_Persian_yeh_to_show_hamzeh.isChecked():
            self.editing_options.append("hamzeh-with-yeh")
        if not self.actionFix_spacing_braces_and_quotes.isChecked():
            self.editing_options.append("fix-spacing-bq")
        if not self.actionFix_Arabic_numbers.isChecked():
            self.editing_options.append("fix-arabic-num")
        if not self.actionFix_English_numbers.isChecked():
            self.editing_options.append("fix-english-num")
        if not self.actionFix_non_Persian_chars.isChecked():
            self.editing_options.append("fix-non-persian-chars")
        if not self.actionFix_prefix_spacing.isChecked():
            self.editing_options.append("fix-p-spacing")
        if not self.actionFix_prefix_separating.isChecked():
            self.editing_options.append("fix-p-separate")
        if not self.actionFix_suffix_spacing.isChecked():
            self.editing_options.append("fix-s-spacing")
        if not self.actionFix_suffix_separating.isChecked():
            self.editing_options.append("fix-s-separate")
        if not self.actionFix_aggressive_punctuation.isChecked():
            self.editing_options.append("aggressive")
        if not self.actionCleanup_kashidas.isChecked():
            self.editing_options.append("cleanup-kashidas")
        if not self.actionCleanup_extra_marks.isChecked():
            self.editing_options.append("cleanup-ex-marks")
        if not self.actionCleanup_spacing.isChecked():
            self.editing_options.append("cleanup-spacing")
        if not self.actionTrim_Leading_Trailing_Whitespaces.isChecked():
            self.editing_options.append("trim-lt-whitespaces")
        if not self.actionExaggerating_ZWNJ.isChecked():
            self.editing_options.append("exaggerating-zwnj")

    def edit_text(self, text=None):
        if text:
            return PersianEditor(text, *self.editing_options).cleanup()

        self.output_editor.clear()
        persian_editor = PersianEditor(
            self.input_editor.toPlainText(),
            *self.editing_options,
        )
        # self.output_editor.append(persian_editor.cleanup())
        self.cleaned_text = persian_editor.cleanup()
        if self.comparative_output_chkbox.isChecked():
            colorized_text = Redlines(
                re.sub(r"\s*?\n", " <br> ", self.input_editor.toPlainText().strip()),
                self.cleaned_text.strip().replace("\n", " <br> "),
            )
            try:
                self.output_editor.append(
                    re.sub(r"\s*?<br>\s*?", "<br>", colorized_text.output_markdown)  # noqa: COM812
                )
            except:  # noqa: E722
                pass
        else:
            self._show_output(self.cleaned_text)

    def _rerender_output(self):
        """Redraw the already-edited text; unlike edit_text it doesn't run Negar again."""
        if self.comparative_output_chkbox.isChecked() or not self.cleaned_text:
            return
        self.output_editor.clear()
        self._show_output(self.cleaned_text)

    def _show_output(self, text):
        """Plain text with HTML tags compiled, or rendered Markdown (common tags converted) when the Markdown box is checked."""
        if self.markdown_chkbox.isChecked():
            # shortcut: Qt's Markdown shows raw HTML literally, so only these tags are converted; extend if more show up
            text = re.sub(r"(?i)<br\s*/?>", "  \n", text)
            text = re.sub(r"(?i)</?(b|strong)>", "**", text)
            text = re.sub(r"(?i)</?(i|em)>", "*", text)
            self.output_editor.setMarkdown(text)
        elif re.search(r"(?i)</?(br|b|i|u|p|strong|em|ul|ol|li|h[1-6])\b[^>]*>", text):
            self.output_editor.setHtml(text.replace("\n", "<br>"))
        else:
            self.output_editor.append(text)

    def _output_text(self):
        """Output as plain text; rendered Markdown would lose its markup on save."""
        return self.cleaned_text if self.markdown_chkbox.isChecked() else self.output_editor.toPlainText()

    ####################### LLM ###############################
    def _build_llm_menu(self):
        for a in getattr(self, "_llm_prompt_actions", {}).values():
            self.menuLLM.removeAction(a)
        self._llm_prompt_actions = {}
        acts = self.menuLLM.actions()
        sep = acts[acts.index(self.actionManage_Prompts) - 1]  # prompts go above the separator
        current = self._llm_prompt_key()
        for key, prompt in self._llm_prompts().items():
            action = QtGui.QAction(self.prompt_title(prompt), self)
            action.setCheckable(True)
            action.setChecked(key == current)
            action.triggered.connect(lambda checked, k=key: self._set_llm_prompt(k))
            self.menuLLM.insertAction(sep, action)
            self._llm_prompt_actions[key] = action
        self.prompt_combo.clear()
        for key, prompt in self._llm_prompts().items():
            self.prompt_combo.addItem(self.prompt_title(prompt), key)
            self.prompt_combo.setItemData(
                self.prompt_combo.count() - 1, self.prompt_title(prompt), Qt.ItemDataRole.ToolTipRole
            )
        self.prompt_combo.setCurrentIndex(self.prompt_combo.findData(current))
        self.prompt_combo.setToolTip(_translate("MainWindow", "Prompt used by the AI button"))
        self._build_ocr_prompt_menu()
        self._update_llm_tooltip()

    def _build_ocr_prompt_menu(self):
        """Submenu of the OCR menu: the prompt that runs right after either OCR button reads text."""
        menu, llm = self.menuOCRPrompt, self._llm_settings()
        menu.clear()
        group = QtGui.QActionGroup(menu)
        choices = [(None, _translate("MainWindow", "None"))]
        choices += [(k, self.prompt_title(p)) for k, p in self._llm_prompts().items()]
        for key, name in choices:
            a = menu.addAction(name)
            a.setCheckable(True)
            a.setChecked(llm.get("ocr_prompt") == key)
            a.triggered.connect(lambda _, k=key: llm.__setitem__("ocr_prompt", k))
            group.addAction(a)
        if not group.checkedAction():  # bound prompt was deleted
            group.actions()[0].setChecked(True)

    def _update_llm_tooltip(self):
        provider = self._llm_settings().get("provider", llm_providers.DEFAULT_PROVIDER)
        today, total = usage_log.counts(provider)
        name = llm_providers.PROVIDERS.get(provider, {}).get("name", provider).split(" (")[0]
        self.llm_btn.setToolTip(
            bidi_text(
                self,
                _translate("MainWindow", "Fix grammar with AI")
                + " Ctrl+Shift+A\n"
                + _translate("MainWindow", "{}: {} requests today, {} in total").format(
                    f"\u2068{name}\u2069",  # isolate the Latin name so it can't reorder the Persian around it
                    localize_digits(self, today),
                    localize_digits(self, total),
                ),
            )
        )

    def _llm_settings(self):
        llm = self.settings.setdefault("llm", {"provider": llm_providers.DEFAULT_PROVIDER})
        defaults = llm_providers.DEFAULT_USER_PROMPTS
        # shortcut: old settings only have the bool, so the 14 defaults of v1.5.5 count as already seeded
        seen = set(llm.get("seeded_prompts") or ([p["name"] for p in defaults[:14]] if llm.get("seeded") else []))
        have = {p["name"] for p in llm.get("prompts", [])}
        new = [p for p in defaults if p["name"] not in seen]  # new defaults are added once, so deleting one sticks
        if new:
            llm["prompts"] = [p for p in new if p["name"] not in have] + llm.get("prompts", [])
            llm["seeded_prompts"] = [p["name"] for p in defaults]
            llm["seeded"] = True
            if len(seen):  # an existing user: tell them what arrived
                llm["new_prompts"] = [p["name"] for p in new]
        if llm.get("new_prompts") and not getattr(self, "_new_prompts_shown", False):
            self._new_prompts_shown = True
            QTimer.singleShot(0, self._show_new_prompts)
        return llm

    def _show_new_prompts(self):
        llm = self.settings["llm"]
        by_name = {p["name"]: p for p in llm_providers.DEFAULT_USER_PROMPTS}
        names = "\n".join("• " + self.prompt_title(by_name.get(n, {"name": n})) for n in llm["new_prompts"])
        dlg = NewPromptsDialog(self, names)
        dlg.exec()
        if not dlg.show_again.isChecked():
            llm.pop("new_prompts", None)

    def _llm_provider_dialog(self):
        accepted = LLMProviderDialog(self, self._llm_settings()).exec() == QDialog.DialogCode.Accepted
        self._update_llm_tooltip()
        return accepted

    def prompt_title(self, prompt):
        """Persian name in Persian mode (when set), else the English name."""
        if self.settings.get("settings", {}).get("language") == "Persian" and prompt.get("name_fa"):
            return prompt["name_fa"]
        return prompt["name"]

    def _llm_prompts(self):
        return llm_providers.all_prompts(self._llm_settings().setdefault("prompts", []))

    def _llm_prompt_key(self):
        key = self._llm_settings().get("prompt")
        prompts = self._llm_prompts()
        return key if key in prompts else next(iter(prompts), None)

    def _manage_prompts(self):
        PromptsDialog(self, self._llm_settings().setdefault("prompts", [])).exec()
        self._build_llm_menu()

    def _set_llm_prompt(self, key):
        self._llm_settings()["prompt"] = key
        self.prompt_combo.setCurrentIndex(self.prompt_combo.findData(key))
        for k, action in self._llm_prompt_actions.items():
            action.setChecked(k == key)

    def _llm_spin_tick(self):
        self._llm_spin_angle = (self._llm_spin_angle + 45) % 360
        t = QtGui.QTransform().rotate(self._llm_spin_angle)
        pix = self._llm_icon_base.transformed(t, Qt.TransformationMode.SmoothTransformation)
        self.llm_btn.setIcon(QIcon(pix))

    def _llm_spin_stop(self):
        self._llm_spin_timer.stop()
        self.llm_btn.setIcon(QIcon(self._llm_icon_base))

    def llm_fix_text_slot(self, key=None):  # clicked(bool) passes False: falls back to the selected prompt
        text = self.input_editor.toPlainText()
        if not text.strip():
            return
        if not self._llm_prompts():  # user deleted every prompt
            return self._manage_prompts()
        llm = self._llm_settings()
        provider = llm.get("provider", llm_providers.DEFAULT_PROVIDER)
        if provider not in llm_providers.PROVIDERS:
            provider = llm["provider"] = llm_providers.DEFAULT_PROVIDER
        needs_key = llm_providers.PROVIDERS[provider]["key_url"]
        if needs_key and not llm.get("keys", {}).get(provider):
            if not self._llm_provider_dialog():
                return
            return self.llm_fix_text_slot(key)
        self.llm_btn.setEnabled(False)
        self._llm_spin_timer.start()
        self._llm_retries = 2
        self._llm_pending_text = text
        self._llm_pending_prompt = self._llm_prompts()[key or self._llm_prompt_key()]
        self._statusBar_tr("MainWindow", "Running {}...", 0, self.prompt_title(self._llm_pending_prompt))
        self.statusBar.repaint()
        self._llm_send()

    def _llm_send(self):
        llm = self._llm_settings()
        provider = llm["provider"]
        self._llm_model = llm.get("models", {}).get(provider) or llm_providers.PROVIDERS[provider]["model"]
        self._llm_provider_name = llm_providers.PROVIDERS[provider]["name"].split(" (")[0]  # drop "(free key)"
        url, headers, payload = llm_providers.build_request(
            self._llm_pending_text,
            self._llm_pending_prompt,
            provider,
            llm.get("keys", {}).get(provider, ""),
            llm.get("models", {}).get(provider, ""),
        )
        req = QNetworkRequest(QUrl(url))
        for name, value in headers.items():
            req.setRawHeader(name.encode(), value.encode())

        self._llm_reply = self._llm_nam.post(req, QByteArray(json.dumps(payload).encode()))
        self._llm_reply.finished.connect(self._on_llm_reply)

    def _on_llm_reply(self):
        self._llm_reply.finished.disconnect()
        data = self._llm_reply.readAll().data().decode()
        status = self._llm_reply.attribute(QNetworkRequest.Attribute.HttpStatusCodeAttribute)

        ok = False
        retry = True
        if status in (401, 403):
            retry = False
            err = _translate("MainWindow", "{} rejected the API key. Check it in Assistant → AI Provider...").format(
                self._llm_provider_name
            )
        elif status in (402, 429):
            retry = False  # retrying a rate limit just burns the next free slot
            err = _translate(
                "MainWindow", "{} limit reached. Wait a bit, or pick another provider in Assistant → AI Provider..."
            ).format(self._llm_provider_name)
        elif status and status != 200:
            err = f"HTTP {status}: {data[:200]}"
        else:
            try:
                result = llm_providers.parse_reply(json.loads(data))
                ok = True
            except (KeyError, IndexError, TypeError, json.JSONDecodeError) as e:
                err = f"LLM response parse failed: {e}"

        usage_log.log_request(
            self._llm_settings()["provider"], self._llm_model, self._llm_pending_prompt["name"], status, ok
        )
        self._update_llm_tooltip()
        if ok:
            self._llm_spin_stop()
            self.output_editor.clear()
            self._show_output(result)
            self.cleaned_text = result
            self.llm_btn.setEnabled(True)
            self._statusBar_tr("MainWindow", "Grammar fix complete.")
            self._llm_reply.deleteLater()
            return

        if retry and self._llm_retries > 0:
            self._llm_retries -= 1
            self._statusBar_tr("MainWindow", "Retrying...")
            self._llm_reply.deleteLater()
            QTimer.singleShot(1000, self._llm_send)
            return

        self._llm_spin_stop()
        self.llm_btn.setEnabled(True)
        self.output_editor.setPlainText(_translate("MainWindow", "AI Error: {}").format(err))
        self._statusBar_tr("MainWindow", "AI Error: {}", 10000, err)
        self._llm_reply.deleteLater()


def statusbar_timeout(self, notification, timeout=5000):
    self._statusBar(notification, timeout)


def bundled_family(*files):
    """Load a bundled font, or two joined into one, on first use; its family name, or "" if it can't be loaded."""
    app = QApplication.instance()
    key = "+".join(files)
    if app.property(key) is None:  # kept on the app: Qt drops the loaded fonts with it
        try:
            data = [Path(NEGARGUIPATH, "fonts", file).read_bytes() for file in files]
            font = zir_o_zebar.join(*data) if len(data) > 1 else data[0]
        except (OSError, ValueError, LookupError, struct.error) as err:
            logging.warning("%s: %r", key, err)
            font = b""
        font_id = QtGui.QFontDatabase.addApplicationFontFromData(font)
        families = QtGui.QFontDatabase.applicationFontFamilies(font_id)
        if not families:
            logging.warning("The bundled font %s could not be loaded.", key)
        app.setProperty(key, families[0] if families else "")
    return app.property(key)


def use_bundled_font(app, on=True):
    """Set Ghalatyab Notes, which marks Persian misspellings, as the app font; the system font stays if it can't load."""
    if app.property("system-font") is None:  # first call
        app.setProperty("system-font", app.font())
    font = QtGui.QFont(app.property("system-font"))
    if on and (family := bundled_family("GhalatyabNotes-Regular.ttf")):
        font.setFamily(family)
    app.setFont(font)


def main(args=docopt(__doc__)):
    """Program entry point."""
    if args["--version"]:
        from negar_gui.services import versions

        versions.show()
        sys.exit()

    global MAIN_WINDOW
    try:
        qdarktheme.enable_hi_dpi()
    except AttributeError:
        qdarktheme.setup_theme = lambda x, **kw: ()
    app = QApplication(sys.argv)
    app.setApplicationName("negar")  # X11 WM_CLASS
    app.setApplicationDisplayName("Negar")
    app.setDesktopFileName("negar")  # Wayland app_id -> negar.desktop
    use_bundled_font(app)
    qdarktheme.setup_theme("dark")
    MAIN_WINDOW = MyWindow()
    MAIN_WINDOW.show()
    # sys.exit(app.exec_())
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
