import os
import subprocess
import sys
import time
import pytest
from abscada.security import (SecurityService, UserStore, AuthenticationError, default_security, hash_password,
                              verify_password, validate_security, required_permission, users_path)
from abscada.runtime import Runtime
from abscada.storage import ArchiveReader, database_path
from test_core import wait_for
from test_operations import operational_project


POLICY = default_security()


def secured(project, **policy):
    project.security = dict(default_security(), enabled=True, **policy)
    store = UserStore(users_path(project.root))
    store.create("ana", "operar-la-planta", ["operator"], project.security, full_name="Ana Pérez", must_change=False)
    store.create("vera", "solo-mirar-123", ["viewer"], project.security, must_change=False)
    return store


def test_password_hashes_are_salted_and_verified():
    first, second = hash_password("una-clave-larga"), hash_password("una-clave-larga")
    assert first["hash"] != second["hash"] and first["algorithm"] == "scrypt"
    assert verify_password("una-clave-larga", first) and not verify_password("otra-clave-larga", first)


@pytest.mark.parametrize("password", ["corta", "ana", "aaaaaaaaaaaa"])
def test_password_policy(tmp_path, password):
    with pytest.raises(ValueError):
        UserStore(tmp_path / "users.json").create("ana", password, ["operator"], POLICY)


def test_accounts_file_never_holds_passwords(tmp_path):
    store = UserStore(tmp_path / "users.json")
    store.create("ana", "operar-la-planta", ["operator"], POLICY)
    text = (tmp_path / "users.json").read_text(encoding="utf-8")
    assert "operar-la-planta" not in text and "scrypt" in text


def test_lockout_after_failed_attempts_and_generic_errors(tmp_path):
    store = UserStore(tmp_path / "users.json")
    policy = dict(POLICY, max_failed_logins=3, lockout_minutes=5)
    store.create("ana", "operar-la-planta", ["operator"], policy, must_change=False)
    with pytest.raises(AuthenticationError, match="Usuario o contraseña incorrectos"):
        store.authenticate("nadie", "x", policy)
    for _ in range(3):
        with pytest.raises(AuthenticationError, match="incorrectos"):
            store.authenticate("ana", "mala", policy)
    with pytest.raises(AuthenticationError, match="bloqueado"):
        store.authenticate("ana", "operar-la-planta", policy)
    assert store.authenticate("ana", "operar-la-planta", policy, now=time.time() + 301)["name"] == "ana"
    store.set_disabled("ana", True)
    with pytest.raises(AuthenticationError, match="desactivado"):
        store.authenticate("ana", "operar-la-planta", policy)


def test_accounts_live_in_the_project_and_lockouts_never_touch_it(operational_project):
    project = operational_project
    store = secured(project, max_failed_logins=2)
    assert users_path(project.root) == project.root / "users.json"
    before = users_path(project.root).read_bytes()
    for _ in range(2):
        with pytest.raises(AuthenticationError):
            store.authenticate("ana", "mala", project.security)
    with pytest.raises(AuthenticationError, match="bloqueado"):
        store.authenticate("ana", "operar-la-planta", project.security)
    assert users_path(project.root).read_bytes() == before  # a failed login is not a project change
    # Accounts are written at once, so Studio's save neither refuses nor overwrites them.
    project.save()
    store.set_password("ana", "otra-clave-larga", project.security)
    project.save()
    assert store.authenticate("ana", "otra-clave-larga", project.security)["name"] == "ana"


def test_accounts_from_0_5_0b2_move_into_the_project(tmp_path):
    import json
    legacy = tmp_path / "runtime" / "users.json"
    UserStore(legacy).create("ana", "operar-la-planta", ["operator"], POLICY, must_change=False)
    data = json.loads(legacy.read_text(encoding="utf-8"))
    data["users"][0].update(failed=2, locked_until=0)
    legacy.write_text(json.dumps(data), encoding="utf-8")
    store = UserStore(users_path(tmp_path))
    assert store.authenticate("ana", "operar-la-planta", POLICY)["name"] == "ana"
    assert not legacy.exists()
    (user,) = json.loads(users_path(tmp_path).read_text(encoding="utf-8"))["users"]
    assert "failed" not in user and "locked_until" not in user


@pytest.mark.parametrize("change", [dict(enabled="yes"), dict(roles=[]), dict(password_min_length=4),
                                    dict(roles=[dict(id="x", name="X", permissions=["volar"])]),
                                    dict(roles=[dict(id="x", name="X", permissions=[])] * 2), dict(extra=1)])
def test_invalid_security_configuration(change):
    with pytest.raises(ValueError):
        validate_security(dict(default_security(), **change))


def test_required_permission_by_control():
    assert required_permission(dict(kind="button", action="set", tag="A")) == "operate"
    assert required_permission(dict(kind="input", tag="A")) == "operate"
    assert required_permission(dict(kind="button", action="script", script="s")) == "operate"
    assert required_permission(dict(kind="button", action="screen", screen="x")) is None
    assert required_permission(dict(kind="button", action="screen", screen="x", permission="manage_users")) == "manage_users"
    assert required_permission(dict(kind="input", tag="A", permission="recipes")) == "recipes"


def test_disabled_security_allows_everything(operational_project):
    service = SecurityService(operational_project)
    assert not service.enabled and service.permits(None, "operate")


def test_sessions_permissions_and_timeout(operational_project):
    secured(operational_project, session_timeout_minutes=1)
    service = SecurityService(operational_project)
    ana, vera = service.login("ana", "operar-la-planta"), service.login("vera", "solo-mirar-123")
    assert ana.display == "Ana Pérez" and service.permits(ana, "operate") and service.permits(ana, "acknowledge")
    assert not service.permits(vera, "operate") and not service.permits(None, "operate")
    ana.last_activity -= 61
    assert service.expired(ana) and not service.permits(ana, "operate")


def test_runtime_commands_are_checked_and_audited(operational_project):
    secured(operational_project)
    operational_project.save()
    runtime = Runtime(operational_project)
    runtime.start()
    try:
        with pytest.raises(PermissionError):
            runtime.command("Level", 12.0, None)
        with pytest.raises(AuthenticationError):
            runtime.login("ana", "mala-clave-larga")
        session = runtime.login("ana", "operar-la-planta")
        runtime.command("Level", 12.0, session).result(2)
        assert runtime.snapshot()["Level"].value == 12.0
        runtime.logout()
        reader = ArchiveReader(database_path(operational_project))
        wait_for(lambda: len(reader.query("SELECT * FROM audit WHERE action IN ('login','login_failed','write_denied','logout')")) == 4)
        write = reader.query("SELECT actor, detail FROM audit WHERE action='write_requested'")
        assert write and write[-1]["actor"] == "ana" and write[-1]["detail"].startswith("hmi:")
    finally:
        runtime.stop()


def test_must_change_password_blocks_commands(operational_project):
    secured(operational_project)
    UserStore(users_path(operational_project.root)).create("nuevo", "temporal-12345", ["operator"], operational_project.security)
    service = SecurityService(operational_project)
    session = service.login("nuevo", "temporal-12345")
    assert session.must_change and not service.permits(session, "operate")


def test_connection_secrets_live_in_the_project(operational_project):
    from abscada.secrets_store import SecretStore, connection_secret_key, secrets_path
    project = operational_project
    store = SecretStore(secrets_path(project.root))
    store.set(connection_secret_key("PLC"), "clave-del-plc")
    assert secrets_path(project.root) == project.root / "secrets.json"
    assert "clave-del-plc" not in secrets_path(project.root).read_text(encoding="utf-8")  # encoded, not in clear
    project.save()  # written at once: Studio's save neither refuses nor overwrites it
    store.set(connection_secret_key("PLC"), "otra-clave")
    project.save()
    assert SecretStore(secrets_path(project.root)).get(connection_secret_key("PLC")) == "otra-clave"


def test_connection_secrets_from_0_5_0b2_move_into_the_project(tmp_path):
    import json
    from abscada.secrets_store import SecretStore, legacy_secrets_path, protect, secrets_path
    legacy = legacy_secrets_path(tmp_path)
    legacy.parent.mkdir()
    legacy.write_text(json.dumps({"connection:PLC:password": protect(b"clave"),
                                  "connection:OTRO:password": "dpapi:bm8gZXMgZHBhcGk="}), encoding="utf-8")
    store = SecretStore(secrets_path(tmp_path))
    assert store.get("connection:PLC:password") == "clave"
    assert not store.has("connection:OTRO:password")
    # What cannot be decrypted here stays where it was, for the user to re-enter.
    assert list(json.loads(legacy.read_text(encoding="utf-8"))) == ["connection:OTRO:password"]


def test_opcua_certificates_travel_with_the_project(tmp_path):
    pytest.importorskip("cryptography")  # extra «opcua»
    from abscada import pki
    project = tmp_path / "Mi Planta"
    legacy = project / "runtime" / "pki" / "trusted"
    legacy.mkdir(parents=True)
    (legacy / "PLC.der").write_bytes(b"der")
    assert pki.pki_root(project) == project / "pki"  # 0.5.0b2 kept them in runtime/pki
    assert (project / "pki" / "trusted" / "PLC.der").exists() and not (project / "runtime" / "pki").exists()
    uri = pki.application_uri(project, "client")
    assert uri == "urn:abscada:mi-planta:client"  # the same on every PC, unlike the host name
    certificate, _ = pki.ensure_own_certificate(project, uri, "abSCADA client")
    assert pki.ensure_own_certificate(project, uri, "abSCADA client")[0].read_bytes() == certificate.read_bytes()
    first = certificate.read_bytes()
    renamed = pki.ensure_own_certificate(project, "urn:abscada:otra:client", "abSCADA client")[0]
    assert pki.certificate_uri(renamed.read_bytes()) == "urn:abscada:otra:client" and renamed.read_bytes() != first


def test_open_sessions_follow_their_account(operational_project):
    """What another program (Studio) does to an account reaches the sessions already open."""
    studio = secured(operational_project)
    service = SecurityService(operational_project)
    ana = service.login("ana", "operar-la-planta")
    assert service.permits(ana, "operate") and not service.ended(ana)
    studio.set_roles("ana", ["viewer"], operational_project.security)
    assert not service.permits(ana, "operate") and not service.ended(ana)
    studio.set_roles("ana", ["operator"], operational_project.security)
    assert service.permits(ana, "operate")
    studio.set_disabled("ana", True)
    assert not service.permits(ana, "operate") and service.ended(ana) == "session_revoked"
    studio.set_disabled("ana", False)
    assert service.permits(ana, "operate")
    studio.set_password("ana", "otra-de-la-planta", operational_project.security)
    assert not service.permits(ana, "operate") and service.ended(ana) == "session_revoked"
    ana = service.login("ana", "otra-de-la-planta")
    studio.delete("ana")
    assert service.ended(ana) == "session_revoked"
    studio.create("ana", "operar-la-planta", ["operator"], operational_project.security, must_change=False)
    assert service.ended(ana) == "session_revoked"      # it is another account with the same name


def test_changing_the_own_password_ends_the_other_sessions_only(operational_project):
    secured(operational_project)
    service = SecurityService(operational_project)
    here, there = (service.login("ana", "operar-la-planta") for _ in range(2))
    service.change_password(here, "nueva-de-la-planta")
    assert service.permits(here, "operate") and service.ended(there) == "session_revoked"


def test_accounts_are_read_only_when_their_file_changes(operational_project, monkeypatch):
    studio = secured(operational_project)
    path = users_path(operational_project.root)

    def age():     # as if it had been written an hour ago
        os.utime(path, (time.time() - 3600,) * 2)
    age()
    service = SecurityService(operational_project)
    ana = service.login("ana", "operar-la-planta")
    reads, load = [], service.store.load
    monkeypatch.setattr(service.store, "load", lambda: reads.append(1) or load())
    assert all(service.permits(ana, "operate") for _ in range(100)) and len(reads) == 1
    studio.set_roles("vera", ["operator"], operational_project.security)
    age()
    assert all(service.permits(ana, "operate") for _ in range(100)) and len(reads) == 2


def test_two_changes_in_the_same_instant_are_both_seen(operational_project):
    """Same date, size and inode: a fast change after another on a file system with a coarse clock."""
    secured(operational_project)
    path = users_path(operational_project.root)
    service = SecurityService(operational_project)
    ana = service.login("ana", "operar-la-planta")
    before, stat = path.read_text(encoding="utf-8"), path.stat()
    assert service.permits(ana, "operate")
    after = before.replace('"operator"', '"viewer"  ')
    assert len(after) == len(before)
    with path.open("r+", encoding="utf-8", newline="\n") as stream:
        stream.write(after)
    os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    same = path.stat()
    assert (same.st_ino, same.st_size, same.st_mtime_ns) == (stat.st_ino, stat.st_size, stat.st_mtime_ns)
    assert not service.permits(ana, "operate")


def test_every_change_of_another_process_is_seen_at_once(operational_project):
    secured(operational_project)
    service = SecurityService(operational_project)
    ana = service.login("ana", "operar-la-planta")
    code = """
import sys
from abscada.security import UserStore
store = UserStore(sys.argv[1])
for order in sys.stdin:
    store.set_disabled("ana", order.strip() == "off")
    print("done", flush=True)
"""
    with subprocess.Popen([sys.executable, "-c", code, str(users_path(operational_project.root))],
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as studio:
        try:
            for _ in range(25):      # many changes in the same second, back and forth
                for order in ("off", "on"):
                    studio.stdin.write(order + "\n")
                    studio.stdin.flush()
                    assert studio.stdout.readline() == "done\n"
                    assert service.permits(ana, "operate") is (order == "on")
        finally:
            studio.stdin.close()


def test_nobody_has_permissions_while_the_accounts_cannot_be_read(operational_project):
    secured(operational_project)
    service = SecurityService(operational_project)
    ana, path = service.login("ana", "operar-la-planta"), users_path(operational_project.root)
    whole = path.read_text(encoding="utf-8")
    for broken in ("{", '{"version": 1, "users": [{}]}', '{"version": 9}'):
        path.write_text(broken, encoding="utf-8")
        assert not service.permits(ana, "operate") and not service.ended(ana)     # refused, not closed
    path.write_text(whole, encoding="utf-8")
    assert service.permits(ana, "operate")


def test_a_machine_session_does_not_end_for_inactivity(operational_project):
    secured(operational_project, session_timeout_minutes=1)
    service = SecurityService(operational_project)
    person, machine = service.login("ana", "operar-la-planta"), service.login("ana", "operar-la-planta", machine=True)
    for session in (person, machine):
        session.last_activity -= 3600
    assert service.ended(person) == "session_timeout" and not service.permits(person, "operate")
    assert not service.ended(machine) and service.permits(machine, "operate")
