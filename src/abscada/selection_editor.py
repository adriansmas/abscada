"""Properties shared by several elements, and the style copied from one to others."""
import copy
from PySide6.QtWidgets import QWidget, QLabel
from .dynamics import COLOR_KEYS
from .drafts import Draft
from .element_properties import definition, properties, style_keys
from .graphic_properties import panel_form
from .i18n import tr


class CommonProperties(QWidget):
    """The properties that several elements share, from the same definition as those of one. A field
    is empty while they have different values, and an empty one keeps the value of each element."""
    several=True

    def __init__(self,studio):
        super().__init__();self.studio=studio
        self.draft=Draft(studio.drafts,tr('Propiedades comunes'),self.apply)
        self.properties=[part for part in properties(definition()) if part.common]
        self.form=panel_form(self);self.form.setContentsMargins(0,0,0,0)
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
