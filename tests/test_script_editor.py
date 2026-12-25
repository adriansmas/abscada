"""Script editor: find/replace bar, line shortcuts and errors shown on their line."""
import pytest
from PySide6.QtCore import Qt, QEvent
from PySide6.QtGui import QKeyEvent, QTextCursor
from PySide6.QtWidgets import QApplication
from abscada.python_editor import PythonCodeEditor, FindBar
from test_operational_ui import operational_studio  # noqa: F401
from test_operations import operational_project  # noqa: F401

CTRL = Qt.KeyboardModifier.ControlModifier
SHIFT = Qt.KeyboardModifier.ShiftModifier
NONE = Qt.KeyboardModifier.NoModifier


@pytest.fixture
def editor():
    QApplication.instance() or QApplication([])
    code = PythonCodeEditor(); bar = FindBar(code); code.setEnabled(True)
    code.resize(600, 400); code.show(); QApplication.processEvents()
    yield code
    code.close(); bar.close()


def key(widget, key, mods=NONE, text=''):
    QApplication.sendEvent(widget, QKeyEvent(QEvent.Type.KeyPress, key, mods, text))


def select_lines(code, first, last):
    doc = code.document(); cursor = code.textCursor()
    cursor.setPosition(doc.findBlockByNumber(first).position())
    end = doc.findBlockByNumber(last)
    cursor.setPosition(end.position() + end.length() - 1, QTextCursor.MoveMode.KeepAnchor)
    code.setTextCursor(cursor)


def test_find_counts_selects_and_wraps(editor):
    editor.setPlainText("x = ctx.read('A')\ny = CTX\nctx.write('B', x)\n")
    key(editor, Qt.Key.Key_F, CTRL)
    bar = editor.find_bar
    assert bar.isVisible() and not bar.replace_field.isVisible()
    bar.find_field.setText('ctx')
    assert len(editor.matches) == 3 and editor.textCursor().selectedText() == 'ctx'
    assert bar.count.text() == '1 de 3'
    bar.case.setChecked(True)
    assert len(editor.matches) == 2
    bar.next(); assert bar.count.text() == '2 de 2'
    bar.next(); assert bar.count.text() == '1 de 2'  # wraps to the start
    bar.previous(); assert bar.count.text() == '2 de 2'
    bar.find_field.setText('nada')
    assert editor.matches == [] and bar.count.text() == 'Sin resultados'
    key(bar.find_field, Qt.Key.Key_Escape)
    assert not bar.isVisible() and editor.matches == []


def test_whole_word_and_selection_fills_the_field(editor):
    editor.setPlainText("level = 1\nlevel_max = 2\nprint(level)\n")
    cursor = editor.textCursor(); cursor.setPosition(0); cursor.setPosition(5, QTextCursor.MoveMode.KeepAnchor)
    editor.setTextCursor(cursor)
    editor.find_bar.open()
    assert editor.find_bar.find_field.text() == 'level' and len(editor.matches) == 3
    editor.find_bar.words.setChecked(True)
    assert len(editor.matches) == 2


def test_replace_one_and_all_in_one_undo_step(editor):
    editor.setPlainText("a = 1\nb = a + a\n")
    key(editor, Qt.Key.Key_H, CTRL)
    bar = editor.find_bar
    assert bar.replace_field.isVisible()
    bar.words.setChecked(True); bar.find_field.setText('a'); bar.replace_field.setText('total')
    bar.replace()
    assert editor.toPlainText() == "total = 1\nb = a + a\n" and bar.count.text() == '1 de 2'
    assert bar.replace_all() == 2
    assert editor.toPlainText() == "total = 1\nb = total + total\n"
    editor.undo()
    assert editor.toPlainText() == "total = 1\nb = a + a\n"


def test_indent_unindent_comment_and_duplicate(editor):
    editor.setPlainText("if x:\n    a()\n\n    b()\nc()")
    select_lines(editor, 1, 3)
    key(editor, Qt.Key.Key_Tab)
    assert editor.toPlainText() == "if x:\n        a()\n\n        b()\nc()"
    key(editor, Qt.Key.Key_Backtab, SHIFT)
    key(editor, Qt.Key.Key_Backtab, SHIFT)
    assert editor.toPlainText() == "if x:\na()\n\nb()\nc()"
    editor.undo(); editor.undo(); editor.undo()
    select_lines(editor, 1, 3)
    key(editor, Qt.Key.Key_Slash, CTRL)
    assert editor.toPlainText() == "if x:\n    # a()\n\n    # b()\nc()"
    key(editor, Qt.Key.Key_7, CTRL | SHIFT)  # Ctrl+/ on a Spanish keyboard
    assert editor.toPlainText() == "if x:\n    a()\n\n    b()\nc()"
    editor.go_to_line(5)
    key(editor, Qt.Key.Key_D, CTRL)
    assert editor.toPlainText() == "if x:\n    a()\n\n    b()\nc()\nc()"
    assert editor.textCursor().blockNumber() == 5


def test_enter_keeps_and_adds_indentation(editor):
    editor.setPlainText("    if ok:")
    editor.moveCursor(QTextCursor.MoveOperation.End)
    key(editor, Qt.Key.Key_Return)
    editor.insertPlainText('x')
    assert editor.toPlainText() == "    if ok:\n        x"


def test_editor_shortcuts_win_over_the_window(editor):
    for k, mods in [(Qt.Key.Key_F, CTRL), (Qt.Key.Key_D, CTRL), (Qt.Key.Key_G, CTRL), (Qt.Key.Key_Slash, CTRL)]:
        override = QKeyEvent(QEvent.Type.ShortcutOverride, k, mods)
        QApplication.sendEvent(editor, override)
        assert override.isAccepted()


def test_check_opens_the_script_and_marks_the_line(operational_studio):
    w = operational_studio
    w.project.scripts = {'alpha': 'print(1)', 'beta': 'x = 1\nif x\n    pass\n'}
    editor = w.automation_editor; editor.refresh(); w.navigate('automation')
    assert editor.current == 'alpha'
    editor.check()
    assert editor.current == 'beta' and editor.code.toPlainText() == w.project.scripts['beta']
    assert editor.code.error_line == 2 and editor.code.textCursor().blockNumber() == 1
    assert 'beta' in editor.result.text() and '2' in editor.result.text()
    editor.code.insertPlainText(' ')  # editing clears the mark
    assert editor.code.error_line is None
