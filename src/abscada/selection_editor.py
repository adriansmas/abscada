"""Compatible tag selection and common properties without overwriting bindings."""
import copy
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QWidget, QFormLayout, QVBoxLayout, QLineEdit, QTreeWidget, QTreeWidgetItem, QLabel
from .dialogs import EditorDialog
from .dynamic_editor import available_tags
from .dynamics import compatible,COLOR_KEYS
from .drafts import Draft
from .element_properties import definition, properties, style_keys
from .i18n import tr


def select_tag(panel):
    studio,element=panel.studio,panel.element()
    dialog=EditorDialog(studio);dialog.setWindowTitle(tr('Seleccionar variable'));dialog.resize(700,460)
    box=QVBoxLayout(dialog);search=QLineEdit();search.setPlaceholderText(tr('Buscar variable, tipo o conexión'));box.addWidget(search)
    tree=QTreeWidget();tree.setHeaderLabels([tr('Variable'),tr('Tipo'),tr('Acceso'),tr('Conexión / ubicación')]);box.addWidget(tree)
    from .connectors import binding_summary
    def refresh():
        tree.clear();groups={}
        for name,tag in available_tags(studio).items():
            binding=tag.get('binding',{});location=binding_summary(binding,studio.project.connections,tag['type']) if binding else tr('Local')
            text=[name,tag['type'],tr('Escribible') if tag.get('writable') else tr('Solo lectura'),binding.get('connection','')+' '+location]
            if search.text().casefold() not in ' '.join(text).casefold():continue
            row=QTreeWidgetItem(text);row.setData(0,Qt.ItemDataRole.UserRole,name)
            if not compatible(element,tag):
                row.setDisabled(True);row.setToolTip(0,tr('Tipo o acceso incompatible con este objeto'))
            from .structures import root as root_of
            root=root_of(name)
            if root!=name:
                if root not in groups:groups[root]=QTreeWidgetItem([root]);tree.addTopLevelItem(groups[root]);groups[root].setExpanded(True)
                groups[root].addChild(row)
            else:tree.addTopLevelItem(row)
        tree.resizeColumnToContents(0)
    search.textChanged.connect(refresh);refresh()
    def validate():
        item=tree.currentItem()
        if not item or item.isDisabled() or not item.data(0,Qt.ItemDataRole.UserRole):raise ValueError(tr('Selecciona una variable compatible'))
    dialog.validator=validate;studio.dialog_buttons(dialog,box)
    tree.itemDoubleClicked.connect(lambda *_:dialog.accept())
    if dialog.exec()==EditorDialog.DialogCode.Accepted:
        panel['tag'].setCurrentText(tree.currentItem().data(0,Qt.ItemDataRole.UserRole));panel.apply_now()


class CommonProperties(QWidget):
    """The properties that several elements share, from the same definition as those of one. A field
    is empty while they have different values, and an empty one keeps the value of each element."""
    several=True

    def __init__(self,studio):
        super().__init__();self.studio=studio
        self.draft=Draft(studio.drafts,tr('Propiedades comunes'),self.apply)
        self.properties=[part for part in properties(definition()) if part.common]
        self.form=QFormLayout(self);self.form.setContentsMargins(0,0,0,0)
        self.form.addRow(QLabel(tr('Valores distintos: campo vacío')))
        for part in self.properties:
            part.build(self);self.form.addRow(part.title,part.widget)

    def __getitem__(self,name):
        return next(part.widget for part in self.properties if part.name==name)

    def elements(self):
        return [item.element for item in self.studio.scene.selectedItems()]

    def refresh(self):
        elements=self.elements()
        self.draft.reload((self.studio.document_kind,self.studio.document_name,*sorted(e['id'] for e in elements)),lambda:self.load(elements))

    def load(self,elements):
        for part in self.properties:
            shared=all(part.applies(e) for e in elements)
            self.form.setRowVisible(part.widget,shared)
            values=[part.get(e) for e in elements] if shared else ['']
            part.show(values[0] if all(value==values[0] for value in values) else '')
            part.shown=part.raw()

    def apply_now(self):
        self.studio.drafts.finish(self.draft,explain=True)

    def apply(self):
        """Only what the user has written."""
        elements=self.elements();changes=[]
        for part in self.properties:
            if not part.changed() or part.raw() in ('',0):continue
            if part.key in {'w','h'} and any(e.get('editor_locked') for e in elements):
                raise ValueError(tr('Hay elementos bloqueados en la selección: desbloquéalos para cambiar su tamaño'))
            changes.append((part,part.value(None,self)))
        if changes:self.studio.change(lambda:[part.put(e,value) for part,value in changes for e in elements])
        else:self.refresh()


def copy_style(studio,colors_only=False):
    items=studio.scene.selectedItems()
    if len(items)==1:
        e=items[0].element;keys=style_keys(e)
        if colors_only:keys&=COLOR_KEYS|{'lamp_colors'}
        studio.copied_style={key:copy.deepcopy(e[key]) for key in keys if key in e}


def paste_style(studio):
    style=getattr(studio,'copied_style',{})
    def apply():
        for item in studio.scene.selectedItems():
            allowed=style_keys(item.element)
            for key,value in style.items():
                if key in allowed:item.element[key]=copy.deepcopy(value)
    if style:studio.mutate(apply)
