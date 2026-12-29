"""Users, roles and operator sessions. No Qt.

Everything belongs to the project and travels with it: roles and the password/session
policy in ``security.json``, accounts in ``users.json`` (scrypt hashes only, never a
password). Accounts are written at once, one change at a time, by Studio and by the
runtime (an operator changing their password), so they are not part of Studio's bulk
save. Failed-login counters and lockouts are runtime state: they live in memory only.
With ``enabled`` false (the default) everything is allowed, as before; enabling it makes
the runtime start logged out, read-only.
"""
from __future__ import annotations

import base64
import copy
import hashlib
import hmac
import json
import os
import re
import secrets
import tempfile
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from .i18n import tr

PERMISSIONS = {
    "operate": tr("Mandos y consignas"),
    "acknowledge": tr("Reconocer alarmas"),
    "recipes": tr("Recetas y parámetros de proceso"),
    "manage_users": tr("Gestionar usuarios"),
    "opcua": tr("Acceso por OPC UA"),
}

DEFAULT_ROLES = [
    dict(id="viewer", name="Observador", permissions=[]),
    dict(id="operator", name="Operador", permissions=["operate", "acknowledge"]),
    dict(id="supervisor", name="Supervisor", permissions=["operate", "acknowledge", "manage_users"]),
]


def default_security():
    return dict(enabled=False, session_timeout_minutes=15, password_min_length=10,
                max_failed_logins=5, lockout_minutes=5, roles=copy.deepcopy(DEFAULT_ROLES))


_NAME = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
# scrypt cost: ~50 ms on a small ARM computer, negligible for an interactive login.
_SCRYPT = dict(n=2 ** 14, r=8, p=1, dklen=32)


def is_account_name(text):
    """Whether an account may have this name: nothing else is worth looking up or writing down."""
    return isinstance(text, str) and _NAME.match(text) is not None


def _integer(config, key, low, high):
    value = config.get(key)
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise ValueError(tr("Seguridad: {key} debe ser un entero entre {low} y {high}", key=key, low=low, high=high))


def validate_security(security):
    if not isinstance(security, dict) or set(security) - set(default_security()):
        raise ValueError(tr("Configuración de seguridad inválida"))
    if not isinstance(security.get("enabled"), bool):
        raise ValueError(tr("Seguridad: enabled debe ser booleano"))
    _integer(security, "session_timeout_minutes", 0, 24 * 60)
    _integer(security, "password_min_length", 8, 128)
    _integer(security, "max_failed_logins", 1, 100)
    _integer(security, "lockout_minutes", 1, 24 * 60)
    roles = security.get("roles")
    if not isinstance(roles, list) or not roles:
        raise ValueError(tr("Seguridad: define al menos un rol"))
    ids = set()
    for role in roles:
        if not isinstance(role, dict) or set(role) != {"id", "name", "permissions"}:
            raise ValueError(tr("Seguridad: rol inválido"))
        if not isinstance(role["id"], str) or not _NAME.match(role["id"]) or role["id"] in ids:
            raise ValueError(tr("Seguridad: identificador de rol inválido o repetido: {get}", get=role.get('id')))
        ids.add(role["id"])
        if not isinstance(role["name"], str) or not role["name"].strip():
            raise ValueError(tr("Seguridad: el rol necesita un nombre"))
        if not isinstance(role["permissions"], list) or set(role["permissions"]) - set(PERMISSIONS):
            raise ValueError(tr("Seguridad: permiso desconocido en el rol {id}", id=role['id']))


def validate_element_permission(element):
    if "permission" in element and element["permission"] not in PERMISSIONS:
        raise ValueError(tr("Permiso desconocido: {permission}", permission=element['permission']))


def required_permission(element):
    """Permission an operator needs to use a control; None for navigation."""
    if "permission" in element:
        return element["permission"]
    action = element.get("action", "toggle" if element.get("kind") == "button" else None)
    if element.get("kind") == "input" or action in {"toggle", "set", "momentary", "press_release", "script"}:
        return "operate"
    if action == "sequence" and any(step.get("action") in {"toggle", "set", "script"} for step in element.get("actions", [])):
        return "operate"
    return None


# ---------------------------------------------------------------------------
# Accounts
# ---------------------------------------------------------------------------
class AuthenticationError(PermissionError):
    """Same message for unknown user and wrong password: do not reveal which accounts exist."""


def hash_password(password):
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode("utf-8"), salt=salt, **_SCRYPT)
    return dict(algorithm="scrypt", **{k: v for k, v in _SCRYPT.items()},
                salt=base64.b64encode(salt).decode("ascii"), hash=base64.b64encode(digest).decode("ascii"))


def verify_password(password, record):
    if not record or record.get("algorithm") != "scrypt":
        return False
    params = {k: record[k] for k in ("n", "r", "p", "dklen")}
    digest = hashlib.scrypt(password.encode("utf-8"), salt=base64.b64decode(record["salt"]), **params)
    return hmac.compare_digest(digest, base64.b64decode(record["hash"]))


def check_password_policy(name, password, policy):
    if not isinstance(password, str) or len(password) < policy["password_min_length"]:
        raise ValueError(tr("La contraseña necesita al menos {password_min_length} caracteres", password_min_length=policy['password_min_length']))
    if password.strip().lower() == name.lower():
        raise ValueError(tr("La contraseña no puede ser el nombre de usuario"))
    if len(set(password)) < 4:
        raise ValueError(tr("La contraseña es demasiado simple"))


USERS_FILE = "users.json"
_RUNTIME_STATE = ("failed", "locked_until")


def users_path(project_root):
    return Path(project_root) / USERS_FILE


def legacy_users_path(project_root):
    """Where 0.5.0b2 kept the accounts, outside the versioned project files."""
    return Path(project_root) / "runtime" / USERS_FILE


class UserStore:
    """Accounts of a project. Every change is written atomically; lockouts stay in memory."""

    def __init__(self, path):
        self.path = Path(path)
        self.attempts = {}   # lower-case name -> [failed count, locked until]
        self._lock = threading.Lock()

    def load(self):
        if not self.path.exists():
            self._migrate()
        if not self.path.exists():
            return dict(version=1, users=[])
        data = json.loads(self.path.read_text(encoding="utf-8"))
        if data.get("version") != 1 or not isinstance(data.get("users"), list):
            raise ValueError(tr("Archivo de usuarios con formato desconocido"))
        return data

    def _migrate(self):
        legacy = legacy_users_path(self.path.parent)
        if self.path.name != USERS_FILE or not legacy.exists():
            return
        data = json.loads(legacy.read_text(encoding="utf-8"))
        for user in data.get("users", []):
            for key in _RUNTIME_STATE:
                user.pop(key, None)
        self.save(data)
        legacy.unlink()

    def save(self, data):
        from .durable import sync, sync_directory
        self.path.parent.mkdir(parents=True, exist_ok=True)
        descriptor, temporary = tempfile.mkstemp(prefix=".users-", dir=self.path.parent)
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as stream:
                json.dump(data, stream, indent=2, ensure_ascii=False)
                stream.write("\n")
                sync(stream)
            os.replace(temporary, self.path)
            sync_directory(self.path.parent)
        except BaseException:
            Path(temporary).unlink(missing_ok=True)
            raise
        try:
            os.chmod(self.path, 0o600)
        except OSError:
            pass

    def users(self):
        return self.load()["users"]

    def find(self, name, data=None):
        data = data or self.load()
        return next((u for u in data["users"] if u["name"].lower() == name.lower()), None)

    def _update(self, name, change):
        # Studio and the Runtime may both change accounts: one read-modify-write at a time.
        from .durable import file_lock
        with file_lock(self.path.with_name(".users.lock")):
            data = self.load()
            user = self.find(name, data)
            if user is None:
                raise KeyError(tr("Usuario inexistente: {name}", name=name))
            change(user)
            self.save(data)
            return user

    def create(self, name, password, roles, policy, full_name="", must_change=True):
        if not _NAME.match(name or ""):
            raise ValueError(tr("Nombre de usuario inválido: letras, números, punto, guion y guion bajo"))
        check_password_policy(name, password, policy)
        self._check_roles(roles, policy)
        data = self.load()
        if self.find(name, data):
            raise ValueError(tr("El usuario ya existe: {name}", name=name))
        now = time.time()
        data["users"].append(dict(name=name, full_name=full_name, roles=list(roles), password=hash_password(password),
                                  must_change=must_change, disabled=False, created=now, password_changed=now))
        self.save(data)

    def set_language(self, name, code, languages):
        if code and code not in languages:
            raise ValueError('Idioma de usuario no declarado en el proyecto')
        self._update(name, lambda user: user.update(language=code))

    def set_password(self, name, password, policy, must_change=False):
        check_password_policy(name, password, policy)

        def change(user):
            user.update(password=hash_password(password), must_change=must_change, password_changed=time.time())
        self._update(name, change)
        self.unlock(name)

    def set_roles(self, name, roles, policy):
        self._check_roles(roles, policy)
        self._update(name, lambda user: user.update(roles=list(roles)))

    def set_disabled(self, name, disabled):
        self._update(name, lambda user: user.update(disabled=bool(disabled)))
        self.unlock(name)

    def unlock(self, name):
        with self._lock:
            self.attempts.pop(name.lower(), None)

    def delete(self, name):
        data = self.load()
        user = self.find(name, data)
        if user is None:
            raise KeyError(tr("Usuario inexistente: {name}", name=name))
        data["users"].remove(user)
        self.save(data)

    @staticmethod
    def _check_roles(roles, policy):
        known = {r["id"] for r in policy["roles"]}
        if not isinstance(roles, (list, tuple)) or not roles or set(roles) - known:
            raise ValueError(tr("Asigna al menos un rol existente"))

    def authenticate(self, name, password, policy, now=None):
        now = time.time() if now is None else now
        data = self.load()
        user = self.find(name or "", data)
        if user is None:
            # Spend the same time as a real check so response time does not reveal accounts.
            verify_password(password or "", _DUMMY)
            raise AuthenticationError(tr("Usuario o contraseña incorrectos"))
        key = user["name"].lower()
        with self._lock:
            failed, locked_until = self.attempts.get(key, (0, 0))
        correct = verify_password(password or "", user["password"])
        # A disabled or locked account is named only to whom knows its password: otherwise
        # the answer would tell a stranger that the account exists.
        if user.get("disabled"):
            raise AuthenticationError(tr("Usuario desactivado") if correct else tr("Usuario o contraseña incorrectos"))
        if locked_until > now:
            minutes = int((locked_until - now) // 60) + 1
            raise AuthenticationError(tr("Usuario bloqueado por intentos fallidos; espera {minutes} min", minutes=minutes)
                                      if correct else tr("Usuario o contraseña incorrectos"))
        if not correct:
            with self._lock:
                failed += 1
                if failed >= policy["max_failed_logins"]:
                    self.attempts[key] = (0, now + policy["lockout_minutes"] * 60)
                else:
                    self.attempts[key] = (failed, 0)
            raise AuthenticationError(tr("Usuario o contraseña incorrectos"))
        self.unlock(key)
        return dict(user)


_DUMMY = hash_password(secrets.token_hex(8))


# ---------------------------------------------------------------------------
# Sessions
# ---------------------------------------------------------------------------
@dataclass
class Session:
    """Who signed in. ``roles``, ``permissions`` and ``must_change`` follow the account: read
    them through ``SecurityService``, which keeps them up to date. ``machine``: a program (OPC UA
    client), not a person who may have left the post; it does not end for inactivity."""
    user: str
    full_name: str
    roles: tuple
    permissions: frozenset
    must_change: bool = False
    password_changed: float = 0
    machine: bool = False
    started: float = field(default_factory=time.monotonic)
    last_activity: float = field(default_factory=time.monotonic)

    @property
    def display(self):
        return self.full_name or self.user


class SecurityService:
    """Policy + accounts of a project, for the GUI and the OPC UA server (thread-safe).

    A session is worth what its account is worth *now*: every check looks whether the account file
    has changed, and reads it only then. So disabling or deleting an account, giving it another
    password or changing its roles in Studio reaches the sessions already open. While the file
    cannot be read nobody has permissions."""

    def __init__(self, project):
        self.policy = project.security
        self.store = UserStore(users_path(project.root))
        self._accounts, self._seen = {}, None   # as they were in the file with that signature
        self._reading = threading.Lock()

    @property
    def enabled(self):
        return self.policy.get("enabled", False)

    def permissions_of(self, roles):
        granted = set()
        for role in self.policy["roles"]:
            if role["id"] in roles:
                granted.update(role["permissions"])
        return frozenset(granted)

    def login(self, name, password, machine=False):
        user = self.store.authenticate(name, password, self.policy)
        return Session(user["name"], user.get("full_name", ""), tuple(user["roles"]),
                       self.permissions_of(user["roles"]), user.get("must_change", False),
                       user.get("password_changed", 0), machine)

    def change_password(self, session, password):
        """The user of ``session`` changes its own password: this session goes on, the others end."""
        self.store.set_password(session.user, password, self.policy)
        account = self.store.find(session.user)
        session.password_changed, session.must_change = account.get("password_changed", 0), False

    def _current(self):
        """{lower-case name: account} as the file is now, or None if it cannot be read."""
        with self._reading:
            try:
                stat = os.stat(self.store.path)
                seen = stat.st_mtime_ns, stat.st_size, stat.st_ino   # it is replaced, not rewritten
            except FileNotFoundError:
                seen = "missing"
            except OSError:
                return None
            if seen != self._seen:
                try:
                    self._accounts = {user["name"].lower(): user for user in self.store.users()}
                except (OSError, ValueError, KeyError, TypeError, AttributeError):
                    return None   # read again next time
                self._seen = seen
            return self._accounts

    def _update(self, session):
        """Bring a session up to date with its account: whether the account still backs it, or
        None if that cannot be known now."""
        accounts = self._current()
        if accounts is None:
            return None
        account = accounts.get(session.user.lower())
        if account is None or account.get("disabled") or account.get("password_changed", 0) != session.password_changed:
            return False
        roles = tuple(account.get("roles", ()))
        if roles != session.roles:
            session.roles, session.permissions = roles, self.permissions_of(roles)
        session.must_change = account.get("must_change", False)
        return True

    def ended(self, session):
        """Why the session has to be closed ("session_revoked", "session_timeout"), or ""."""
        if not self.enabled or session is None:
            return ""
        if self._update(session) is False:
            return "session_revoked"
        return "session_timeout" if self.expired(session) else ""

    def expired(self, session, now=None):
        """Left without activity for too long. Never a machine: a client that only listens to its
        subscriptions is working, and OPC UA has its own timeout for those that disappear."""
        timeout = self.policy.get("session_timeout_minutes", 0)
        if not timeout or session is None or session.machine:
            return False
        return (time.monotonic() if now is None else now) - session.last_activity > timeout * 60

    def permits(self, session, permission):
        if not self.enabled or permission is None:
            return True
        return session is not None and self._update(session) is True and not session.must_change \
            and not self.expired(session) and permission in session.permissions

    @staticmethod
    def touch(session):
        if session is not None:
            session.last_activity = time.monotonic()

    def actor(self, session):
        return session.user if session is not None else ""
