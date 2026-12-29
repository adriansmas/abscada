"""Text typed in Studio that the project does not have yet.

Every editor of the main window that takes typed text registers a ``Draft``: which fields it
has and how their content is applied. The draft knows by comparison whether there is something
unconfirmed, and this module alone decides what happens to it:

- Enter confirms it, and says why if it cannot; leaving the field also confirms it, but a text
  that is not valid just stays there, marked, with its reason in the badge at the top;
- Esc discards it;
- before an action that uses or replaces the project (saving, starting the runtime, undoing,
  changing section, screen or project), ``Drafts.resolve`` confirms every draft. If one is
  refused, the action does not happen, the reason is shown and the text is still there;
- closing asks, as with any unsaved change.

Applying is always immediate, never postponed to a later event: what ``resolve`` returned is
the truth when the next line runs.

An editor may be reloaded while it has unconfirmed text (another change refreshes the view).
``Draft.reload`` keeps that text as long as the editor still shows the same thing.
"""
import shiboken6
from PySide6.QtCore import QEvent, QObject, Qt, Signal
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QAbstractSpinBox, QComboBox, QLineEdit, QStackedWidget, QStyledItemDelegate, QTabWidget
from .i18n import tr

PROJECT = "project"        # part of the project: confirmed before saving it
OPERATION = "operation"    # an order to the running process: only its own Enter sends it


def _line(widget):
    if isinstance(widget, QLineEdit):
        return widget
    return widget.lineEdit()   # a spin box or an editable list


def text_of(widget):
    return _line(widget).text()


def set_text(widget, text):
    if isinstance(widget, QComboBox):
        widget.setEditText(text)
    else:
        _line(widget).setText(text)


class Draft(QObject):
    """The unconfirmed text of one editor.

    ``apply`` puts the content of the fields in the project; it raises, with the reason, when it
    cannot. ``title`` says where the text is.
    """
    def __init__(self, drafts, title, apply, scope=PROJECT):
        super().__init__(drafts)
        self.drafts, self.title, self.apply, self.scope = drafts, title, apply, scope
        self.fields = {}          # key -> widget
        self.clean = {}           # key -> its text when it was last loaded or confirmed
        self.identity = None
        self.reason = ""          # why it could not be confirmed
        self.loading = self.confirming = False
        drafts.items.append(self)

    # --- fields ---------------------------------------------------------------------------------

    def watch(self, key, widget):
        """Enter, leaving and Esc in ``widget`` confirm or discard this draft."""
        if isinstance(widget, QAbstractSpinBox):
            widget.interpretText()      # its line is empty until it is shown: that would look typed
        self.fields[key], self.clean[key] = widget, text_of(widget)
        line = _line(widget)
        line.textChanged.connect(self._typed)
        line.returnPressed.connect(self.confirm_or_explain)
        (widget if isinstance(widget, QAbstractSpinBox) else line).editingFinished.connect(self.leave)
        if isinstance(widget, QComboBox):
            widget.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)     # Enter confirms: it does not add an option
            widget.activated.connect(self.confirm_or_explain)
        line.installEventFilter(self)
        if widget is not line:
            widget.installEventFilter(self)
        return widget

    def forget(self, *keys):
        """Fields about to be removed from the editor."""
        for key in keys:
            self.fields.pop(key, None); self.clean.pop(key, None)

    def _alive(self):
        return {key: widget for key, widget in self.fields.items() if shiboken6.isValid(widget)}

    def typed(self):
        """{field: text} of what is not confirmed."""
        return {key: text_of(widget) for key, widget in self._alive().items() if text_of(widget) != self.clean[key]}

    @property
    def pending(self):
        return bool(self.typed())

    def _typed(self, *args):
        if not self.loading:
            self.reason = ""
            self.drafts.refresh()

    # --- the three ways out ---------------------------------------------------------------------

    def confirm(self):
        """Apply now; raises if it cannot, and the text is kept."""
        for widget in self._alive().values():
            if isinstance(widget, QAbstractSpinBox):
                widget.interpretText()
        typed = self.typed()
        self.confirming = True
        try:
            self.apply()
        except Exception as exc:
            self._put(typed)
            self.reason = str(exc)
            raise
        finally:
            self.confirming = False
            self.drafts.refresh()
        self.settle()

    def settle(self):
        """What the fields show now is confirmed."""
        self.reason = ""
        self.clean = {key: text_of(widget) for key, widget in self._alive().items()}
        self.drafts.refresh()

    def discard(self):
        self._put(self.clean)
        self.settle()

    def leave(self):
        self.drafts.finish(self)

    def confirm_or_explain(self, *args):
        self.drafts.finish(self, explain=True)

    # --- reloading the editor ---------------------------------------------------------------------

    def _put(self, texts):
        self.loading = True
        for key, widget in self._alive().items():
            if key in texts and text_of(widget) != texts[key]:
                set_text(widget, texts[key])
        self.loading = False

    def reload(self, identity, load):
        """Fill the editor with ``load()``. ``identity`` says what it shows: with the same one,
        text not confirmed yet stays; with another there is nothing left to apply it to."""
        typed = {} if self.confirming else self.typed()
        if typed and identity != self.identity:
            self.drafts.dropped(self)
            typed = {}
        self.identity = identity
        outer, self.loading = self.loading, True
        try:
            load()
        finally:
            self.loading = outer
        self.clean = {key: text_of(widget) for key, widget in self._alive().items()}
        if not typed:
            self.reason = ""
        self._put(typed)
        if typed.keys() - self._alive().keys():
            self.drafts.dropped(self)       # its field is not there any more
        self.drafts.refresh()

    def close(self):
        """The editor stops showing anything."""
        if self.identity is not None or self.pending:
            self.reload(None, lambda: self._put(self.clean))

    def focus(self):
        """Bring the user to the text."""
        pending = self.typed()
        widget = next((self.fields[key] for key in self.fields if key in pending), None)
        if widget is None:
            return
        parent = widget.parentWidget()
        while parent is not None:
            if isinstance(parent, (QStackedWidget, QTabWidget)):
                page = next((parent.widget(i) for i in range(parent.count()) if parent.widget(i).isAncestorOf(widget)), None)
                if page is not None:
                    parent.setCurrentWidget(page)
            parent = parent.parentWidget()
        widget.setFocus()

    def eventFilter(self, watched, event):
        if event.type() in (QEvent.Type.KeyPress, QEvent.Type.ShortcutOverride) and event.key() == Qt.Key.Key_Escape and self.pending:
            if event.type() == QEvent.Type.KeyPress:
                self.discard()
            event.accept()
            return True
        return False


class Drafts(QObject):
    changed = Signal()
    lost = Signal(str)      # an editor went away with unconfirmed text: its title

    def __init__(self, parent, explain):
        super().__init__(parent)
        self.items = []
        self.explain = explain      # shows an error to the user
        self.busy = False

    def refresh(self):
        self.changed.emit()

    def dropped(self, draft):
        draft.reason = ""
        self.lost.emit(draft.title)

    def pending(self, scope=None):
        return [draft for draft in self.items if (scope is None or draft.scope == scope) and draft.pending]

    def finish(self, draft, explain=False, force=False):
        """Confirm one draft. True if nothing of it is left unconfirmed. ``force``: the editor
        also has something to apply that is not text (a list, a box)."""
        if self.busy or draft.loading or draft.confirming:
            return False
        if not draft.pending and not force:
            return True
        self.busy = True
        try:
            draft.confirm()
            return True
        except Exception as exc:
            if explain:
                self.explain(exc)
            return False
        finally:
            self.busy = False

    def resolve(self):
        """Confirm every draft of the project before an action that needs it whole. False if one
        was refused: the user has been told and taken to it, and the action must not go on."""
        if self.busy:
            return True      # the action is part of confirming one
        method = QGuiApplication.inputMethod()
        if method is not None:
            method.commit()   # a letter being composed is also text on the screen
        for draft in self.pending(PROJECT):
            if draft.pending and not self.finish(draft, explain=True):
                draft.focus()
                return False
        return True

    def confirm_all(self):
        """As ``resolve``, but orders to the process are refused too: nothing is left behind."""
        if not self.resolve():
            return False
        for draft in self.pending(OPERATION):
            self.explain(tr("{title}: no se ha enviado. Pulsa Intro en ese campo para enviarlo o Esc para descartarlo.", title=draft.title))
            draft.focus()
            return False
        return True

    def discard(self):
        for draft in self.pending():
            draft.discard()


class CellDraft(QStyledItemDelegate):
    """The cells of a table as one draft: the cell being typed. Its editor stays open, with the
    text, until the text is confirmed or discarded. The draft applies ``text`` to ``cell``; the
    table shows the result when its owner reloads it."""
    def __init__(self, table, draft):
        super().__init__(table)
        self.table, self.draft = table, draft
        self.editor = self.cell = None
        table.setItemDelegate(self)

    @property
    def text(self):
        return self.editor.text()

    def createEditor(self, parent, option, index):
        self.editor, self.cell = QLineEdit(parent), (index.row(), index.column())
        self.editor.setFrame(False)
        self.editor.setText(index.data())       # setEditorData does the same once it is open
        self.draft.watch("cell", self.editor)
        return self.editor

    def setModelData(self, editor, model, index):
        pass        # the draft applies it

    def destroyEditor(self, editor, index):
        if editor is self.editor:
            self.draft.forget("cell")
            self.editor = self.cell = None
            self.draft.drafts.refresh()
        super().destroyEditor(editor, index)

    def close(self):
        if self.editor is not None and shiboken6.isValid(self.editor):
            self.closeEditor.emit(self.editor)

    def eventFilter(self, editor, event):
        """Enter, Tab and leaving close the cell only if nothing is left unconfirmed in it."""
        if editor is not self.editor:
            return False
        kind = event.type()
        if kind == QEvent.Type.KeyPress and event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Tab, Qt.Key.Key_Backtab):
            if self.draft.drafts.finish(self.draft, explain=True):
                self.close()
                self.table.setFocus()
            return True
        if kind == QEvent.Type.KeyPress and event.key() == Qt.Key.Key_Escape:
            self.draft.discard()
            self.close()
            self.table.setFocus()
            return True
        if kind == QEvent.Type.FocusOut and event.reason() not in (Qt.FocusReason.ActiveWindowFocusReason, Qt.FocusReason.PopupFocusReason):
            if self.draft.drafts.finish(self.draft):
                self.close()
        return False


class NameEntry(QLineEdit):
    """The last line of a list: typing a name there creates something.

    ``make(name)`` raises when it cannot; ``abandoned`` runs when the field is left empty."""
    def __init__(self, drafts, title, make, abandoned=None):
        super().__init__()
        self.make, self.abandoned = make, abandoned
        self.moving = False      # its list is putting it in another row: that is not leaving it
        self.draft = Draft(drafts, title, self._apply)
        self.draft.watch("name", self)

    def _apply(self):
        name = self.text().strip()
        if name:
            self.make(name)
        self.clear()

    def focusOutEvent(self, event):
        super().focusOutEvent(event)
        if self.moving:
            return
        if self.abandoned and not self.text() and event.reason() not in (Qt.FocusReason.ActiveWindowFocusReason, Qt.FocusReason.PopupFocusReason):
            self.abandoned()
