"""Scope runtime UI translations without changing the language of Studio."""
from functools import wraps
import inspect
import shiboken6
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QAbstractButton, QComboBox, QLabel, QLineEdit, QSpinBox, QTabBar, QWidget
from .i18n import using_language, load_catalog, tr, language
from .project_languages import default_language

SOURCE_ROLE = int(Qt.ItemDataRole.UserRole) + 101
# Fixed texts of the controls, as Qt properties. What is written later does not come from here.
CAPTIONS = ((QWidget, "toolTip"), (QWidget, "windowTitle"), (QLabel, "text"), (QAbstractButton, "text"),
            (QLineEdit, "placeholderText"), (QSpinBox, "prefix"))


def _captions(widget):
    everything = [widget, *widget.findChildren(QWidget)]
    for kind, name in CAPTIONS:
        for child in everything:
            if isinstance(child, kind):
                yield child, name


def chrome_sources(widget, code):
    catalog = load_catalog(code)
    reverse = {v: k for k, v in catalog.items()}
    # Imported captions may already have been translated in Studio.
    reverse.update({v: k for k, v in load_catalog(language()).items()})
    known = set(load_catalog('en'))
    def source(text):
        original = reverse.get(text, text)
        return original if original in known else None
    for child, name in _captions(widget):
        original = source(child.property(name))
        if original:
            child.setProperty('runtimeSource_' + name, original)
    for child in widget.findChildren(QComboBox):
        for index in range(child.count()):
            original = source(child.itemText(index))
            if original:
                child.setItemData(index, original, SOURCE_ROLE)
    for bar in widget.findChildren(QTabBar):
        for index in range(bar.count()):
            bar.setTabData(index, source(bar.tabText(index)))


def translate_chrome(widget):
    for child, name in _captions(widget):
        source = child.property('runtimeSource_' + name)
        if source:
            child.setProperty(name, tr(source))
    for child in widget.findChildren(QComboBox):
        for index in range(child.count()):
            source = child.itemData(index, SOURCE_ROLE)
            if source:
                child.setItemText(index, tr(source))
    for bar in widget.findChildren(QTabBar):
        for index in range(bar.count()):
            if bar.tabData(index):
                bar.setTabText(index, tr(bar.tabData(index)))


def runtime_ui(cls):
    """All authored Qt callbacks use their shared Runtime's language."""
    def wrap(method):
        signature = inspect.signature(method)
        @wraps(method)
        def callback(self, *args, **kwargs):
            runtime = getattr(self, 'runtime', None)
            if runtime is None and method.__name__ == '__init__':
                bound = signature.bind(self, *args, **kwargs).arguments
                runtime = bound.get('runtime') or getattr(bound.get('owner'), 'runtime', None)
                project = bound.get('project') or getattr(runtime, 'project', None)
                example = bound.get('example')
            else:
                project = getattr(self, 'project', None) or getattr(runtime, 'project', None)
                example = getattr(self, 'example', None)
            code = getattr(runtime, 'language', None) or example or (default_language(project) if project else language())
            with using_language(code):
                if method.__name__ != '__init__' and getattr(self, '_chrome_language', code) != code and shiboken6.isValid(self):
                    self._chrome_language = code
                    translate_chrome(self)
                result = method(self, *args, **kwargs)
                if method.__name__ == '__init__':
                    code = getattr(getattr(self, 'runtime', None), 'language', None) or code
                    chrome_sources(self, code)
                    self._chrome_language = code
                    with using_language(code):
                        translate_chrome(self)
                return result
        return callback
    for name, member in list(vars(cls).items()):
        if inspect.isfunction(member):
            setattr(cls, name, wrap(member))
    return cls
