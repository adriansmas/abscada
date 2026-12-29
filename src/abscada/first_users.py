"""The first accounts of a project: who runs it and, if wanted, an operator.

Offered when a project is created and, later, from «Primeros pasos». It only fills in what
``security`` already has: the usual roles and policy of the project, which «Usuarios y roles»
edits whole.
"""
from PySide6.QtWidgets import QDialogButtonBox, QFormLayout, QGroupBox, QLabel, QLineEdit, QMessageBox, QVBoxLayout, QWidget

from .dialogs import EditorDialog, Scrolling
from .i18n import tr
from .security import UserStore, check_password_policy, check_user_name, users_path


class AccountBox(QGroupBox):
    """Name and password of an account with the role ``role``."""

    def __init__(self, title, note, role, name, must_change):
        super().__init__(title)
        self.role, self.must_change = role, must_change
        form = QFormLayout(self)
        note = QLabel(note)
        note.setWordWrap(True); note.setObjectName("muted")
        form.addRow(note)
        self.name, self.password, self.repeat = QLineEdit(name), QLineEdit(), QLineEdit()
        for label, field in ((tr("Usuario"), self.name), (tr("Contraseña"), self.password), (tr("Repetir"), self.repeat)):
            form.addRow(label, field)
        for field in (self.password, self.repeat):
            field.setEchoMode(QLineEdit.EchoMode.Password)

    def account(self, policy):
        """What ``UserStore.create`` takes, already checked; the error points at its field."""
        name, password = self.name.text().strip(), self.password.text()
        if password != self.repeat.text():
            raise self.wrong(tr("Las contraseñas no coinciden"), self.repeat)
        for check, field in ((lambda: check_user_name(name), self.name),
                             (lambda: check_password_policy(name, password, policy), self.password)):
            try:
                check()
            except ValueError as exc:
                raise self.wrong(str(exc), field) from None
        return dict(name=name, password=password, roles=[self.role], must_change=self.must_change)

    def wrong(self, reason, field):
        exc = ValueError(f"{self.title()}: {reason}")
        exc.field = field
        return exc


class FirstUsersDialog(EditorDialog):
    """Accepted: the accounts are written, and whoever opened it has to demand them."""

    def __init__(self, parent, project):
        super().__init__(parent)
        self.policy, self.store = project.security, UserStore(users_path(project.root))
        self.setWindowTitle(tr("Quién puede mandar"))
        self.resize(560, 580)
        content = QWidget(); layout = QVBoxLayout(content); layout.setContentsMargins(0, 0, 6, 0)
        text = QLabel(tr("<b>Sin usuarios, cualquiera que abra el Runtime puede mandar, cambiar consignas y reconocer alarmas.</b><br>"
                         "Con ellos, el Runtime arranca solo para mirar y cada orden queda a nombre de quien la da.<br><br>"
                         "Puedes dejarlo para después: está en «Proyecto → Usuarios y roles…»."))
        text.setWordWrap(True)
        layout.addWidget(text)
        administrator = next(role["id"] for role in self.policy["roles"] if "manage_users" in role["permissions"])
        self.administrator = AccountBox(tr("Administrador"), tr("Puede mandar, reconocer alarmas y gestionar los usuarios."),
                                        administrator, "admin", False)
        self.operator = AccountBox(tr("Crear también un operador"), tr("Puede mandar y reconocer alarmas. Al entrar por primera vez elegirá su propia contraseña."),
                                   "operator", tr("operador"), True)
        self.operator.setCheckable(True); self.operator.setChecked(False)
        self.operator.setVisible(any(role["id"] == "operator" for role in self.policy["roles"]))
        layout.addWidget(self.administrator); layout.addWidget(self.operator)
        rule = QLabel(tr("Mínimo {password_min_length} caracteres. La contraseña no se guarda: solo su huella (scrypt).",
                         password_min_length=self.policy["password_min_length"]))
        rule.setWordWrap(True); rule.setObjectName("muted")
        layout.addWidget(rule); layout.addStretch()
        layout = QVBoxLayout(self)
        layout.addWidget(Scrolling(content))
        buttons = QDialogButtonBox()
        self.create = buttons.addButton(tr("&Crear usuarios"), QDialogButtonBox.ButtonRole.AcceptRole)
        self.skip = buttons.addButton(tr("&Seguir sin usuarios"), QDialogButtonBox.ButtonRole.RejectRole)
        self.create.setObjectName("primary"); self.create.setDefault(True)
        buttons.accepted.connect(self.accept); buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.validator = self.write
        self.administrator.password.setFocus()

    def write(self):
        boxes = [self.administrator] + ([self.operator] if self.operator.isChecked() else [])
        accounts = [box.account(self.policy) for box in boxes]        # all of them before writing any
        if len({account["name"].lower() for account in accounts}) < len(accounts):
            raise self.operator.wrong(tr("El usuario ya existe: {name}", name=accounts[-1]["name"]), self.operator.name)
        self.store.create_all(accounts, self.policy)


def ask_first_users(parent, project):
    """Offer to create the accounts of ``project``: True if there are, and logging in must be demanded."""
    if not any("manage_users" in role["permissions"] for role in project.security["roles"]):
        QMessageBox.warning(parent, tr("Quién puede mandar"), tr("Ningún rol puede gestionar usuarios: da antes ese permiso a uno en «Proyecto → Usuarios y roles…»"))
        return False
    return FirstUsersDialog(parent, project).exec() == EditorDialog.DialogCode.Accepted
