"""OPC UA server that publishes the project's variables (asyncua). Runs inside the runtime.

Address space: Objects/abSCADA/<structure>/<field>, one Variable per tag, NodeId
``ns=<index>;s=<tag name>`` in namespace ``urn:abscada:<project name>``. This module holds the
configuration and the life of the server; ``opcua_service`` holds its two separate ways:
published values (runtime to clients) and orders (clients to runtime).

Access rules:
- Sign in with an abSCADA account whose role has «Acceso por OPC UA» (``opcua``).
  Failed attempts count towards the same lockout as the HMI.
- Writing also needs «Mandos y consignas» (``operate``).
- A session does not end for inactivity (its client is a machine; OPC UA has its own timeout),
  but it is worth what its account is worth now: it is closed when the account is deleted,
  disabled, given another password or left without ``opcua``.
- Anonymous access only if ``allow_anonymous`` is set, and always read-only.
- Client certificates must be trusted by an administrator (pki/trusted).
"""
from __future__ import annotations

import asyncio
import logging
import threading
import time
from .i18n import tr
from .security import is_account_name

log = logging.getLogger("abscada.opcua_server")

SECURITY = ("Basic256Sha256_SignAndEncrypt", "Aes256_Sha256_RsaPss_SignAndEncrypt",
            "Aes128_Sha256_RsaOaep_SignAndEncrypt", "Basic256Sha256_Sign", "None")
UPDATE_SECONDS = 0.2
# A server that breaks down starts again after 2, 4, 8... and then every 60 s. Once it has served
# for longer than that, the next breakdown begins to count from the start.
RETRY_FIRST, RETRY_MAX = 2, 60


def default_server():
    return dict(enabled=False, port=4840, security=["Basic256Sha256_SignAndEncrypt"], allow_anonymous=False)


def validate_server(config):
    if not isinstance(config, dict) or set(config) - set(default_server()):
        raise ValueError(tr("Configuración del servidor OPC UA inválida"))
    for key in ("enabled", "allow_anonymous"):
        if not isinstance(config.get(key, False), bool):
            raise ValueError(tr("Servidor OPC UA: {key} debe ser booleano", key=key))
    port = config.get("port", 4840)
    if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
        raise ValueError(tr("Servidor OPC UA: puerto entre 1 y 65535"))
    security = config.get("security", [])
    if not isinstance(security, list) or not security or set(security) - set(SECURITY):
        raise ValueError(tr("Servidor OPC UA: elige al menos una política de seguridad válida"))


def endpoint(config):
    return f"opc.tcp://0.0.0.0:{config.get('port', 4840)}/abscada"


class OpcUaServer:
    def __init__(self, runtime):
        self.runtime = runtime
        self.config = runtime.project.opcua_server
        self.thread = None
        self.loop = None
        self.ready = threading.Event()
        self.stopping = None
        self.error = ""       # why it is not serving; "" while it is
        self.restarts = 0     # times it has got going again after a breakdown
        self.serving_since = None
        self.served = False   # it has worked at some time
        self.namespace = None
        self.nodes = {}       # tag -> NodeId
        self.internal = None  # CommandServer, while it runs

    # -- lifecycle ---------------------------------------------------------
    def start(self, timeout=20):
        """Return when it serves or its first attempt has failed. It never prevents Runtime from
        supervising the process: ``error`` tells why it is not serving and it goes on trying."""
        self.thread = threading.Thread(target=self._thread, name="abscada-opcua-server", daemon=True)
        self.thread.start()
        self.ready.wait(timeout)

    def stop(self, timeout=5):
        if self.loop and self.stopping and not self.loop.is_closed():
            self.loop.call_soon_threadsafe(self.stopping.set)
        if self.thread:
            self.thread.join(timeout)
            if self.thread.is_alive():
                raise TimeoutError(tr("El servidor OPC UA sigue cerrando"))

    def _thread(self):
        self.loop = asyncio.new_event_loop()
        try:
            self.loop.run_until_complete(self._serve())
        finally:
            self.ready.set()
            self.loop.close()

    async def _serve(self):
        """Serve until ``stop``. A failure, the first start included, is noted and tried again."""
        self.stopping = asyncio.Event()
        delay, audited = 0, None
        while not self.stopping.is_set():
            self.serving_since = None
            try:
                await self._main()
                return
            except Exception as exc:
                reason = str(exc) or type(exc).__name__
                self.error = tr("Servidor OPC UA parado; se reintenta solo: {reason}", reason=reason)
                if self.serving_since is not None and time.monotonic() - self.serving_since > RETRY_MAX:
                    delay, audited = 0, None
                delay = min(2 * delay, RETRY_MAX) if delay else RETRY_FIRST
                log.error("OPC UA server stopped: %s; next attempt in %s s", reason, delay, exc_info=exc if reason != audited else None)
                if reason != audited:   # one line per reason, not per attempt
                    self.runtime.audit("opcua_server_failed", endpoint(self.config), detail=reason)
                    audited = reason
                self.ready.set()
            # Nothing of the attempt that failed goes on beside the next one.
            left = asyncio.all_tasks() - {asyncio.current_task()}
            for task in left:
                task.cancel()
            await asyncio.gather(*left, return_exceptions=True)
            try:
                await asyncio.wait_for(self.stopping.wait(), delay)
            except asyncio.TimeoutError:
                pass

    async def _main(self):
        from asyncua import Server, ua
        from . import pki
        from .opcua_service import Accounts, CommandServer, Orders, Publisher, Services

        project = self.runtime.project
        internal = self.internal = CommandServer(user_manager=Accounts(self.login, self.config.get("allow_anonymous", False)))
        server = Server(iserver=internal)
        await server.init()
        server.set_endpoint(endpoint(self.config))
        server.set_server_name(f"abSCADA · {project.manifest['name']}")
        uri = pki.application_uri(project.root, "server")
        await server.set_application_uri(uri)
        policies = [getattr(ua.SecurityPolicyType, "NoSecurity" if p == "None" else p) for p in self.config["security"]]
        certified = any(p != "None" for p in self.config["security"])
        if certified:
            certificate, key = pki.ensure_own_certificate(project.root, uri, "abSCADA server")
            await server.load_certificate(str(certificate))
            await server.load_private_key(str(key))
        server.set_security_policy(policies, permission_ruleset=Services())
        tokens = [ua.UserNameIdentityToken]
        if self.config.get("allow_anonymous"):
            tokens.append(ua.AnonymousIdentityToken)
        server.set_identity_tokens(tokens)
        root = project.root

        async def validate_client(certificate, _application):
            from asyncua.common.utils import ServiceError
            from cryptography.hazmat.primitives.serialization import Encoding
            der = certificate.public_bytes(Encoding.DER)
            if not pki.is_trusted(root, der):
                pki.reject(root, der)
                self.runtime.audit("opcua_certificate_rejected", pki.fingerprint(der), detail=pki.describe(der)["subject"])
                raise ServiceError(ua.StatusCodes.BadSecurityChecksFailed)
        server.set_certificate_validator(validate_client)

        self.namespace = await server.register_namespace(f"urn:abscada:{project.manifest['name']}")
        await self._build(server)
        publisher = Publisher(server, self.runtime, self.nodes)
        internal.orders = Orders(server, self.runtime, self.nodes, publisher)
        await publisher.publish_changes()   # before listening: the first client already sees it
        async with server:
            self.runtime.audit("opcua_server_start", endpoint(self.config))
            self.serving_since = time.monotonic()
            self.restarts += self.served
            self.served = True
            self.error = ""
            self.ready.set()
            while not self.stopping.is_set():
                await publisher.publish_changes()
                for session in await internal.close_accounts(lambda session: not self._admits(session)):
                    self.runtime.audit("opcua_session_revoked", session.user, session)
                expiry = pki.warn_expiring(project.root, "server") if certified else ""
                if expiry:
                    self.runtime.audit("opcua_certificate_expiring", uri, detail=expiry)
                try:
                    await asyncio.wait_for(self.stopping.wait(), UPDATE_SECONDS)
                except asyncio.TimeoutError:
                    pass
            self.runtime.audit("opcua_server_stop", endpoint(self.config))

    async def _build(self, server):
        from asyncua import ua
        from .opcua_service import VARIANTS
        ns = self.namespace
        top = await server.nodes.objects.add_folder_with_id(ua.NodeId("abSCADA", ns), ua.QualifiedName("abSCADA", ns))
        folders = {"": top}
        for name, tag in sorted(self.runtime.tags.items()):
            parts = name.split(".")
            for depth in range(1, len(parts)):
                path = ".".join(parts[:depth])
                if path not in folders:
                    folders[path] = await folders[".".join(parts[:depth - 1])].add_folder_with_id(
                        ua.NodeId(path + "/", ns), ua.QualifiedName(parts[depth - 1], ns))
            node_id = ua.NodeId(name, ns)
            node = await folders[".".join(parts[:-1])].add_variable_with_id(
                node_id, ua.QualifiedName(parts[-1], ns), ua.Variant(tag["initial"], VARIANTS[tag["type"]]))
            if tag.get("writable"):
                await node.set_writable()
            self.nodes[name] = node_id

    # -- sessions (called on the server's event loop) ------------------------
    def login(self, username, password):
        security = self.runtime.security
        if not security.enabled:
            return None  # no accounts to check: only anonymous read access, if allowed
        if not is_account_name(username):   # it is not an account: do not write down what came
            self.runtime.audit("opcua_login_failed", "", detail=tr("nombre de usuario no válido"))
            return None
        try:
            session = security.login(username, password, machine=True)
        except PermissionError as exc:
            if self.runtime.operations:  # actor = the name tried, as for the HMI login
                self.runtime.operations.audit("opcua_login_failed", username or "", actor=username or "", detail=str(exc))
            return None
        if not self._admits(session):
            self.runtime.audit("opcua_login_denied", session.user, session, tr("sin permiso de acceso OPC UA"))
            return None
        self.runtime.audit("opcua_login", session.user, session)
        return session

    def _admits(self, session):
        """Whether an account may hold a session here. If its file cannot be read just now, the
        sessions stay open: ``permits`` refuses their orders meanwhile."""
        return not self.runtime.security.ended(session) and "opcua" in session.permissions and not session.must_change
