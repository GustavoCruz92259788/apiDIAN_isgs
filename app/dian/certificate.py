"""Lectura de certificados PKCS#12 (.p12 / .pfx), equivalente a openssl_pkcs12_read en PHP."""

import base64
import hashlib
from dataclasses import dataclass, field
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.hazmat.primitives.serialization import pkcs12

# Nombres cortos que usa OpenSSL (openssl_x509_parse) para los atributos del DN.
_OPENSSL_SHORT_NAMES = {
    "2.5.4.3": "CN",
    "2.5.4.6": "C",
    "2.5.4.7": "L",
    "2.5.4.8": "ST",
    "2.5.4.9": "street",
    "2.5.4.10": "O",
    "2.5.4.11": "OU",
    "2.5.4.5": "serialNumber",
    "2.5.4.4": "SN",
    "2.5.4.42": "GN",
    "2.5.4.12": "title",
    "2.5.4.17": "postalCode",
    "2.5.4.15": "businessCategory",
    "2.5.4.97": "organizationIdentifier",
    "1.2.840.113549.1.9.1": "emailAddress",
    "0.9.2342.19200300.100.1.25": "DC",
    "0.9.2342.19200300.100.1.1": "UID",
}


class CertificateError(Exception):
    pass


@dataclass
class CertificateBundle:
    private_key: rsa.RSAPrivateKey
    certificate: x509.Certificate
    extra_certificates: list[x509.Certificate] = field(default_factory=list)

    @classmethod
    def from_bytes(cls, data: bytes, password: str) -> "CertificateBundle":
        try:
            key, cert, extra = pkcs12.load_key_and_certificates(data, password.encode("utf-8"))
        except ValueError as exc:  # contraseña incorrecta o archivo inválido
            raise CertificateError(f"No fue posible leer el certificado: {exc}") from exc
        if key is None or cert is None:
            raise CertificateError("El archivo PKCS#12 no contiene llave privada y certificado.")
        if not isinstance(key, rsa.RSAPrivateKey):
            raise CertificateError("La llave privada del certificado debe ser RSA.")
        return cls(private_key=key, certificate=cert, extra_certificates=list(extra or []))

    @classmethod
    def from_file(cls, path: str | Path, password: str) -> "CertificateBundle":
        try:
            data = Path(path).read_bytes()
        except OSError as exc:
            raise CertificateError(f"No se encontró el certificado en {path}") from exc
        return cls.from_bytes(data, password)

    def sign_sha256(self, data: bytes) -> bytes:
        return self.private_key.sign(data, padding.PKCS1v15(), hashes.SHA256())

    def sign(self, data: bytes, algorithm: hashes.HashAlgorithm) -> bytes:
        return self.private_key.sign(data, padding.PKCS1v15(), algorithm)


def certificate_base64(cert: x509.Certificate) -> str:
    """DER en base64 sin saltos de línea (equivale a x509Export del PHP)."""
    return base64.b64encode(cert.public_bytes(serialization.Encoding.DER)).decode("ascii")


def certificate_digest(cert: x509.Certificate, hash_name: str = "sha256") -> str:
    der = cert.public_bytes(serialization.Encoding.DER)
    return base64.b64encode(hashlib.new(hash_name, der).digest()).decode("ascii")


def issuer_name(cert: x509.Certificate) -> str:
    """Emisor en orden inverso, 'CN=...,O=...,C=CO', como joinArray(array_reverse(issuer)) del PHP."""
    parts = []
    for rdn in reversed(list(cert.issuer.rdns)):
        for attr in rdn:
            name = _OPENSSL_SHORT_NAMES.get(attr.oid.dotted_string, attr.oid.dotted_string)
            parts.append(f"{name}={attr.value}")
    return ",".join(parts)


def serial_number(cert: x509.Certificate) -> str:
    return str(cert.serial_number)
