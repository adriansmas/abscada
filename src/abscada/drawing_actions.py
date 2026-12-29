"""Studio drawing commands, all recorded through the project's undo boundary."""
import uuid
from PySide6.QtCore import Qt, QPointF
from PySide6.QtWidgets import QListWidgetItem,QMenu,QInputDialog
from .drawing import set_points, stroke_color, stroke_width
from .element_commands import edit_json
from .i18n import tr


class DrawingActions:
    def snap_position(self, position):
        if not self.snap_action.isChecked():
            return position
        step = self.document().get("grid_size",10)
        return QPointF(round(position.x()/step)*step, round(position.y()/step)*step)

    def set_document_snap(self, checked):
        if self.document().get("snap_to_grid",True) != checked:
            self.close_live_edit()
            self.document()["snap_to_grid"] = checked
            self.record_live_edit()      # nothing drawn depends on it
            self.inspector.screen.refresh()

    def insert_path(self, kind, points):
        element = dict(id=kind+"_"+uuid.uuid4().hex[:6],kind=kind,
            stroke_width=stroke_width(kind),stroke_color=stroke_color(kind))
        set_points(element,points)
        self.mutate(lambda: self.document()["elements"].append(element),selected_ids=[element["id"]])

    def refresh_layers(self):
        if not hasattr(self,"layers"):
            return
        self.layers.blockSignals(True); self.layers.clear()
        from .graphics import tool_icon, TOOL_NAMES
        for element in reversed(self.document()["elements"]):
            flags=('🔒 ' if element.get('editor_locked') else '')+('◌ ' if element.get('editor_hidden') else '')
            title=self.element_name(element)
            row = QListWidgetItem(tool_icon(element["kind"]),flags+title+(' ['+element['group']+']' if element.get('group') else ''))
            row.setToolTip(TOOL_NAMES[element["kind"]]+' · '+element['id']); row.setData(Qt.ItemDataRole.UserRole,element["id"])
            self.layers.addItem(row)
        self.layers.blockSignals(False)
        self.sync_layer_selection()

    def sync_layer_selection(self):
        if not hasattr(self,"layers"):
            return
        selected = {item.element["id"] for item in self.scene.selectedItems()}
        self.layers.blockSignals(True)
        for index in range(self.layers.count()):
            item = self.layers.item(index)
            item.setSelected(item.data(Qt.ItemDataRole.UserRole) in selected)
        self.layers.blockSignals(False)

    def select_layers(self):
        selected = {item.data(Qt.ItemDataRole.UserRole) for item in self.layers.selectedItems()}
        self.scene.blockSignals(True)
        for item in self.scene.items():
            if hasattr(item,"element"):
                item.setSelected(item.element["id"] in selected)
        self.scene.blockSignals(False)
        self.show_properties()

    def layer_menu(self,position):
        menu=QMenu(self.layers)
        for title,key in [(tr('Bloquear / desbloquear'),'editor_locked'),(tr('Ocultar / mostrar en diseño'),'editor_hidden')]:
            menu.addAction(title,lambda checked=False,k=key:self.toggle_layer_flag(k))
        menu.addAction(tr('Nombre descriptivo…'),self.describe_element)
        menu.addAction(tr('Agrupar'),self.group_elements);menu.addAction(tr('Desagrupar'),self.ungroup_elements)
        menu.exec(self.layers.mapToGlobal(position))

    def canvas_menu(self,position):
        self.build_canvas_menu().exec(position)

    def build_canvas_menu(self):
        """Right click on the canvas: the commands that apply to the selection."""
        from PySide6.QtWidgets import QApplication
        from .clipboard_actions import MIME
        selected=self.scene.selectedItems(); menu=QMenu(self)
        clipboard=QApplication.clipboard().mimeData(); can_paste=bool(clipboard and clipboard.hasFormat(MIME))
        if selected:
            menu.addAction(tr('Copiar'),self.copy_elements);menu.addAction(tr('Cortar'),self.cut_elements)
            menu.addAction(tr('Pegar'),self.paste_elements).setEnabled(can_paste)
            menu.addAction(tr('Duplicar'),self.duplicate_element)
            menu.addSeparator()
            order=menu.addMenu(tr('Orden'))
            for title,mode in ((tr('Traer al frente'),'front'),(tr('Subir un nivel'),'up'),(tr('Bajar un nivel'),'down'),(tr('Enviar al fondo'),'back')):
                order.addAction(title,lambda checked=False,m=mode:self.order_elements(m))
            if len(selected)>1:
                align=menu.addMenu(tr('Alinear'))
                for title,mode in ((tr('Izquierda'),'left'),(tr('Centro horizontal'),'center'),(tr('Derecha'),'right'),(tr('Arriba'),'top'),(tr('Centro vertical'),'middle'),(tr('Abajo'),'bottom')):
                    align.addAction(title,lambda checked=False,m=mode:self.align_elements(m))
                menu.addAction(tr('Agrupar'),self.group_elements)
            if any(i.element.get('group') for i in selected):
                menu.addAction(tr('Desagrupar'),self.ungroup_elements)
            menu.addSeparator()
            locked=all(i.element.get('editor_locked') for i in selected)
            menu.addAction(tr('Desbloquear') if locked else tr('Bloquear'),lambda:self.toggle_layer_flag('editor_locked'))
            hidden=all(i.element.get('editor_hidden') for i in selected)
            menu.addAction(tr('Mostrar en diseño') if hidden else tr('Ocultar en diseño'),lambda:self.toggle_layer_flag('editor_hidden'))
            if len(selected)==1:
                menu.addAction(tr('Nombre descriptivo…'),self.describe_element)
                from .dynamic_editor import edit_dynamics
                menu.addAction(tr('Propiedades dinámicas…'),lambda:edit_dynamics(self))
                menu.addAction(tr('Editar el elemento como JSON…'),lambda: edit_json(self.inspector.element))
            from .selection_editor import copy_style,paste_style
            menu.addSeparator()
            if len(selected)==1: menu.addAction(tr('Copiar formato'),lambda:copy_style(self))
            menu.addAction(tr('Pegar formato'),lambda:paste_style(self))
            menu.addSeparator()
            menu.addAction(tr('Suprimir'),self.delete_element)
        else:
            menu.addAction(tr('Pegar'),self.paste_elements).setEnabled(can_paste)
        return menu

    def toggle_layer_flag(self,key):
        selected=[i.element for i in self.scene.selectedItems()]
        value=not all(e.get(key,False) for e in selected)
        if selected:self.mutate(lambda:[e.__setitem__(key,value) for e in selected])

    def element_name(self,element):
        from .project_languages import default_language, resolve
        return resolve(element.get('description',''),self.editing_language,default_language(self.project)) or element['id']

    def describe_element(self):
        selected=self.scene.selectedItems()
        if len(selected)==1:
            e=selected[0].element;value,ok=QInputDialog.getText(self,tr('Nombre descriptivo'),tr('Nombre'),text=self.element_name(e))
            if ok:
                from .project_languages import default_language, edited
                described=edited(e.get('description') or e['id'],value,self.editing_language,default_language(self.project))
                self.mutate(lambda:e.__setitem__('description',described))

    def group_elements(self):
        selected=[i.element for i in self.scene.selectedItems()]
        if len(selected)>1:
            group='grupo_'+uuid.uuid4().hex[:6]
            self.mutate(lambda:[e.__setitem__('group',group) for e in selected])

    def ungroup_elements(self):
        groups={i.element.get('group') for i in self.scene.selectedItems()}-{None}
        if groups:self.mutate(lambda:[e.pop('group',None) for e in self.document()['elements'] if e.get('group') in groups])

    def order_elements(self, mode):
        selected = {item.element["id"] for item in self.scene.selectedItems()}
        before = self.document()["elements"]
        ordered = list(before)
        if mode == "front":
            ordered = [e for e in before if e["id"] not in selected]+[e for e in before if e["id"] in selected]
        elif mode == "back":
            ordered = [e for e in before if e["id"] in selected]+[e for e in before if e["id"] not in selected]
        elif mode == "up":
            for i in range(len(ordered)-2,-1,-1):
                if ordered[i]["id"] in selected and ordered[i+1]["id"] not in selected:
                    ordered[i],ordered[i+1] = ordered[i+1],ordered[i]
        elif mode == "down":
            for i in range(1,len(ordered)):
                if ordered[i]["id"] in selected and ordered[i-1]["id"] not in selected:
                    ordered[i],ordered[i-1] = ordered[i-1],ordered[i]
        if before != ordered:
            self.mutate(lambda: self.document().__setitem__("elements",ordered))

    def align_elements(self, mode):
        selected = [item.element for item in self.scene.selectedItems()]
        if len(selected)<2:
            return
        # Locked elements are references: the others align to them, they do not move.
        movable = [e for e in selected if not e.get("editor_locked")]
        left,top = min(e["x"] for e in selected),min(e["y"] for e in selected)
        right,bottom = max(e["x"]+e["w"] for e in selected),max(e["y"]+e["h"] for e in selected)
        def apply():
            for element in movable:
                if mode in {"left","center","right"}:
                    element["x"] = left if mode=="left" else right-element["w"] if mode=="right" else (left+right-element["w"])/2
                else:
                    element["y"] = top if mode=="top" else bottom-element["h"] if mode=="bottom" else (top+bottom-element["h"])/2
        self.mutate(apply)
