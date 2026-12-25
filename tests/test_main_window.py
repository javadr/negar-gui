"""The main window, opened offscreen: nothing here touches the real settings, clipboard, keyboard or network."""

import os
import sys

import pytest

os.environ["QT_QPA_PLATFORM"] = "offscreen"

from PyQt6.QtCore import Qt
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication

TEXT, EDITED = "سلام ' نگار '", "سلام «نگار»"


@pytest.fixture
def clipboard():
    return []


@pytest.fixture
def window(monkeypatch, tmp_path, clipboard):
    monkeypatch.setattr(sys, "argv", ["negar-gui"])  # main.py parses the command line on import
    import negar_gui.main as m

    async def no_update_check(self):
        pass

    app = QApplication.instance() or QApplication(sys.argv)
    monkeypatch.setattr(m, "SETTING_FILE", tmp_path / "settings.toml")
    monkeypatch.setattr(m, "pyclipcopy", clipboard.append)
    monkeypatch.setattr(m.keyboard_layout, "switch_to_persian", lambda: None)
    monkeypatch.setattr(m.MyWindow, "updateCheck", no_update_check)
    monkeypatch.setattr(m.MyWindow, "_settings", {})
    w = m.MyWindow()
    monkeypatch.setattr(m, "MAIN_WINDOW", w, raising=False)
    w.show()
    w.activateWindow()
    app.processEvents()
    yield w
    w.hide()
    w.deleteLater()


def test_one_edit_per_change_and_none_when_real_time_edit_is_off(window, monkeypatch):
    window.autoedit_chkbox.setChecked(True)
    for _ in range(4):
        window.comparative_output_chkbox.toggle()
    window.input_editor.setPlainText(TEXT)
    assert window.output_editor.toPlainText() == EDITED
    calls = []
    show = window._show_output
    monkeypatch.setattr(window, "_show_output", lambda text: (calls.append(text), show(text)))
    QTest.keyClicks(window.input_editor, "a")
    assert len(calls) == 1
    window.autoedit_chkbox.setChecked(False)
    calls.clear()
    QTest.keyClicks(window.input_editor, "b")
    assert calls == []


def test_closing_copies_the_result_but_never_an_empty_text(window, clipboard):
    window.close()
    assert clipboard == []
    window.show()
    window.input_editor.setPlainText(TEXT)
    window.edit_text()
    window.close()
    assert clipboard == [EDITED]


def test_language_survives_reopening_before_settings_are_saved(window):
    window.actionPersian.trigger()
    window.hide()
    window.show()
    assert window.settings["settings"]["language"] == "Persian"
    assert window.layoutDirection() == Qt.LayoutDirection.RightToLeft


def test_a_timed_message_does_not_clear_the_next_one(window):
    window._statusBar("Copied", 50)
    window._statusBar("Running")
    QTest.qWait(150)
    assert window._status_label.text() == "Running"
    window._statusBar("Copied", 50)
    QTest.qWait(150)
    assert window._status_label.text() == ""


@pytest.mark.parametrize("real_time", [True, False])
def test_reset_can_be_undone(window, real_time):
    window.autoedit_chkbox.setChecked(real_time)
    window.input_editor.setPlainText(TEXT)
    window.edit_text()
    window.reset_btn.click()
    assert window.input_editor.toPlainText() == ""
    assert window.copy_slot() == ""
    window.input_editor.undo()
    assert window.input_editor.toPlainText() == TEXT
