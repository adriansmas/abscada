"""The buttons of the properties panel that open an editor of the selected element."""
import copy
import shutil
import uuid
from pathlib import Path
from PySide6.QtWidgets import QFileDialog

from .i18n import tr
from .image_limits import read_image


def replace(studio, element, updated):
    """One step that puts ``updated`` where ``element`` is."""
    index = studio.document()["elements"].index(element)
    studio.mutate(lambda: studio.document()["elements"].__setitem__(index, updated), selected_ids=[updated["id"]])


def edit_texts(panel):
    from .text_list_editor import edit_text_list
    edit_text_list(panel.studio)


def edit_dynamics(panel):
    from .dynamic_editor import edit_dynamics as edit
    edit(panel.studio)


def edit_variants(panel):
    from .popup_variants_editor import edit_variants as edit
    edit(panel.studio, panel.element())


def edit_actions(panel):
    from .button_actions_editor import ButtonActionsDialog
    element = panel.element()
    dialog = ButtonActionsDialog(panel.studio, element)
    if dialog.exec():
        steps = dialog.result_steps()
        if steps != element.get("actions"):
            replace(panel.studio, element, dict(copy.deepcopy(element), actions=steps))


def edit_json(panel):
    studio, element = panel.studio, panel.element()
    if element is None:
        return
    try:
        data = studio.json_dialog(tr("Propiedades avanzadas"), element)
    except ValueError as exc:
        studio.error(exc)
        return
    if data is not None:
        if not isinstance(data, dict) or "id" not in data:
            studio.error(tr("Los elementos necesitan un nombre"))
            return
        replace(studio, element, data)


def choose_image(panel):
    """An image from outside the project is copied to its «assets» folder."""
    studio, element = panel.studio, panel.element()
    filename, _ = QFileDialog.getOpenFileName(studio, tr("Seleccionar imagen"), "", tr("Imágenes (*.png *.jpg *.jpeg *.bmp *.svg)"))
    if not filename:
        return
    root = studio.project.root
    try:
        source = Path(filename).resolve()
        read_image(source)      # refused with its reason before it is copied
        if not source.is_relative_to(root):
            assets = root / "assets"
            assets.mkdir(exist_ok=True)
            target = assets / source.name
            if target.exists():
                target = assets / f"{source.stem}_{uuid.uuid4().hex[:6]}{source.suffix}"
            shutil.copy2(source, target)
            source = target
    except (ValueError, OSError) as exc:
        studio.error(exc)
        return
    studio.mutate(lambda: element.__setitem__("source", source.relative_to(root).as_posix()))
