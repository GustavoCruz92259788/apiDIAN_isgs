"""Modelos SQLAlchemy equivalentes a las migraciones de Laravel del proyecto soenac/api-dian."""

from datetime import date, datetime

from sqlalchemy import JSON, BigInteger, Date, DateTime, ForeignKey, Integer, String, UniqueConstraint, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.config import get_settings
from app.database import Base


class TimestampMixin:
    created_at: Mapped[datetime | None] = mapped_column(DateTime, server_default=func.now())
    updated_at: Mapped[datetime | None] = mapped_column(DateTime, server_default=func.now(), onupdate=func.now())


# --------------------------------------------------------------------------- catálogos


class CatalogMixin(TimestampMixin):
    id: Mapped[int] = mapped_column(BigInteger().with_variant(Integer, "sqlite"), primary_key=True)
    name: Mapped[str] = mapped_column(String(255))
    code: Mapped[str] = mapped_column(String(255))


class TypeOrganization(CatalogMixin, Base):
    __tablename__ = "type_organizations"


class Country(CatalogMixin, Base):
    __tablename__ = "countries"


class Department(CatalogMixin, Base):
    __tablename__ = "departments"
    country_id: Mapped[int] = mapped_column(ForeignKey("countries.id", ondelete="CASCADE"))
    country: Mapped[Country] = relationship()


class Municipality(CatalogMixin, Base):
    __tablename__ = "municipalities"
    department_id: Mapped[int] = mapped_column(ForeignKey("departments.id", ondelete="CASCADE"))
    department: Mapped[Department] = relationship(lazy="joined")


class TypeDocumentIdentification(CatalogMixin, Base):
    __tablename__ = "type_document_identifications"


class Tax(CatalogMixin, Base):
    __tablename__ = "taxes"
    description: Mapped[str] = mapped_column(String(255))


class TypeRegime(CatalogMixin, Base):
    """Régimen (04 simple / 05 ordinario). Desde el anexo 1.8 ya no se reporta en el XML."""

    __tablename__ = "type_regimes"


class TypeLiability(CatalogMixin, Base):
    """13.2.6.1 Responsabilidades fiscales (cbc:TaxLevelCode)."""

    __tablename__ = "type_liabilities"


class PartyTaxScheme(CatalogMixin, Base):
    """13.2.6.2 Tributos del grupo PartyTaxScheme del emisor / adquiriente (01, 04, ZA, ZZ)."""

    __tablename__ = "party_tax_schemes"


class PaymentForm(CatalogMixin, Base):
    __tablename__ = "payment_forms"


class PaymentMethod(CatalogMixin, Base):
    __tablename__ = "payment_methods"


class Discount(CatalogMixin, Base):
    __tablename__ = "discounts"


class TypeCurrency(CatalogMixin, Base):
    __tablename__ = "type_currencies"


class UnitMeasure(CatalogMixin, Base):
    __tablename__ = "unit_measures"


class ReferencePrice(CatalogMixin, Base):
    __tablename__ = "reference_prices"


class TypeDocument(CatalogMixin, Base):
    __tablename__ = "type_documents"
    cufe_algorithm: Mapped[str | None] = mapped_column(String(255), nullable=True)
    prefix: Mapped[str] = mapped_column(String(255))


class TypeItemIdentification(CatalogMixin, Base):
    __tablename__ = "type_item_identifications"
    code_agency: Mapped[str | None] = mapped_column(String(255), nullable=True)


class TypeOperation(CatalogMixin, Base):
    __tablename__ = "type_operations"


class TypeEnvironment(CatalogMixin, Base):
    __tablename__ = "type_environments"


class Language(CatalogMixin, Base):
    __tablename__ = "languages"


class PayrollPeriod(CatalogMixin, Base):
    """Nómina electrónica, tabla 5.5.1."""

    __tablename__ = "payroll_periods"


class TypeContract(CatalogMixin, Base):
    """Nómina electrónica, tabla 5.5.2."""

    __tablename__ = "type_contracts"


class TypeWorker(CatalogMixin, Base):
    """Nómina electrónica, tabla 5.5.3."""

    __tablename__ = "type_workers"


class SubTypeWorker(CatalogMixin, Base):
    """Nómina electrónica, tabla 5.5.4."""

    __tablename__ = "sub_type_workers"


# --------------------------------------------------------------------------- entidades


class User(TimestampMixin, Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(BigInteger().with_variant(Integer, "sqlite"), primary_key=True)
    name: Mapped[str] = mapped_column(String(255))
    email: Mapped[str] = mapped_column(String(255), unique=True)
    password: Mapped[str] = mapped_column(String(255))
    # sha256 del token entregado al cliente (mismo esquema que el guard "token" con hash de Laravel).
    api_token: Mapped[str | None] = mapped_column(String(80), unique=True, nullable=True)

    company: Mapped["Company"] = relationship(back_populates="user", uselist=False, cascade="all, delete-orphan")


class Company(TimestampMixin, Base):
    __tablename__ = "companies"

    id: Mapped[int] = mapped_column(BigInteger().with_variant(Integer, "sqlite"), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    identification_number: Mapped[str] = mapped_column(String(255), unique=True)
    dv: Mapped[str | None] = mapped_column(String(1), nullable=True)
    language_id: Mapped[int] = mapped_column(ForeignKey("languages.id"))
    party_tax_scheme_id: Mapped[int] = mapped_column(ForeignKey("party_tax_schemes.id"))
    type_environment_id: Mapped[int] = mapped_column(ForeignKey("type_environments.id"))
    type_operation_id: Mapped[int] = mapped_column(ForeignKey("type_operations.id"))
    type_document_identification_id: Mapped[int] = mapped_column(ForeignKey("type_document_identifications.id"))
    country_id: Mapped[int] = mapped_column(ForeignKey("countries.id"))
    type_currency_id: Mapped[int] = mapped_column(ForeignKey("type_currencies.id"))
    type_organization_id: Mapped[int] = mapped_column(ForeignKey("type_organizations.id"))
    type_regime_id: Mapped[int | None] = mapped_column(ForeignKey("type_regimes.id"), nullable=True)
    # ids de type_liabilities; se reportan en cbc:TaxLevelCode separados por ";" (p. ej. "O-13;O-15")
    type_liability_ids: Mapped[list[int]] = mapped_column(JSON)
    municipality_id: Mapped[int] = mapped_column(ForeignKey("municipalities.id"))
    merchant_registration: Mapped[str] = mapped_column(String(255))
    address: Mapped[str] = mapped_column(String(255))
    phone: Mapped[str] = mapped_column(String(255))

    user: Mapped[User] = relationship(back_populates="company")
    software: Mapped["Software | None"] = relationship(uselist=False, cascade="all, delete-orphan")
    payroll_software: Mapped["PayrollSoftware | None"] = relationship(uselist=False, cascade="all, delete-orphan")
    certificate: Mapped["Certificate | None"] = relationship(uselist=False, cascade="all, delete-orphan")
    resolutions: Mapped[list["Resolution"]] = relationship(cascade="all, delete-orphan")

    language: Mapped[Language] = relationship()
    party_tax_scheme: Mapped[PartyTaxScheme] = relationship()
    type_environment: Mapped[TypeEnvironment] = relationship()
    type_operation: Mapped[TypeOperation] = relationship()
    type_document_identification: Mapped[TypeDocumentIdentification] = relationship()
    country: Mapped[Country] = relationship()
    type_currency: Mapped[TypeCurrency] = relationship()
    type_organization: Mapped[TypeOrganization] = relationship()
    municipality: Mapped[Municipality] = relationship()

    def resolution_for(self, type_document_id: int) -> "Resolution | None":
        return next((r for r in self.resolutions if r.type_document_id == type_document_id), None)

    def to_dict(self) -> dict:
        return {
            c: getattr(self, c)
            for c in (
                "id", "user_id", "identification_number", "dv", "language_id", "party_tax_scheme_id",
                "type_environment_id", "type_operation_id", "type_document_identification_id", "country_id",
                "type_currency_id", "type_organization_id", "type_regime_id", "type_liability_ids", "municipality_id",
                "merchant_registration", "address", "phone", "created_at", "updated_at",
            )
        }


class Software(TimestampMixin, Base):
    __tablename__ = "software"

    id: Mapped[int] = mapped_column(BigInteger().with_variant(Integer, "sqlite"), primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id", ondelete="CASCADE"))
    identifier: Mapped[str] = mapped_column(String(255))
    pin: Mapped[str] = mapped_column(String(255))
    url: Mapped[str] = mapped_column(String(255))

    def to_dict(self) -> dict:
        return {"id": self.id, "identifier": self.identifier, "pin": self.pin, "url": self.url,
                "created_at": self.created_at, "updated_at": self.updated_at}


class PayrollSoftware(TimestampMixin, Base):
    """Software de nómina electrónica. La DIAN lo habilita aparte del de facturación, con su propio ambiente."""

    __tablename__ = "payroll_software"

    id: Mapped[int] = mapped_column(BigInteger().with_variant(Integer, "sqlite"), primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id", ondelete="CASCADE"), unique=True)
    identifier: Mapped[str] = mapped_column(String(255))
    pin: Mapped[str] = mapped_column(String(255))
    url: Mapped[str] = mapped_column(String(255))
    type_environment_id: Mapped[int] = mapped_column(ForeignKey("type_environments.id"))

    type_environment: Mapped[TypeEnvironment] = relationship()

    def to_dict(self) -> dict:
        return {"id": self.id, "identifier": self.identifier, "pin": self.pin, "url": self.url,
                "type_environment_id": self.type_environment_id,
                "created_at": self.created_at, "updated_at": self.updated_at}


class Certificate(TimestampMixin, Base):
    __tablename__ = "certificates"

    id: Mapped[int] = mapped_column(BigInteger().with_variant(Integer, "sqlite"), primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id", ondelete="CASCADE"))
    name: Mapped[str] = mapped_column(String(255))
    password: Mapped[str] = mapped_column(String(255))

    @property
    def path(self):
        return get_settings().storage_path / "certificates" / self.name

    def to_dict(self) -> dict:
        # La contraseña no se devuelve en las respuestas (el proyecto PHP sí la exponía).
        return {"id": self.id, "name": self.name, "created_at": self.created_at, "updated_at": self.updated_at}


class Resolution(TimestampMixin, Base):
    __tablename__ = "resolutions"

    id: Mapped[int] = mapped_column(BigInteger().with_variant(Integer, "sqlite"), primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id", ondelete="CASCADE"))
    type_document_id: Mapped[int] = mapped_column(ForeignKey("type_documents.id"))
    prefix: Mapped[str | None] = mapped_column(String(4), nullable=True)
    resolution: Mapped[str | None] = mapped_column(String(255), nullable=True)
    resolution_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    technical_key: Mapped[str | None] = mapped_column(String(255), nullable=True)
    from_: Mapped[int] = mapped_column("from", BigInteger)
    to: Mapped[int] = mapped_column(BigInteger)
    date_from: Mapped[date | None] = mapped_column(Date, nullable=True)
    date_to: Mapped[date | None] = mapped_column(Date, nullable=True)

    type_document: Mapped[TypeDocument] = relationship(lazy="joined")

    def to_dict(self) -> dict:
        return {
            "id": self.id, "type_document_id": self.type_document_id, "prefix": self.prefix,
            "resolution": self.resolution, "resolution_date": self.resolution_date,
            "technical_key": self.technical_key, "from": self.from_, "to": self.to,
            "date_from": self.date_from, "date_to": self.date_to,
            "created_at": self.created_at, "updated_at": self.updated_at,
        }


class Send(TimestampMixin, Base):
    """Consecutivos de nombres de archivo por empresa / tipo de documento / año."""

    __tablename__ = "sends"
    __table_args__ = (UniqueConstraint("company_id", "type_document_id", "year"),)

    id: Mapped[int] = mapped_column(BigInteger().with_variant(Integer, "sqlite"), primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id", ondelete="CASCADE"))
    type_document_id: Mapped[int] = mapped_column(ForeignKey("type_documents.id"))
    year: Mapped[int] = mapped_column(Integer)
    next_consecutive: Mapped[int] = mapped_column(BigInteger, default=1)


class IssuedDocument(TimestampMixin, Base):
    """Documento electrónico generado y enviado (factura, notas, nómina y ajustes de nómina)."""

    __tablename__ = "documents"

    id: Mapped[int] = mapped_column(BigInteger().with_variant(Integer, "sqlite"), primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id", ondelete="CASCADE"), index=True)
    type_document_id: Mapped[int] = mapped_column(ForeignKey("type_documents.id"))
    number: Mapped[str] = mapped_column(String(50))  # prefijo + número (cbc:ID)
    uuid: Mapped[str] = mapped_column(String(96), index=True)  # CUFE, CUDE o CUNE
    issue_date: Mapped[str] = mapped_column(String(10))
    xml_file_name: Mapped[str] = mapped_column(String(100))
    zip_file_name: Mapped[str] = mapped_column(String(100))
    zip_key: Mapped[str | None] = mapped_column(String(100), nullable=True)  # trackId devuelto por SendBillAsync
    test_set_id: Mapped[str | None] = mapped_column(String(100), nullable=True)
    attached_document_file_name: Mapped[str | None] = mapped_column(String(100), nullable=True)

    type_document: Mapped[TypeDocument] = relationship(lazy="joined")

    @property
    def xml_path(self):
        return get_settings().storage_path / "xml" / str(self.company_id) / self.xml_file_name


class MailSettings(TimestampMixin, Base):
    """Servidor SMTP propio de la empresa para enviar los documentos al adquiriente."""

    __tablename__ = "mail_settings"

    id: Mapped[int] = mapped_column(BigInteger().with_variant(Integer, "sqlite"), primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id", ondelete="CASCADE"), unique=True)
    host: Mapped[str] = mapped_column(String(255))
    port: Mapped[int] = mapped_column(Integer)
    username: Mapped[str | None] = mapped_column(String(255), nullable=True)
    password: Mapped[str | None] = mapped_column(String(255), nullable=True)
    security: Mapped[str] = mapped_column(String(10))
    from_address: Mapped[str] = mapped_column(String(255))
    from_name: Mapped[str | None] = mapped_column(String(255), nullable=True)

    def to_dict(self) -> dict:
        # La contraseña no se devuelve.
        return {"host": self.host, "port": self.port, "username": self.username, "security": self.security,
                "from_address": self.from_address, "from_name": self.from_name,
                "created_at": self.created_at, "updated_at": self.updated_at}


class EmailLog(TimestampMixin, Base):
    """Intento de envío de un documento por correo (enviado o fallido)."""

    __tablename__ = "email_logs"

    id: Mapped[int] = mapped_column(BigInteger().with_variant(Integer, "sqlite"), primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id", ondelete="CASCADE"), index=True)
    document_id: Mapped[int] = mapped_column(ForeignKey("documents.id", ondelete="CASCADE"), index=True)
    recipients: Mapped[list[str]] = mapped_column(JSON)
    subject: Mapped[str] = mapped_column(String(500))
    attachment_name: Mapped[str] = mapped_column(String(100))
    status: Mapped[str] = mapped_column(String(10))  # sent | failed
    error: Mapped[str | None] = mapped_column(String(1000), nullable=True)


class Log(TimestampMixin, Base):
    __tablename__ = "logs"

    id: Mapped[int] = mapped_column(BigInteger().with_variant(Integer, "sqlite"), primary_key=True)
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=True)
    payload: Mapped[dict] = mapped_column(JSON().with_variant(JSONB, "postgresql"))
