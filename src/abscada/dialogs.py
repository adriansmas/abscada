"""Release modal editor dialogs after callers have read their result fields."""
from PySide6.QtCore import QSize, Qt
from PySide6.QtWidgets import QDialog, QDialogButtonBox, QLabel, QLineEdit, QScrollArea
from .i18n import tr


def discard(widget):
    """Remove a widget from view now and delete it later. ``deleteLater`` alone waits for the
    event loop that called it: while a modal dialog prepared before ``exec()`` is open, the old
    widget would stay visible next to its replacement."""
    widget.hide()
    widget.setParent(None)
    widget.deleteLater()


class Scrolling(QScrollArea):
    """A long part of a dialog or a panel: whole if there is room and with a scroll bar if not. The
    buttons of a dialog stay out of it, always at hand. ``least``: its smallest height."""

    def __init__(self, content, least=120):
        super().__init__()
        self.least = least
        self.setWidgetResizable(True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setWidget(content)
        content.setAutoFillBackground(False)      # that of the dialog or the panel

    def minimumSizeHint(self):
        return QSize(self.widget().minimumSizeHint().width() + self.verticalScrollBar().sizeHint().width(), self.least)

    def sizeHint(self):
        hint = self.widget().sizeHint()
        if self.isVisible() and self.widget().hasHeightForWidth():     # its texts take more lines in less width
            hint.setHeight(self.widget().heightForWidth(self.viewport().width()))
        return hint.expandedTo(self.minimumSizeHint())

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if event.size().width() != event.oldSize().width():
            self.updateGeometry()


class EditorDialog(QDialog):
    validator = None
    validation_error = None

    def accept(self):
        focus = self.focusWidget()
        if focus is not None:
            focus.clearFocus()      # a cell or field still open puts its text where validator reads it
        try:
            if self.validator:
                self.validator()
        except (ValueError, TypeError, KeyError, OSError) as exc:
            self.show_reason(exc, getattr(exc, 'field', None) or focus or self.findChild(QLineEdit))
            return
        super().accept()

    def show_reason(self, exc, field=None):
        """Why what is written cannot be accepted, with the cursor in ``field``."""
        if self.validation_error is None:
            self.validation_error = QLabel(self)
            self.validation_error.setWordWrap(True)
            self.validation_error.setStyleSheet('color: #ad3030;')
            self.layout().addWidget(self.validation_error)
        self.validation_error.setText(str(exc))
        self.validation_error.show()        # now: the layout would show it later, once it has been measured
        if field:
            field.setFocus()
        self.fit()

    def fit(self):
        """Grow to what the content needs now, such as a long reason: a text of several lines does
        not count in the minimum size of a window, and would squeeze the fields."""
        layout = self.layout()
        layout.activate()
        needed = layout.totalMinimumHeightForWidth(self.width()) if layout.hasHeightForWidth() else 0
        if needed > self.height():
            self.resize(self.width(), min(needed, self.room().height()))

    def room(self):
        """What a window may take of its screen, without its frame."""
        return self.screen().availableSize() - QSize(16, 48)

    def showEvent(self, event):
        if not event.spontaneous():
            self.resize(self.size().boundedTo(self.room()))
        super().showEvent(event)

    def exec(self):
        for box in self.findChildren(QDialogButtonBox):
            for key, title in ((QDialogButtonBox.StandardButton.Cancel, tr('Cancelar')),
                               (QDialogButtonBox.StandardButton.Save, tr('Aceptar')),
                               (QDialogButtonBox.StandardButton.Ok, tr('Aceptar')),
                               (QDialogButtonBox.StandardButton.Close, tr('Cerrar'))):
                if box.button(key): box.button(key).setText(title)
        try:
            return super().exec()
        finally:
            # Unlike WA_DeleteOnClose, this leaves fields available immediately
            # after exec() while preventing parent-owned dialogs accumulating.
            self.deleteLater()
