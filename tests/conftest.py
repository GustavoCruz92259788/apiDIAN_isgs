"""Las pruebas corren sobre SQLite temporal; en producción se usa PostgreSQL (DATABASE_URL)."""

import os
import secrets
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

_TMP = Path(tempfile.mkdtemp(prefix="apidian-tests-"))
# TEST_DATABASE_URL permite correrlas sobre un PostgreSQL vacío y desechable: crean y modifican datos.
os.environ["DATABASE_URL"] = os.environ.get("TEST_DATABASE_URL") or f"sqlite:///{(_TMP / 'test.db').as_posix()}"
os.environ["STORAGE_PATH"] = str(_TMP / "storage")

import pytest  # noqa: E402
from cryptography import x509  # noqa: E402
from cryptography.hazmat.primitives import hashes, serialization  # noqa: E402
from cryptography.hazmat.primitives.asymmetric import rsa  # noqa: E402
from cryptography.hazmat.primitives.serialization import pkcs12  # noqa: E402
from cryptography.x509.oid import NameOID  # noqa: E402

from app.database import Base, SessionLocal, engine  # noqa: E402
from app.seed import seed_catalogs  # noqa: E402

P12_PASSWORD = "clave-prueba"


def _name(cn: str) -> x509.Name:
    return x509.Name([
        x509.NameAttribute(NameOID.COUNTRY_NAME, "CO"),
        x509.NameAttribute(NameOID.ORGANIZATION_NAME, "Entidad Certificadora de Prueba"),
        x509.NameAttribute(NameOID.ORGANIZATIONAL_UNIT_NAME, "Pruebas"),
        x509.NameAttribute(NameOID.COMMON_NAME, cn),
    ])


@pytest.fixture(scope="session")
def p12_bytes() -> bytes:
    """Certificado de prueba con cadena (CA + firmante) para ejercitar los extracerts.

    Seriales cortos: libxml2 no valida xs:integer de más de ~24 dígitos (los certificados reales sí los
    tienen y la DIAN los acepta), lo que daría un falso error en la validación XSD de las pruebas.
    """
    now = datetime.now(timezone.utc)
    ca_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    ca = (
        x509.CertificateBuilder().subject_name(_name("CA Prueba")).issuer_name(_name("CA Prueba"))
        .public_key(ca_key.public_key()).serial_number(secrets.randbits(62) + 1)
        .not_valid_before(now - timedelta(days=1)).not_valid_after(now + timedelta(days=365))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .sign(ca_key, hashes.SHA256())
    )
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    cert = (
        x509.CertificateBuilder().subject_name(_name("Empresa de Prueba SAS")).issuer_name(ca.subject)
        .public_key(key.public_key()).serial_number(secrets.randbits(62) + 1)
        .not_valid_before(now - timedelta(days=1)).not_valid_after(now + timedelta(days=365))
        .sign(ca_key, hashes.SHA256())
    )
    return pkcs12.serialize_key_and_certificates(
        b"empresa", key, cert, [ca], serialization.BestAvailableEncryption(P12_PASSWORD.encode())
    )


@pytest.fixture(scope="session", autouse=True)
def database():
    Base.metadata.create_all(engine)
    with SessionLocal() as db:
        seed_catalogs(db)
    yield
