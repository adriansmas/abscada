"""Python editor for project scripts: line numbers, highlighting, editing shortcuts and a find/replace bar.

Shortcuts (only while the editor has the focus):
    Ctrl+F / Ctrl+H    find / find and replace         F3 / Shift+F3   next / previous match
    Tab / Shift+Tab    indent / unindent the lines      Ctrl+/          comment or uncomment the lines
    Ctrl+D             duplicate the line or lines      Ctrl+G          go to a line
"""
import keyword
import re
from PySide6.QtGui import (QSyntaxHighlighter, QTextCharFormat, QColor, QFont, QPainter, QTextCursor,
    QTextDocument, QTextFormat, QKeySequence)
from PySide6.QtCore import Qt, QRect, QEvent, QRegularExpression
from PySide6.QtWidgets import (QPlainTextEdit, QWidget, QTextEdit, QHBoxLayout, QLineEdit, QToolButton,
    QCheckBox, QLabel, QGridLayout, QInputDialog)
from .i18n import tr

INDENT = '    '
MAX_HIGHLIGHTS = 2000
CURRENT_LINE = QColor('#f2f6fb')
MATCH = QColor('#fde9a6')
ERROR_LINE = QColor('#fbd9d6')


class LineNumbers(QWidget):
    def __init__(self, editor):
        super().__init__(editor); self.editor=editor

    def paintEvent(self,event):
        editor=self.editor; painter=QPainter(self)
        painter.fillRect(event.rect(),QColor('#f4f7fa'))
        block=editor.firstVisibleBlock()
        top=int(editor.blockBoundingGeometry(block).translated(editor.contentOffset()).top())
        while block.isValid() and top<=event.rect().bottom():
            height=int(editor.blockBoundingRect(block).height())
            if block.isVisible():
                number=block.blockNumber()+1
                painter.setPen(QColor('#c0392b') if number==editor.error_line else QColor('#8492a4'))
                painter.drawText(0,top,self.width()-8,editor.fontMetrics().height(),Qt.AlignmentFlag.AlignRight,str(number))
            top+=height;block=block.next()


class PythonCodeEditor(QPlainTextEdit):
    def __init__(self):
        super().__init__();self.numbers=LineNumbers(self)
        self.find_bar=None; self.matches=[]; self.error_line=None
        self.blockCountChanged.connect(self.update_margin)
        self.updateRequest.connect(lambda *args:self.numbers.update())
        self.cursorPositionChanged.connect(self.refresh_selections)
        self.textChanged.connect(self.clear_error)
        self.setStyleSheet('QPlainTextEdit { font-family: Consolas; font-size: 14px; }')
        self.update_margin(); self.refresh_selections()

    def update_margin(self,*args):
        self.gutter_width=18+self.fontMetrics().horizontalAdvance('9')*max(3,len(str(self.blockCount())))
        self.setViewportMargins(self.gutter_width,0,0,0)

    def resizeEvent(self,event):
        super().resizeEvent(event)
        rect=self.contentsRect();self.numbers.setGeometry(QRect(rect.left(),rect.top(),self.gutter_width,rect.height()))

    # Highlights: the current line, the matches of the find bar and the line of the last error.
    def refresh_selections(self):
        selections=[]
        def line(block_cursor,color):
            selection=QTextEdit.ExtraSelection(); selection.format.setBackground(color)
            selection.format.setProperty(QTextFormat.Property.FullWidthSelection,True)
            selection.cursor=block_cursor; selection.cursor.clearSelection(); selections.append(selection)
        if self.isEnabled(): line(self.textCursor(),CURRENT_LINE)
        if self.error_line:
            block=self.document().findBlockByNumber(self.error_line-1)
            if block.isValid(): line(QTextCursor(block),ERROR_LINE)
        for match in self.matches:
            selection=QTextEdit.ExtraSelection(); selection.format.setBackground(MATCH)
            selection.cursor=match; selections.append(selection)
        self.setExtraSelections(selections)

    def set_matches(self,matches):
        self.matches=matches; self.refresh_selections()

    def mark_error(self,line):
        """Mark a line as the place of an error and put the cursor there."""
        self.error_line=None; self.go_to_line(line); self.error_line=line
        self.refresh_selections(); self.numbers.update()

    def clear_error(self):
        if self.error_line:
            self.error_line=None; self.refresh_selections(); self.numbers.update()

    def go_to_line(self,line):
        block=self.document().findBlockByNumber(max(1,min(line,self.blockCount()))-1)
        cursor=QTextCursor(block)
        cursor.movePosition(QTextCursor.MoveOperation.StartOfBlock)
        self.setTextCursor(cursor); self.centerCursor(); self.setFocus()

    def ask_line(self):
        line,ok=QInputDialog.getInt(self,tr('Ir a la línea'),tr('Línea (1 a {count}):',count=self.blockCount()),
                                    self.textCursor().blockNumber()+1,1,self.blockCount())
        if ok: self.go_to_line(line)

    # Line operations work on every line the selection touches, as one undo step.
    def selected_blocks(self):
        cursor=self.textCursor(); doc=self.document()
        first=doc.findBlock(cursor.selectionStart()); last=doc.findBlock(cursor.selectionEnd())
        if cursor.hasSelection() and last!=first and cursor.selectionEnd()==last.position(): last=last.previous()
        blocks=[first]
        while blocks[-1]!=last: blocks.append(blocks[-1].next())
        return blocks

    def edit_lines(self,change):
        """Replace the text of the selected lines with change(lines) and select the result."""
        blocks=self.selected_blocks(); cursor=self.textCursor()
        cursor.beginEditBlock()
        cursor.setPosition(blocks[0].position())
        cursor.setPosition(blocks[-1].position()+blocks[-1].length()-1,QTextCursor.MoveMode.KeepAnchor)
        start=cursor.selectionStart(); text='\n'.join(change([block.text() for block in blocks]))
        cursor.insertText(text); cursor.endEditBlock()
        if len(blocks)>1 or self.textCursor().hasSelection():
            cursor.setPosition(start); cursor.setPosition(start+len(text),QTextCursor.MoveMode.KeepAnchor)
        self.setTextCursor(cursor)

    def indent(self):
        self.edit_lines(lambda lines:[INDENT+line if line.strip() else line for line in lines])

    def unindent(self):
        def strip(line):
            if line.startswith('\t'): return line[1:]
            return line[min(len(INDENT),len(line)-len(line.lstrip(' '))):]
        self.edit_lines(lambda lines:[strip(line) for line in lines])

    def toggle_comment(self):
        def change(lines):
            code=[line for line in lines if line.strip()]
            if not code: return lines
            if all(line.lstrip().startswith('#') for line in code):
                return [re.sub(r'^(\s*)# ?',r'\1',line,count=1) for line in lines]
            column=min(len(line)-len(line.lstrip()) for line in code)
            return [line[:column]+'# '+line[column:] if line.strip() else line for line in lines]
        self.edit_lines(change)

    def duplicate_lines(self):
        blocks=self.selected_blocks(); cursor=self.textCursor()
        text='\n'.join(block.text() for block in blocks)
        cursor.beginEditBlock()
        cursor.setPosition(blocks[-1].position()+blocks[-1].length()-1)
        cursor.insertText('\n'+text); cursor.endEditBlock()
        cursor.setPosition(cursor.position()-len(text)); self.setTextCursor(cursor)

    def shortcut(self,event):
        """The editor's own command for a key press, or None."""
        key,mods=event.key(),event.modifiers()
        ctrl=Qt.KeyboardModifier.ControlModifier; shift=Qt.KeyboardModifier.ShiftModifier
        other=mods & ~(ctrl|shift|Qt.KeyboardModifier.KeypadModifier)
        if other: return None
        bar=self.find_bar
        if mods & ctrl:
            # Ctrl+/ is Ctrl+Shift+7 on a Spanish keyboard.
            if key in (Qt.Key.Key_Slash,Qt.Key.Key_division) or (key==Qt.Key.Key_7 and mods & shift): return self.toggle_comment
            if mods & shift: return None
            if bar and key==Qt.Key.Key_F: return lambda:bar.open(replace=False)
            if bar and key==Qt.Key.Key_H: return lambda:bar.open(replace=True)
            if key==Qt.Key.Key_D: return self.duplicate_lines
            if key==Qt.Key.Key_G: return self.ask_line
            return None
        if bar and key==Qt.Key.Key_F3: return bar.previous if mods & shift else bar.next
        if bar and key==Qt.Key.Key_Escape and not mods and bar.isVisible(): return bar.close_bar
        if key==Qt.Key.Key_Backtab: return self.unindent
        if key==Qt.Key.Key_Tab and not mods and self.textCursor().hasSelection(): return self.indent
        return None

    def event(self,event):
        # The editor's shortcuts win over the window's while it has the focus.
        if event.type()==QEvent.Type.ShortcutOverride and self.shortcut(event):
            event.accept(); return True
        return super().event(event)

    def keyPressEvent(self,event):
        command=self.shortcut(event)
        if command: command(); return
        if event.key() in (Qt.Key.Key_Return,Qt.Key.Key_Enter) and not event.modifiers():
            text=self.textCursor().block().text()[:self.textCursor().positionInBlock()]
            indent=text[:len(text)-len(text.lstrip())]
            if text.rstrip().endswith(':'):indent+=INDENT
            self.insertPlainText('\n'+indent);return
        if event.key()==Qt.Key.Key_Tab and not event.modifiers():
            self.insertPlainText(INDENT);return
        super().keyPressEvent(event)

    def contextMenuEvent(self,event):
        menu=self.createStandardContextMenu(); menu.addSeparator()
        entries=[(tr('Comentar / descomentar'),self.toggle_comment,'Ctrl+/'),(tr('Duplicar línea'),self.duplicate_lines,'Ctrl+D'),
                 (tr('Ir a la línea…'),self.ask_line,'Ctrl+G')]
        if self.find_bar:
            entries=[(tr('Buscar…'),lambda:self.find_bar.open(replace=False),'Ctrl+F'),
                     (tr('Reemplazar…'),lambda:self.find_bar.open(replace=True),'Ctrl+H')]+entries
        for text,callback,keys in entries:
            action=menu.addAction(text,callback); action.setShortcut(QKeySequence(keys))
            action.setEnabled(self.isEnabled())
        menu.exec(event.globalPos())


class FindBar(QWidget):
    """Find and replace bar of a code editor: every match is highlighted, the current one selected."""

    def __init__(self,editor):
        super().__init__(); self.editor=editor; editor.find_bar=self
        self.setObjectName('findBar')
        grid=QGridLayout(self); grid.setContentsMargins(0,2,0,2); grid.setHorizontalSpacing(4); grid.setVerticalSpacing(2)
        self.find_field=QLineEdit(); self.find_field.setPlaceholderText(tr('Buscar'))
        self.replace_field=QLineEdit(); self.replace_field.setPlaceholderText(tr('Reemplazar por'))
        self.case=QCheckBox(tr('Mayúsculas')); self.case.setToolTip(tr('Distinguir mayúsculas y minúsculas'))
        self.words=QCheckBox(tr('Palabra completa'))
        self.count=QLabel(); self.count.setObjectName('muted'); self.count.setMinimumWidth(90)
        def button(text,tip,callback):
            b=QToolButton(); b.setText(text); b.setToolTip(tip); b.clicked.connect(callback); return b
        self.previous_button=button('↑',tr('Anterior (Mayús+F3)'),self.previous)
        self.next_button=button('↓',tr('Siguiente (F3)'),self.next)
        close=button('✕',tr('Cerrar (Esc)'),self.close_bar)
        self.replace_button=button(tr('Reemplazar'),tr('Reemplazar esta coincidencia y pasar a la siguiente'),self.replace)
        self.replace_all_button=button(tr('Reemplazar todo'),tr('Reemplazar todas las coincidencias del script'),self.replace_all)
        row=QHBoxLayout(); row.setSpacing(4)
        for w in (self.previous_button,self.next_button,self.count,self.case,self.words): row.addWidget(w)
        row.addStretch(); row.addWidget(close)
        grid.addWidget(self.find_field,0,0); grid.addLayout(row,0,1)
        self.replace_row=QHBoxLayout(); self.replace_row.setSpacing(4)
        self.replace_row.addWidget(self.replace_button); self.replace_row.addWidget(self.replace_all_button); self.replace_row.addStretch()
        grid.addWidget(self.replace_field,1,0); grid.addLayout(self.replace_row,1,1)
        grid.setColumnStretch(0,2); grid.setColumnStretch(1,3)
        self.find_field.textChanged.connect(lambda:self.search(from_start=True))
        self.case.toggled.connect(lambda:self.search(from_start=True))
        self.words.toggled.connect(lambda:self.search(from_start=True))
        editor.textChanged.connect(lambda:self.isVisible() and self.update_matches())
        for field in (self.find_field,self.replace_field): field.installEventFilter(self)
        self.set_replace_visible(False); self.hide()

    def set_replace_visible(self,visible):
        self.replace_field.setVisible(visible)
        for w in (self.replace_button,self.replace_all_button): w.setVisible(visible)

    def open(self,replace=False):
        cursor=self.editor.textCursor()
        if cursor.hasSelection() and ' ' not in cursor.selectedText():
            self.find_field.blockSignals(True); self.find_field.setText(cursor.selectedText()); self.find_field.blockSignals(False)
        self.set_replace_visible(replace); self.show()
        self.find_field.setFocus(); self.find_field.selectAll()
        self.update_matches()

    def close_bar(self):
        self.hide(); self.editor.set_matches([]); self.editor.setFocus()

    def eventFilter(self,watched,event):
        if event.type()==QEvent.Type.KeyPress:
            key,mods=event.key(),event.modifiers()
            if key==Qt.Key.Key_Escape: self.close_bar(); return True
            if key==Qt.Key.Key_F3: (self.previous if mods & Qt.KeyboardModifier.ShiftModifier else self.next)(); return True
            if key in (Qt.Key.Key_Return,Qt.Key.Key_Enter):
                if watched is self.replace_field: self.replace()
                elif mods & Qt.KeyboardModifier.ShiftModifier: self.previous()
                else: self.next()
                return True
        return super().eventFilter(watched,event)

    def flags(self,backward=False):
        # With an expression Qt still searches without case unless told to keep it.
        flags=QTextDocument.FindFlag(0)
        if self.case.isChecked(): flags|=QTextDocument.FindFlag.FindCaseSensitively
        if backward: flags|=QTextDocument.FindFlag.FindBackward
        return flags

    def pattern(self):
        """The searched text as a literal expression; a whole word does not touch letters, digits or _."""
        pattern=QRegularExpression.escape(self.find_field.text())
        if self.words.isChecked(): pattern=rf'(?<!\w){pattern}(?!\w)'
        options=QRegularExpression.PatternOption.UseUnicodePropertiesOption
        if not self.case.isChecked(): options|=QRegularExpression.PatternOption.CaseInsensitiveOption
        return QRegularExpression(pattern,options)

    def all_matches(self):
        doc=self.editor.document(); found=[]
        if not self.find_field.text(): return found
        cursor=QTextCursor(doc); text=self.pattern()
        while len(found)<MAX_HIGHLIGHTS:
            cursor=doc.find(text,cursor,self.flags())
            if cursor.isNull(): break
            found.append(QTextCursor(cursor))
        return found

    def is_match(self,cursor):
        return any(m.selectionStart()==cursor.selectionStart() and m.selectionEnd()==cursor.selectionEnd() for m in self.editor.matches)

    def update_matches(self):
        matches=self.all_matches(); self.editor.set_matches(matches)
        cursor=self.editor.textCursor()
        index=next((i for i,m in enumerate(matches) if m.selectionStart()==cursor.selectionStart()
                    and m.selectionEnd()==cursor.selectionEnd()),None)
        if not self.find_field.text(): self.count.setText('')
        elif not matches: self.count.setText(tr('Sin resultados'))
        elif index is None: self.count.setText(tr('{count} coincidencias',count=len(matches)) if len(matches)!=1 else tr('1 coincidencia'))
        else: self.count.setText(tr('{index} de {count}',index=index+1,count=len(matches)))
        self.find_field.setProperty('notFound',bool(self.find_field.text() and not matches))
        self.find_field.setStyleSheet('QLineEdit { background: #fbe3e1; }' if self.find_field.property('notFound') else '')
        enabled=bool(matches) and self.editor.isEnabled()
        for w in (self.replace_button,self.replace_all_button): w.setEnabled(enabled)
        return matches

    def search(self,from_start=False,backward=False):
        """Select the next (or previous) match, wrapping around the end of the script."""
        doc=self.editor.document()
        if not self.find_field.text(): self.update_matches(); return False
        text=self.pattern()
        start=self.editor.textCursor()
        if from_start: start.setPosition(start.selectionStart())
        found=doc.find(text,start,self.flags(backward))
        if found.isNull():
            wrap=QTextCursor(doc)
            if backward: wrap.movePosition(QTextCursor.MoveOperation.End)
            found=doc.find(text,wrap,self.flags(backward))
        if not found.isNull(): self.editor.setTextCursor(found); self.editor.centerCursor()
        self.update_matches()
        return not found.isNull()

    def next(self):
        if not self.isVisible(): self.open(); return
        self.search()

    def previous(self):
        if not self.isVisible(): self.open(); return
        self.search(backward=True)

    def replace(self):
        if not self.editor.isEnabled(): return
        self.update_matches(); cursor=self.editor.textCursor()
        if cursor.hasSelection() and self.is_match(cursor):
            cursor.insertText(self.replace_field.text()); self.editor.setTextCursor(cursor)
        self.search()

    def replace_all(self):
        if not self.editor.isEnabled(): return 0
        matches=self.all_matches()
        if not matches: return 0
        edit=QTextCursor(self.editor.document()); edit.beginEditBlock()
        for match in reversed(matches): match.insertText(self.replace_field.text())
        edit.endEditBlock()
        self.update_matches()
        self.count.setText(tr('{count} reemplazos',count=len(matches)) if len(matches)!=1 else tr('1 reemplazo'))
        return len(matches)


class PythonHighlighter(QSyntaxHighlighter):
    def highlightBlock(self, text):
        styles = [(r'\b(?:'+ '|'.join(keyword.kwlist) +r')\b','#8353a2',True),
                  (r'\b(?:ctx|print|range|len|str|int|float|bool)\b','#126e89',False),
                  (r'\b\d+(?:\.\d+)?\b','#a96822',False),
                  (r'"[^"\n]*"', '#27825c', False),
                  (r"'[^'\n]*'", '#27825c', False),
                  (r'#.*$','#738197',False)]
        for pattern,color,bold in styles:
            fmt=QTextCharFormat();fmt.setForeground(QColor(color))
            if bold:fmt.setFontWeight(QFont.Weight.Bold)
            for match in re.finditer(pattern,text):self.setFormat(match.start(),match.end()-match.start(),fmt)
