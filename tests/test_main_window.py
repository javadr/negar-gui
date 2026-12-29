"""The main window, opened offscreen: nothing here touches the real settings, clipboard, keyboard or network."""

import os
import sys
from collections import Counter
from threading import Thread
from types import SimpleNamespace

import pytest

os.environ["QT_QPA_PLATFORM"] = "offscreen"

from PyQt6.QtCore import Qt
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication

TEXT, EDITED = "سلام ' نگار '", "سلام «نگار»"


@pytest.fixture
def clipboard():
    return []


@pytest.fixture(scope="module")
def app():
    """One app for all tests: a new one would take the font left by the last test for the system font."""
    return QApplication.instance() or QApplication(sys.argv[:1])


@pytest.fixture
def window(monkeypatch, tmp_path, clipboard, app):
    monkeypatch.setattr(sys, "argv", ["negar-gui"])  # main.py parses the command line on import
    import negar_gui.main as m

    def offline(*args, **kwargs):
        raise m.requests.ConnectionError

    monkeypatch.setattr(m, "SETTING_FILE", tmp_path / "settings.toml")
    monkeypatch.setattr(m, "pyclipcopy", clipboard.append)
    monkeypatch.setattr(m.keyboard_layout, "switch_to_persian", lambda: None)
    monkeypatch.setattr(m.requests, "get", offline)  # the update check starts with the window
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


@pytest.mark.parametrize(("latest", "announced"), [("99.10.0", True), ("0.10.0", False)])
def test_update_check_reads_two_digit_versions_and_reports_through_the_gui_thread(
    window, monkeypatch, latest, announced
):
    import negar_gui.main as m

    page = SimpleNamespace(text=f'__version__ = "{latest}"\n')
    monkeypatch.setattr(m.requests, "get", lambda *args, **kwargs: page)
    check = Thread(target=window.updateCheck)
    check.start()
    check.join()
    assert window._status_label.text() == ""  # the thread itself must not touch the window
    QApplication.processEvents()
    assert ("negar-gui" in window._status_label.text()) == announced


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


def test_the_bundled_font_reaches_the_editors(window):
    import negar_gui.main as m

    app = QApplication.instance()
    before = app.font()
    try:
        m.use_bundled_font(app)
        editor = m.MyWindow().input_editor
        assert m.QtGui.QFontInfo(editor.font()).family() == "Ghalatyab Notes"
    finally:
        app.setFont(before)


def test_every_line_has_room_for_the_suggestions_without_extra_undo_steps(window):
    import negar_gui.main as m

    def spaced(editor):
        doc = editor.document()
        return all(
            doc.findBlockByNumber(i).blockFormat().lineHeight() == m.LINE_HEIGHT for i in range(doc.blockCount())
        )

    editor = window.input_editor
    editor.setPlainText("یک\nدو")
    assert spaced(editor) and spaced(window.output_editor)
    assert not editor.document().isUndoAvailable()
    QTest.keyClicks(editor, "a")
    QTest.keyClick(editor, Qt.Key.Key_Return)
    assert spaced(editor)
    while editor.document().isUndoAvailable():
        editor.undo()
    assert editor.toPlainText() == "یک\nدو" and spaced(editor)


def test_vowels_and_latin_change_the_editors_font_and_spacing_alone_and_together(window):
    import negar_gui.main as m

    app = QApplication.instance()
    before = app.font()
    editors = window.input_editor, window.output_editor
    system = m.QtGui.QFontInfo(app.property("system-font")).family()

    def look():
        families = {m.QtGui.QFontInfo(e.font()).family() for e in editors}
        heights = {e.document().begin().blockFormat().lineHeight() for e in editors}
        assert len(families) == len(heights) == 1
        return families.pop(), heights.pop()

    try:
        window.input_editor.setPlainText(TEXT)
        window.actionShow_Vowels.trigger()
        assert look() == ("Zir o Zebar", m.LINE_HEIGHT)
        window.autoedit_chkbox.setChecked(True)
        window.input_editor.clear()
        window.input_editor.setPlainText(TEXT)
        assert window.copy_slot() == EDITED  # edited at once; only the output's font waits for a pause
        QTest.qWait(600)
        assert look() == ("Zir o Zebar", m.LINE_HEIGHT)
        window.input_editor.setPlainText(TEXT)
        assert not window.actionMark_Misspellings.isChecked()
        assert {m.QtGui.QFontInfo(w.font()).family() for w in (window.menubar, window.edit_btn)} == {system}
        window.actionShow_Latin.trigger()
        assert look() == ("Zir o Zebar Combo", m.LATIN_LINE_HEIGHT)  # both at once
        window.actionMark_Misspellings.trigger()
        assert look() == ("Ghalatyab Notes", m.LINE_HEIGHT)
        assert not window.actionShow_Vowels.isChecked() and not window.actionShow_Latin.isChecked()
        window.actionShow_Latin.trigger()
        assert look() == ("Zir o Zebar Latin", m.LATIN_LINE_HEIGHT)
        window.actionShow_Vowels.trigger()
        assert window.input_editor.toPlainText() == TEXT
        window._MyWindow__save_settings()
        window.actionShow_Vowels.trigger()
        window.actionShow_Latin.trigger()
        assert look() == (system, 0)
        window.hide()
        window.show()  # settings are read again
        assert window.actionShow_Vowels.isChecked() and window.actionShow_Latin.isChecked()
        assert look() == ("Zir o Zebar Combo", m.LATIN_LINE_HEIGHT)
    finally:
        app.setFont(before)


def test_the_joined_font_draws_the_glyphs_of_both(window):
    """Upstream's fonts are downloaded anew for every build, so this also notices when they can no longer be joined."""
    import negar_gui.main as m

    vowels, latin = "ZirOZebar-Regular.ttf", "ZirOZebarLatin-Regular.ttf"

    def glyphs(*files):
        layout = m.QtGui.QTextLayout(
            "کتاب خوب را خواندم. او بازی کند و کرم را دید.", m.QtGui.QFont(m.bundled_family(*files))
        )
        layout.beginLayout()
        layout.createLine()
        layout.endLayout()
        return Counter(g for run in layout.glyphRuns() for g in run.glyphIndexes())

    plain = glyphs(vowels) & glyphs(latin)  # the letters
    assert glyphs(vowels) - plain and glyphs(latin) - plain
    assert glyphs(vowels, latin) == glyphs(vowels) | glyphs(latin)


def test_turning_the_marks_off_restores_the_system_font_and_is_remembered(window):
    import negar_gui.main as m

    app = QApplication.instance()
    before = app.font()
    editor = window.input_editor

    def family(widget):
        return m.QtGui.QFontInfo(widget.font()).family()

    def line_height():
        return editor.document().begin().blockFormat().lineHeight()

    try:
        m.use_bundled_font(app)
        window._apply_font_size()
        editor.setPlainText(TEXT)
        assert (family(editor), line_height()) == ("Ghalatyab Notes", m.LINE_HEIGHT)
        window.actionMark_Misspellings.trigger()
        assert family(editor) == family(window.menubar) == m.QtGui.QFontInfo(app.property("system-font")).family()
        assert line_height() == 0 and editor.toPlainText() == TEXT
        window._MyWindow__save_settings()
        assert window.settings["settings"]["mark-misspellings"] is False
        window.actionMark_Misspellings.trigger()
        assert (family(editor), line_height()) == ("Ghalatyab Notes", m.LINE_HEIGHT)
        window.hide()
        window.show()  # settings are read again
        assert not window.actionMark_Misspellings.isChecked()
        assert family(editor) != "Ghalatyab Notes"
    finally:
        app.setFont(before)
