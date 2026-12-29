"""Accounts and passwords changed by several programs at once: no change is lost."""
import threading
import time

import pytest
from abscada import locked_json
from abscada.secrets_store import SecretStore, connection_secret_key, legacy_secrets_path, protect, secrets_path
from abscada.security import UserStore, default_security, legacy_users_path, users_path

POLICY = default_security()


@pytest.fixture
def interleaved(monkeypatch):
    """Runs both changes with the second one starting when the first has read and not yet written."""
    def run(first, second):
        entered, errors, write = threading.Event(), [], locked_json.write_private
        started = threading.Event()

        def slow(path, data):
            if threading.current_thread() is one:
                entered.set()
                assert started.wait(10)
                time.sleep(0.2)          # time for the second one to read, if nothing stops it
            write(path, data)
        monkeypatch.setattr(locked_json, "write_private", slow)

        def guarded(action, before=lambda: None):
            try:
                before()
                action()
            except Exception as exc:
                errors.append(exc)
        one = threading.Thread(target=guarded, args=(first,))
        two = threading.Thread(target=guarded, args=(second, lambda: (entered.wait(10), started.set())))
        for thread in (one, two):
            thread.start()
        for thread in (one, two):
            thread.join(30)
        assert errors == []
    return run


@pytest.fixture
def stores(tmp_path):
    a, b = UserStore(users_path(tmp_path)), UserStore(users_path(tmp_path))
    for name in ("ana", "luis"):
        a.create(name, "clave-inicial-1", ["operator"], POLICY)
    return a, b


CHANGES = {
    "create": lambda s: s.create("nuevo", "clave-inicial-1", ["operator"], POLICY),
    "delete": lambda s: s.delete("luis"),
    "roles": lambda s: s.set_roles("luis", ["observer" if any(r["id"] == "observer" for r in POLICY["roles"]) else "operator"], POLICY),
}


@pytest.mark.parametrize("first", [True, False], ids=["first", "second"])
@pytest.mark.parametrize("change", CHANGES)
def test_a_password_changed_meanwhile_is_kept(stores, interleaved, change, first):
    a, b = stores
    actions = [lambda: CHANGES[change](a), lambda: b.set_password("ana", "clave-nueva-22", POLICY)]
    interleaved(*(actions if first else reversed(actions)))
    a.authenticate("ana", "clave-nueva-22", POLICY)
    names = {user["name"] for user in a.users()}
    assert names == {"create": {"ana", "luis", "nuevo"}, "delete": {"ana"}, "roles": {"ana", "luis"}}[change]


def test_two_passwords_of_connections_set_at_once_are_both_kept(tmp_path, interleaved):
    a, b = SecretStore(secrets_path(tmp_path)), SecretStore(secrets_path(tmp_path))
    interleaved(lambda: a.set("uno", "1"), lambda: b.set("dos", "2"))
    assert (a.get("uno"), a.get("dos")) == ("1", "2")


def test_a_change_during_the_migration_is_kept(tmp_path, interleaved):
    import json
    legacy = legacy_secrets_path(tmp_path)
    legacy.parent.mkdir()
    legacy.write_text(json.dumps({"viejo": protect(b"v")}))
    a, b = SecretStore(secrets_path(tmp_path)), SecretStore(secrets_path(tmp_path))
    interleaved(lambda: a.get("viejo"), lambda: b.set("nuevo", "n"))
    assert (a.get("viejo"), a.get("nuevo")) == ("v", "n") and not legacy.exists()


def test_accounts_of_an_old_version_move_with_the_first_change(tmp_path):
    UserStore(legacy_users_path(tmp_path)).create("ana", "clave-inicial-1", ["operator"], POLICY)
    store = UserStore(users_path(tmp_path))
    store.create("luis", "clave-inicial-1", ["operator"], POLICY)
    assert [user["name"] for user in store.users()] == ["ana", "luis"] and not legacy_users_path(tmp_path).exists()


def test_a_change_that_fails_writes_nothing_and_releases_the_file(stores):
    a, b = stores
    before = a.path.read_bytes()
    with pytest.raises(ValueError):
        a.create("ANA", "clave-inicial-1", ["operator"], POLICY)
    with pytest.raises(KeyError):
        a.delete("nadie")
    assert a.path.read_bytes() == before
    b.set_disabled("ana", True)


def test_reading_leaves_no_files(tmp_path):
    assert UserStore(users_path(tmp_path)).users() == [] and not SecretStore(secrets_path(tmp_path)).has("x")
    assert list(tmp_path.iterdir()) == []


def test_the_files_are_only_for_this_account(stores, tmp_path):
    import os
    SecretStore(secrets_path(tmp_path)).set(connection_secret_key("PLC"), "clave")
    if os.name != "nt":
        assert {path.stat().st_mode & 0o777 for path in (users_path(tmp_path), secrets_path(tmp_path))} == {0o600}
