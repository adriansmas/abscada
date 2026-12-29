"""OPC UA client connector (asyncua). Reads and writes Value attributes by NodeId.

Security follows the usual OPC UA practice:
- Each project has its own application certificate (pki/own), created on
  first use. The server must trust it (in an S7-1500: TIA Portal > OPC UA > trusted clients,
  or "accept automatically" during commissioning).
- The server certificate is accepted only if an administrator trusted it. The first attempt
  stores it in pki/rejected and fails with a clear message; Studio offers to trust it.
- User names live in the connection; passwords live in the project's secrets.json.

Bindings name a NodeId in the standard string form: ``ns=3;s="Motor_DB"."Speed"``,
``ns=2;i=1001`` or with the namespace URI, ``nsu=http://example.org/UA/;s=Level``. The
namespace URI form survives servers that reorder their namespace table.
"""
from __future__ import annotations

import asyncio
import math
import re
import threading
import time

from .block_reads import describe_chunks
from .protocol_definition import AddressError, AddressNotation, DeviceError, Field, ProtocolDefinition, Uncertain, pack
from .i18n import tr

SECURITY = (
    ("Basic256Sha256_SignAndEncrypt", tr("Basic256Sha256 · firma y cifrado"), ()),
    ("Aes256_Sha256_RsaPss_SignAndEncrypt", tr("Aes256-Sha256-RsaPss · firma y cifrado"), ()),
    ("Aes128_Sha256_RsaOaep_SignAndEncrypt", tr("Aes128-Sha256-RsaOaep · firma y cifrado"), ()),
    ("Basic256Sha256_Sign", "Basic256Sha256 · solo firma", ()),
    ("None", tr("Sin seguridad (solo pruebas)"), ()),
)

_NODE = re.compile(r"^(?:ns=\d+|nsu=[^;]+);(?:i=\d+|s=.+|g=[0-9A-Fa-f-]{36}|b=[A-Za-z0-9+/=]+)$")


def normalize(address, kind):
    if isinstance(address, str):
        return dict(node=address.strip())
    if not isinstance(address, dict):
        raise ValueError(tr("OPC UA necesita el NodeId de la variable"))
    return dict(address)


def check_binding(address, kind, writable):
    if not _NODE.match(address.get("node", "")):
        raise ValueError(tr('NodeId inválido; ejemplos: ns=3;s="DB_Motor"."Velocidad", ns=2;i=1001, nsu=http://…;s=Nivel'))


def describe(address, kind):
    return normalize(address, kind)["node"]


NODE = Field("node", tr("NodeId"), 'ns=3;s="DB".Variable')
DEFINITION = ProtocolDefinition(
    "OPC UA",
    (Field("endpoint", tr("Endpoint"), "opc.tcp://127.0.0.1:4840"),
     Field("security", tr("Seguridad"), "Basic256Sha256_SignAndEncrypt", choices=SECURITY),
     Field("username", tr("Usuario (vacío = anónimo)"), "", optional=True),
     Field("timeout_ms", tr("Timeout (ms)"), 4000, 500, 60000)),
    (NODE,), normalize, check_binding, describe, notation=AddressNotation.of(NODE))

_INTEGERS = {"SByte": "b", "Byte": "B", "Int16": "h", "UInt16": "H", "Int32": "i", "UInt32": "I", "Int64": "q", "UInt64": "Q"}
_REALS = {"Float": "f", "Double": "d"}
# The namespace table is asked for again, at most this often, for a URI that is not in it.
NAMESPACE_RETRY = 10
# Nodes per Read request when the server does not say (OperationLimits/MaxNodesPerRead).
READ_CHUNK = 500
# Answers of a server that takes fewer nodes per request than it was sent.
TOO_MANY = {"BadTooManyOperations", "BadEncodingLimitsExceeded", "BadResponseTooLarge", "BadRequestTooLarge"}
# Service results that concern the node, not the session: only that variable goes bad.
NODE_ERRORS = {"BadNodeIdUnknown", "BadNodeIdInvalid", "BadAttributeIdInvalid", "BadNotReadable",
               "BadNotWritable", "BadUserAccessDenied", "BadTypeMismatch", "BadOutOfRange",
               "BadIndexRangeInvalid", "BadDataEncodingUnsupported", "BadWriteNotSupported"}


async def _cancel_tasks():
    """Finish what asyncua may leave running after a failed connection."""
    tasks = [task for task in asyncio.all_tasks() if task is not asyncio.current_task()]
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)


class OpcUaClient:
    definition = DEFINITION

    def __init__(self, config):
        self.config = config
        self.root = None
        self.loop = None
        self.client = None
        self.nodes = {}
        self.types = {}
        self.limit = READ_CHUNK   # nodes per Read, learnt from the server
        self.thread = self.keep = None
        self.certified = False    # the connection uses the certificate of the project
        self.namespaces, self.namespaces_read = None, 0.0
        self.transport_requests = 0

    def attach(self, project_root):
        self.root = project_root

    # The event loop has its own thread: it keeps the session and the secure channel alive
    # between cycles. A server may drop a session idle for 30 s, and a poll can be slower.
    def _run(self, coroutine, factor=2):
        timeout = self.config.get("timeout_ms", 4000) / 1000
        self.transport_requests += 1
        return asyncio.run_coroutine_threadsafe(asyncio.wait_for(coroutine, timeout * factor), self.loop).result()

    def connect(self):
        if self.root is None:
            raise RuntimeError(tr("Conector OPC UA sin carpeta de proyecto (certificados y contraseñas)"))
        self.loop = asyncio.new_event_loop()
        self.thread = threading.Thread(target=self.loop.run_forever, name="abscada-opcua-client", daemon=True)
        self.thread.start()
        try:
            self._run(self._connect())
        except BaseException:
            self.close()
            raise

    async def _connect(self):
        from asyncua import Client, ua
        from asyncua.crypto import security_policies
        from . import pki
        from .secrets_store import SecretStore, connection_secret_key, secrets_path

        timeout = self.config.get("timeout_ms", 4000) / 1000
        client = Client(self.config["endpoint"], timeout=timeout)
        client.name = "abSCADA"
        client.application_uri = pki.application_uri(self.root, "client")
        client.description = "abSCADA"
        security = self.config.get("security", "Basic256Sha256_SignAndEncrypt")
        if security != "None":
            policy_name, mode_name = security.rsplit("_", 1)
            policy = getattr(security_policies, "SecurityPolicy" + policy_name.replace("_", ""))
            mode = getattr(ua.MessageSecurityMode, mode_name)
            certificate, key = pki.ensure_own_certificate(self.root, client.application_uri, "abSCADA client")
            self.certified = True
            root = self.root

            async def validate(certificate_object, _application):
                from cryptography.hazmat.primitives.serialization import Encoding
                der = certificate_object.public_bytes(Encoding.DER)
                if not pki.is_trusted(root, der):
                    raise pki.UntrustedCertificate(der, pki.reject(root, der))
            client.certificate_validator = validate
            await client.set_security(policy, str(certificate), str(key), mode=mode)
        username = self.config.get("username", "")
        if username:
            password = SecretStore(secrets_path(self.root)).get(connection_secret_key(self.config["id"]))
            if password is None:
                raise PermissionError(tr("Falta la contraseña de esta conexión: introdúcela en Studio (Conexiones)"))
            client.set_user(username)
            client.set_password(password)
        try:
            await client.connect()
        except Exception as exc:
            # asyncua wraps the validator error; surface the trust problem itself.
            cause = exc
            while cause is not None and not isinstance(cause, pki.UntrustedCertificate):
                cause = cause.__cause__ or cause.__context__
            raise cause or exc
        self.client = client
        self.keep = asyncio.create_task(self._keep_session(client))

    async def _keep_session(self, client):
        """asyncua renews the channel but not the session: a small read before it expires."""
        from asyncua import ua
        from . import pki
        state = client.get_node(ua.NodeId(ua.ObjectIds.Server_ServerStatus_State))
        while True:
            if self.certified:
                pki.warn_expiring(self.root, "client")
            await asyncio.sleep(client.session_timeout / 3000)   # ms, as revised by the server
            try:
                await state.read_value()
            except Exception:
                return   # the next cycle finds the connection lost and reports it
            self.transport_requests += 1

    def _node(self, address):
        from asyncua import ua
        text = normalize(address, None)["node"]
        if text not in self.nodes:
            if text.startswith("nsu="):
                uri, _, identifier = text[4:].partition(";")
                node_id = ua.NodeId.from_string(f"ns={self._namespace(uri)};{identifier}")
            else:
                node_id = ua.NodeId.from_string(text)
            self.nodes[text] = self.client.get_node(node_id)
        return self.nodes[text]

    def _namespace(self, uri):
        """Index of a namespace, from one copy of the server's table for every variable."""
        if self.namespaces is None or (uri not in self.namespaces and time.monotonic() - self.namespaces_read >= NAMESPACE_RETRY):
            self.namespaces = self._run(self.client.get_namespace_array())
            self.namespaces_read = time.monotonic()
        if uri not in self.namespaces:
            raise AddressError(tr("El servidor no tiene el espacio de nombres {uri}", uri=uri))
        return self.namespaces.index(uri)

    def _node_error(self, exc):
        """An OPC UA error about the node itself (as AddressError), or None for the session."""
        from asyncua import ua
        if isinstance(exc, AddressError):
            return exc
        if isinstance(exc, ua.UaStatusCodeError):
            name = ua.StatusCode(exc.code).name if hasattr(exc, "code") else type(exc).__name__
            if name in NODE_ERRORS or type(exc).__name__ in NODE_ERRORS:
                return AddressError(tr("OPC UA {name}", name=name if name in NODE_ERRORS else type(exc).__name__))
        return None

    @staticmethod
    def _value(data_value, kind):
        status = data_value.StatusCode
        result = data_value.Value.Value if data_value.Value is not None else None
        if kind == "string" and result is not None and not isinstance(result, str):
            result = getattr(result, "Text", None) or str(result)
        if status.is_good():
            return result
        if status.is_uncertain() and result is not None:
            return Uncertain(result, tr("Calidad OPC UA {name}", name=status.name))
        # The node is wrong, or it is right and its source (a PLC behind the server) gives no data.
        error = AddressError if status.name in NODE_ERRORS else DeviceError
        return error(tr("Calidad OPC UA {name}", name=status.name))

    def read(self, address, kind):
        try:
            node = self._node(address)
            value = self._value(self._run(node.read_data_value()), kind)
        except Exception as exc:
            error = self._node_error(exc)
            if error is None:
                raise
            raise error from None
        if isinstance(value, (AddressError, DeviceError)):
            raise value
        return value

    def prepare_reads(self, requests):
        """One Read service per chunk of nodes, as many as the server takes per request: what it
        publishes in OperationLimits, or less if a first Read of that size is refused."""
        from asyncua import ua
        try:
            limits = self.client.get_node(ua.NodeId(ua.ObjectIds.Server_ServerCapabilities_OperationLimits_MaxNodesPerRead))
            published = int(self._run(limits.read_value()) or 0)
        except (ua.UaStatusCodeError, TypeError, ValueError):
            published = 0   # optional node
        self.limit = min(published, READ_CHUNK) if published > 0 else READ_CHUNK
        indices = list(range(len(requests)))
        if len(indices) > 1:
            self._read_many(requests, indices[:self.limit])
        return [lambda chunk=indices[start:start + self.limit]: self._read_many(requests, chunk)
                for start in range(0, len(indices), self.limit)]

    @classmethod
    def plan_reads(cls, config, requests):
        for address, kind in requests:
            cls.definition.validate_binding(address, kind, False)
        return describe_chunks(len(requests), READ_CHUNK, tr("servicio Read")), \
            [tr("El servidor puede admitir menos nodos por petición")]

    def _read_many(self, requests, chunk):
        result, nodes = {}, []
        for index in chunk:
            try:
                nodes.append((index, self._node(requests[index][0])))
            except Exception as exc:
                error = self._node_error(exc) or (AddressError(str(exc)) if isinstance(exc, ValueError) else None)
                if error is None:
                    raise
                result[index] = error
        while nodes:
            asked = nodes[:self.limit]
            try:
                values = self._run(self.client.read_attributes([node for _, node in asked]))
            except Exception as exc:
                if len(asked) == 1 or type(exc).__name__ not in TOO_MANY:
                    raise
                self.limit = len(asked) // 2   # remembered for every request of the connection
                continue
            for (index, _), data_value in zip(asked, values):
                result[index] = self._value(data_value, requests[index][1])
            nodes = nodes[len(asked):]
        return result

    def _variant(self, address, kind, value):
        """The value in the type of the node, asked to the server once."""
        from asyncua import ua
        key = describe(address, kind)
        if key not in self.types:
            self.types[key] = self._run(self._node(address).read_data_type_as_variant_type())
        name = self.types[key].name
        if name in _INTEGERS:
            value = int(value)
            pack("<" + _INTEGERS[name], value, name)
        elif name in _REALS:
            value = float(value)
            if math.isfinite(value):
                pack("<" + _REALS[name], value, name)
        return ua.Variant(value, self.types[key])

    def write(self, address, kind, value):
        from asyncua import ua
        # No timestamps: many servers (S7-1500 among them) reject writes that carry one.
        try:
            variant = self._variant(address, kind, value)
            self._run(self._node(address).write_data_value(ua.DataValue(variant)))
        except Exception as exc:
            error = self._node_error(exc)
            if error is None:
                raise
            raise error from None

    def close(self):
        loop, self.loop = self.loop, None
        client, self.client = self.client, None
        self.nodes.clear()
        if loop is None:
            return
        try:
            if client is not None:
                timeout = self.config.get("timeout_ms", 4000) / 1000
                asyncio.run_coroutine_threadsafe(asyncio.wait_for(client.disconnect(), timeout), loop).result()
        except Exception:
            pass
        finally:
            asyncio.run_coroutine_threadsafe(_cancel_tasks(), loop).result()
            loop.call_soon_threadsafe(loop.stop)
            self.thread.join()
            loop.close()
