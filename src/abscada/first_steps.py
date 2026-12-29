"""The first things to do in an empty project, over the canvas, until they are done.

Shown when a project is opened with nothing in it. It stays, marking what is done, while the
user goes through the steps; closing it, finishing them or opening another project removes it.
"""
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QPushButton, QSizePolicy, QToolButton, QVBoxLayout, QWidget

from .dialogs import Scrolling
from .first_users import ask_first_users
from .i18n import tr
from .security import UserStore, users_path
from .security_editor import edit_security


def is_empty(project):
    return not (project.connections or project.variables or any(s["elements"] for s in project.screens.values()))


class FirstSteps(QFrame):
    def __init__(self, host):
        super().__init__()
        self.host = host
        self.tried = False       # the runtime has been opened
        self.setObjectName("panel")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 8, 12, 10)
        layout.setSpacing(4)
        head = QHBoxLayout()
        title = QLabel(tr("<b>Primeros pasos</b> · en el orden que quieras"))
        title.setWordWrap(True)
        head.addWidget(title, 1)
        close = QToolButton()
        close.setText("✕")
        close.setToolTip(tr("Cerrar esta guía"))
        close.clicked.connect(self.hide)
        head.addWidget(close)
        layout.addLayout(head)
        # (done, what it is, button, what the button does)
        self.steps = [
            (lambda p: bool(p.connections), tr("Conectar con un PLC, o seguir sin él con variables locales"),
             tr("Nueva conexión…"), self.connect_plc),
            (lambda p: bool(p.variables), tr("Crear una variable y enlazarla con un dato del PLC"),
             tr("Crear variable"), self.create_variable),
            (lambda p: any(s["elements"] for s in p.screens.values()), tr("Dibujar: pon en la pantalla un indicador y elige su variable a la derecha"),
             tr("Insertar indicador"), lambda: host.add_element("gauge")),
            (lambda p: self.tried, tr("Probar la pantalla en marcha"), tr("▶  Abrir runtime"), host.start_runtime),
        ]
        # Not one of the steps: the guide ends without it.
        self.option = (lambda p: p.security["enabled"], tr("Opcional: decidir quién puede mandar. Sin usuarios, puede cualquiera que abra el Runtime"),
                       tr("Crear usuarios…"), self.create_users)
        content = QWidget()
        lines = QVBoxLayout(content)
        lines.setContentsMargins(0, 0, 0, 0); lines.setSpacing(4)
        self.steps_area = Scrolling(content, 80)
        self.steps_area.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum)
        layout.addWidget(self.steps_area)
        self.rows = []
        for done, text, title, callback in [*self.steps, self.option]:
            row = QHBoxLayout()
            label = QLabel(text)
            label.setWordWrap(True)
            button = QPushButton(title)
            button.clicked.connect(host.guarded(callback))
            mark = QLabel()
            mark.setFixedWidth(20)
            row.addWidget(mark); row.addWidget(label, 1); row.addWidget(button)
            lines.addLayout(row)
            self.rows.append((mark, button))
        self.start()

    def start(self):
        """A project has just been opened."""
        self.tried = False
        self.setVisible(is_empty(self.host.project))
        self.refresh()

    def refresh(self):
        if self.isHidden():
            return
        states = [done(self.host.project) for done, *_ in [*self.steps, self.option]]
        for number, (state, (mark, button)) in enumerate(zip(states, self.rows), 1):
            mark.setText("✓" if state else f"{number}." if number <= len(self.steps) else "")
            button.setEnabled(not state)
        if all(states[:len(self.steps)]):
            self.hide()

    def runtime_opened(self):
        self.tried = True
        self.refresh()

    def connect_plc(self):
        self.host.navigate("connections")
        self.host.connection_form(None)

    def create_users(self):
        project = self.host.project
        if UserStore(users_path(project.root)).users():        # there are some already: only to demand them
            edit_security(self.host)
        elif ask_first_users(self.host, project):
            self.host.mutate(lambda: project.security.__setitem__("enabled", True))

    def create_variable(self):
        self.host.navigate("variables")
        self.host.add_variable()
