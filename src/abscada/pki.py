"""OPC UA application certificates and trust lists, saved with the project. No Qt.

    <project>/pki/own/        the project's certificate (DER) and private key (PEM, 0600)
    <project>/pki/trusted/    peer certificates the administrator accepted
    <project>/pki/rejected/   peers that tried to connect and were not trusted yet

They travel with the project, as in TIA Portal: a copy on another PC keeps the identity
the PLCs already trust. The application URI is derived from the project folder name, not
from the host, for the same reason. An unknown peer is never trusted automatically: its
certificate lands in ``rejected`` and an administrator moves it to ``trusted``.
Version 0.5.0b2 kept all this in ``runtime/pki``; it moves the first time it is used.
"""
from __future__ import annotations

import datetime
import hashlib
import logging
import os
import re
import shutil
import socket
import time
from pathlib import Path
from .i18n import tr

log = logging.getLogger("abscada.pki")

PKI = ("own", "trusted", "rejected")
# Rejected certificates kept for review. Anyone who reaches the port can present new ones: the
# oldest make room, so nobody fills the disk of the station.
REJECTED_MAX = 100
# The project's certificates are announced this long before they expire. They are never renewed
# on their own: every PLC and client would stop trusting the project at once.
EXPIRY_NOTICE_DAYS = 90
_WARN_EVERY = 24 * 3600
_warned = {}


def pki_root(project_root):
    root = Path(project_root) / "pki"
    legacy = Path(project_root) / "runtime" / "pki"
    if legacy.is_dir() and not root.exists():
        shutil.move(str(legacy), str(root))
    return root


def application_uri(project_root, role):
    name = re.sub(r"[^a-z0-9._-]+", "-", Path(project_root).resolve().name.lower()).strip("-") or "proyecto"
    return f"urn:abscada:{name}:{role}"


def certificate_uri(der: bytes) -> str:
    from cryptography import x509
    certificate = x509.load_der_x509_certificate(der)
    try:
        names = certificate.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    except x509.ExtensionNotFound:
        return ""
    uris = names.get_values_for_type(x509.UniformResourceIdentifier)
    return uris[0] if uris else ""


def fingerprint(der: bytes) -> str:
    return hashlib.sha1(der, usedforsecurity=False).hexdigest().upper()  # OPC UA tools show SHA-1 thumbprints


def ensure_own_certificate(project_root, uri, common_name, years=5):
    """Return (certificate_path, key_path), creating a self-signed pair the first time."""
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

    own = pki_root(project_root) / "own"
    role = uri.rsplit(":", 1)[-1]
    certificate_path, key_path = own / f"{role}.der", own / f"{role}.pem"
    # A renamed project folder means a new application URI: the old certificate no longer matches it.
    if certificate_path.exists() and key_path.exists() and certificate_uri(certificate_path.read_bytes()) == uri:
        return certificate_path, key_path
    own.mkdir(parents=True, exist_ok=True)
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    host = socket.gethostname()
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, common_name),
                      x509.NameAttribute(NameOID.ORGANIZATION_NAME, "abSCADA")])
    now = datetime.datetime.now(datetime.timezone.utc)
    certificate = (
        x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=5))
        .not_valid_after(now + datetime.timedelta(days=365 * years))
        .add_extension(x509.SubjectAlternativeName([x509.UniformResourceIdentifier(uri), x509.DNSName(host)]), critical=False)
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(x509.KeyUsage(digital_signature=True, content_commitment=True, key_encipherment=True,
                                     data_encipherment=True, key_agreement=False, key_cert_sign=True, crl_sign=False,
                                     encipher_only=False, decipher_only=False), critical=True)
        .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH, ExtendedKeyUsageOID.CLIENT_AUTH]), critical=False)
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
        .sign(key, hashes.SHA256())
    )
    # Readable only by its owner from the first byte.
    key_path.unlink(missing_ok=True)
    with open(os.open(key_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600), "wb") as file:
        file.write(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.TraditionalOpenSSL,
                                     serialization.NoEncryption()))
    certificate_path.write_bytes(certificate.public_bytes(serialization.Encoding.DER))
    return certificate_path, key_path


def own_certificates(project_root, now=None):
    """The project's certificates, as ``describe`` plus ``role`` ("client" or "server"),
    ``path``, ``days_left`` (negative once expired) and ``expiring`` (to be renewed)."""
    from cryptography import x509
    now = now or datetime.datetime.now(datetime.timezone.utc)
    result = []
    for path in sorted((pki_root(project_root) / "own").glob("*.der")):
        der = path.read_bytes()
        days = (x509.load_der_x509_certificate(der).not_valid_after_utc - now).days
        result.append(dict(describe(der), role=path.stem, path=path, days_left=days, expiring=days < EXPIRY_NOTICE_DAYS))
    return result


def expiry_message(info):
    """What to tell the operator about one of ``own_certificates``, or ""."""
    if not info["expiring"]:
        return ""
    role = tr("cliente") if info["role"] == "client" else tr("servidor")
    if info["days_left"] < 0:
        return tr("El certificado OPC UA de {role} caducó el {date}: renuévalo y acéptalo en los demás equipos", role=role, date=info["valid_until"][:10])
    return tr("El certificado OPC UA de {role} caduca el {date} (quedan {days} días): planifica su renovación",
              role=role, date=info["valid_until"][:10], days=info["days_left"])


def warn_expiring(project_root, role, now=None):
    """Log the expiry of one certificate, once a day at most. Cheap enough to call in a loop.
    Returns the message when it is time to give it, or ""."""
    key = (str(project_root), role)
    if key in _warned and time.monotonic() - _warned[key] < _WARN_EVERY:
        return ""
    _warned[key] = time.monotonic()
    message = next((expiry_message(info) for info in own_certificates(project_root, now) if info["role"] == role), "")
    if message:
        log.warning("%s", message)
    return message


def renew_own_certificate(project_root, role):
    """Replace the certificate of one role ("client" or "server") by a new one with the same
    application URI, on request of an administrator and with the project stopped. The old pair
    is kept in pki/own/previous. The other devices must trust the new one before it works."""
    if role not in ("client", "server"):
        raise ValueError(role)
    own = pki_root(project_root) / "own"
    previous = own / "previous"
    for suffix in (".der", ".pem"):
        path = own / (role + suffix)
        if path.exists():
            previous.mkdir(parents=True, exist_ok=True)
            os.replace(path, previous / path.name)
    _warned.pop((str(project_root), role), None)
    certificate, _ = ensure_own_certificate(project_root, application_uri(project_root, role), f"abSCADA {role}")
    return certificate


def folder(project_root, name):
    path = pki_root(project_root) / name
    path.mkdir(parents=True, exist_ok=True)
    return path


def is_trusted(project_root, der: bytes) -> bool:
    return any(p.read_bytes() == der for p in folder(project_root, "trusted").glob("*.der"))


def reject(project_root, der: bytes) -> Path:
    path = folder(project_root, "rejected") / f"{fingerprint(der)}.der"
    if not path.exists():
        for old in sorted(path.parent.glob("*.der"), key=lambda p: p.stat().st_mtime)[:-(REJECTED_MAX - 1)]:
            old.unlink(missing_ok=True)
        path.write_bytes(der)
    return path


def trust(project_root, der: bytes) -> Path:
    path = folder(project_root, "trusted") / f"{fingerprint(der)}.der"
    path.write_bytes(der)
    (folder(project_root, "rejected") / path.name).unlink(missing_ok=True)
    return path


def describe(der: bytes) -> dict:
    from cryptography import x509
    certificate = x509.load_der_x509_certificate(der)
    try:
        uris = certificate.extensions.get_extension_for_class(x509.SubjectAlternativeName).value \
            .get_values_for_type(x509.UniformResourceIdentifier)
    except x509.ExtensionNotFound:
        uris = []
    return dict(subject=certificate.subject.rfc4514_string(), uri=", ".join(uris), fingerprint=fingerprint(der),
                valid_until=certificate.not_valid_after_utc.isoformat())


def listing(project_root, name):
    return [dict(describe(p.read_bytes()), path=p) for p in sorted(folder(project_root, name).glob("*.der"))]


class UntrustedCertificate(ConnectionError):
    def __init__(self, der, path):
        self.der, self.path = der, path
        info = describe(der)
        super().__init__(tr("Certificado del servidor no confiable ({subject}, huella {info_fingerprint_16}…). Revísalo y acéptalo en la conexión para continuar.", subject=info['subject'], info_fingerprint_16=info['fingerprint'][:16]))
