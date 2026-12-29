"""A row of controls that gives up room in a chosen order when the window is narrow."""
from PySide6.QtCore import QCoreApplication, QEvent
from PySide6.QtWidgets import QSizePolicy, QWidget


class FlexibleBar(QWidget):
    """Holds a horizontal layout. It never forces the window to be wider: what does not fit is
    shortened (``shorten``) or, if it can be done from a menu as well, hidden."""

    def __init__(self, layout):
        super().__init__()
        self.steps = []           # (widget, short text or None), the first to give up room first
        self.full = {}            # widget -> its text when there is room
        self.setLayout(layout)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)

    def shorten(self, widget, short=None):
        """``short``: the text to use without room; None hides the widget, which nobody else may do.
        The whole text of a shortened widget has to be in its tool tip or in its menu."""
        self.steps.append((widget, short))
        if short is not None:
            self.full[widget] = widget.text()

    def event(self, event):
        result = super().event(event)
        if event.type() in (QEvent.Type.Resize, QEvent.Type.LayoutRequest, QEvent.Type.Show):
            self.settle()
        return result

    def settle(self):
        for widget, short in self.steps:
            if short is None:
                widget.show()
            else:
                if widget.text() != short:
                    self.full[widget] = widget.text()      # set since the last time
                widget.setText(self.full[widget])
        for widget, short in self.steps:
            if self.needed() <= self.width():
                break
            if widget.isHidden():
                continue
            if short is None:
                widget.hide()
            else:
                widget.setText(short)
        self.needed()
        # What was just changed asks for another round, which would give the same.
        QCoreApplication.removePostedEvents(self, QEvent.Type.LayoutRequest)

    def needed(self):
        self.layout().invalidate()
        self.layout().activate()
        return self.layout().sizeHint().width()
