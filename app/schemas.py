"""Esquemas de entrada (equivalentes a los FormRequest de Laravel).

Las validaciones "exists:tabla,id" se hacen contra la base de datos en app/documents/builder.py
y en los routers, devolviendo 422 con el mismo formato de errores de Laravel.
"""

from decimal import Decimal
from typing import Annotated, ClassVar, Literal

from pydantic import BaseModel, BeforeValidator, ConfigDict, EmailStr, Field, StringConstraints, model_validator

from app.dian import health as health_codes
from app.dian.codes import (
    CREDIT_NOTE_CONCEPTS,
    CREDIT_NOTE_VOID_CONCEPT,
    DEBIT_NOTE_CONCEPTS,
    OPERATIONS_WITH_REFERENCE,
)


def _to_str(value):
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, Decimal)):
        return str(value)
    return value


def digits(min_len: int, max_len: int | None = None):
    max_len = min_len if max_len is None else max_len
    return Annotated[str, BeforeValidator(_to_str), StringConstraints(pattern=rf"^\d{{{min_len},{max_len}}}$")]


DateStr = Annotated[str, StringConstraints(pattern=r"^\d{4}-\d{2}-\d{2}$")]
TimeStr = Annotated[str, StringConstraints(pattern=r"^\d{2}:\d{2}:\d{2}$")]


class Schema(BaseModel):
    model_config = ConfigDict(extra="ignore")


# Campos del API PHP (anexo 2019) que cambiaron de significado con el anexo 1.9.
LEGACY_PARTY_FIELDS = {
    "tax_id": "fue reemplazado por party_tax_scheme_id (tabla 13.2.6.2: 1=01 IVA, 2=04 INC, 3=ZA, 4=ZZ)",
    "type_liability_id": "fue reemplazado por type_liability_ids, una lista de responsabilidades fiscales "
    "(tabla 13.2.6.1: 1=O-13, 2=O-15, 3=O-23, 4=O-47, 5=R-99-PN)",
}


def _reject_legacy_fields(data):
    if isinstance(data, dict):
        used = [f"{k} {msg}" for k, msg in LEGACY_PARTY_FIELDS.items() if k in data]
        if used:
            raise ValueError("; ".join(used))
    return data


# --------------------------------------------------------------------------- configuración


class ConfigurationIn(Schema):
    language_id: int | None = None
    party_tax_scheme_id: int | None = None  # por defecto 1 (01 IVA)
    type_environment_id: int | None = None
    type_operation_id: int | None = None
    type_document_identification_id: int
    country_id: int | None = None
    type_currency_id: int | None = None
    type_organization_id: int
    type_regime_id: int | None = None  # ya no se reporta en el XML (anexo 1.8+)
    type_liability_ids: Annotated[list[int], Field(min_length=1)]
    business_name: str
    municipality_id: int
    merchant_registration: str
    address: str
    phone: digits(7, 10)
    email: EmailStr

    @model_validator(mode="before")
    @classmethod
    def reject_legacy(cls, data):
        return _reject_legacy_fields(data)


class SoftwareIn(Schema):
    id: str
    pin: digits(5)
    url: Annotated[str, StringConstraints(pattern=r"^https?://")] | None = None


class CertificateIn(Schema):
    certificate: str
    password: str


class ResolutionIn(Schema):
    type_document_id: int
    prefix: Annotated[str, StringConstraints(max_length=4)] | None = None
    resolution: int | None = None
    resolution_date: DateStr | None = None
    technical_key: str | None = None
    from_: int = Field(alias="from")
    to: int
    date_from: DateStr | None = None
    date_to: DateStr | None = None

    model_config = ConfigDict(populate_by_name=True, extra="ignore")

    @model_validator(mode="after")
    def _rules(self):
        if self.to < self.from_ + 1:
            raise ValueError(f"El campo to debe ser mayor o igual a {self.from_ + 1}.")
        if self.type_document_id == 1:
            missing = [f for f in ("resolution", "resolution_date", "technical_key", "date_from", "date_to") if getattr(self, f) is None]
            if missing:
                raise ValueError(f"Para facturas (type_document_id=1) son obligatorios: {', '.join(missing)}.")
        if self.date_from and self.date_to and self.date_to <= self.date_from:
            raise ValueError("date_to debe ser posterior a date_from.")
        return self


class EnvironmentIn(Schema):
    type_environment_id: int


# --------------------------------------------------------------------------- documentos


class CustomerIn(Schema):
    """Adquiriente. Para consumidor final: identification_number 222222222222, documento 13 (id 3),
    name "consumidor final"; los valores por defecto ya son R-99-PN y tributo ZZ."""

    identification_number: digits(1, 15)
    dv: digits(1) | None = None
    type_document_identification_id: int | None = None
    type_organization_id: int | None = None
    language_id: int | None = None
    country_id: int | None = None
    municipality_id: int | None = None
    type_regime_id: int | None = None  # ya no se reporta en el XML (anexo 1.8+)
    party_tax_scheme_id: int | None = None  # por defecto 4 (ZZ No aplica)
    type_liability_ids: list[int] | None = None  # por defecto [5] (R-99-PN)
    name: str
    phone: digits(7, 10)
    address: str
    email: EmailStr
    merchant_registration: str | None = None

    @model_validator(mode="before")
    @classmethod
    def reject_legacy(cls, data):
        return _reject_legacy_fields(data)


class PaymentFormIn(Schema):
    payment_form_id: int | None = None
    payment_method_id: int | None = None
    payment_due_date: DateStr | None = None
    # Se acepta por compatibilidad con el PHP, pero ya no se usa: alimentaba cac:PaymentTerms, que no está en el anexo.
    duration_measure: digits(1, 3) | None = None

    @model_validator(mode="after")
    def _credit(self):
        if self.payment_form_id == 2 and self.payment_due_date is None:
            raise ValueError("payment_due_date es obligatorio para pago a crédito (payment_form_id=2, regla FAN04).")
        return self


class AllowanceChargeIn(Schema):
    """Cargo/descuento a nivel de documento."""

    charge_indicator: bool
    discount_id: int | None = None
    allowance_charge_reason: str
    multiplier_factor_numeric: Decimal | None = None
    amount: Decimal
    base_amount: Decimal

    @model_validator(mode="after")
    def _discount(self):
        if not self.charge_indicator and self.discount_id is None:
            raise ValueError("discount_id es obligatorio cuando charge_indicator es false.")
        return self


class LineAllowanceChargeIn(Schema):
    """Cargo/descuento a nivel de línea."""

    charge_indicator: bool
    discount_id: int | None = None
    allowance_charge_reason: str
    multiplier_factor_numeric: Decimal | None = None
    amount: Decimal
    base_amount: Decimal | None = None

    @model_validator(mode="after")
    def _rules(self):
        if not self.charge_indicator and self.base_amount is None:
            raise ValueError("base_amount es obligatorio cuando charge_indicator es false.")
        if self.charge_indicator and self.multiplier_factor_numeric is None:
            raise ValueError("multiplier_factor_numeric es obligatorio cuando charge_indicator es true.")
        return self


FIXED_VALUE_TAX_ID = 10  # INC Bolsas (código 22): siempre es un valor fijo por unidad


class TaxTotalIn(Schema):
    """Tributo. Porcentual: percent + taxable_amount (base). Nominal (valor fijo por unidad, p. ej. bolsas,
    combustibles): per_unit_amount + base_unit_measure + unit_measure_id, y taxable_amount = número de
    unidades tributadas (regla FAS05: TaxableAmount es obligatorio en ambos casos)."""

    tax_id: int
    percent: Decimal | None = None
    tax_amount: Decimal
    taxable_amount: Decimal
    unit_measure_id: int | None = None
    per_unit_amount: Decimal | None = None
    base_unit_measure: Decimal | None = None

    @property
    def is_fixed_value(self) -> bool:
        return self.tax_id == FIXED_VALUE_TAX_ID or self.per_unit_amount is not None

    @model_validator(mode="after")
    def _rules(self):
        if self.is_fixed_value:
            missing = [f for f in ("unit_measure_id", "per_unit_amount", "base_unit_measure") if getattr(self, f) is None]
            if missing:
                raise ValueError(f"Para un tributo de valor fijo por unidad son obligatorios: {', '.join(missing)}.")
        elif self.percent is None:
            raise ValueError("percent es obligatorio para tributos porcentuales.")
        return self


class MonetaryTotalIn(Schema):
    line_extension_amount: Decimal
    tax_exclusive_amount: Decimal
    tax_inclusive_amount: Decimal
    allowance_total_amount: Decimal
    charge_total_amount: Decimal
    pre_paid_amount: Decimal | None = None
    payable_amount: Decimal


class LineIn(Schema):
    unit_measure_id: int
    invoiced_quantity: Decimal
    line_extension_amount: Decimal
    free_of_charge_indicator: bool
    reference_price_id: int | None = None
    allowance_charges: list[LineAllowanceChargeIn] = []
    tax_totals: list[TaxTotalIn] = []
    # Notas de la línea (cbc:Note); en salud, p. ej. el detalle de un mismo CUPS con distinta descripción.
    notes: list[Annotated[str, StringConstraints(min_length=1, max_length=500)]] = []
    description: str
    code: str
    type_item_identification_id: int
    price_amount: Decimal
    base_quantity: Decimal

    @model_validator(mode="after")
    def _free(self):
        if self.free_of_charge_indicator and self.reference_price_id is None:
            raise ValueError("reference_price_id es obligatorio cuando free_of_charge_indicator es true.")
        return self


class BillingReferenceIn(Schema):
    number: str
    uuid: Annotated[str, StringConstraints(min_length=96, max_length=96)]
    issue_date: DateStr


class InvoicePeriodIn(Schema):
    start_date: DateStr
    end_date: DateStr
    # Opcionales (cbc:StartTime / cbc:EndTime). En salud, hora del primer y último servicio (Res. 948, art. 12).
    start_time: TimeStr | None = None
    end_time: TimeStr | None = None

    @model_validator(mode="after")
    def _order(self):
        if (self.end_date, self.end_time or "") < (self.start_date, self.start_time or ""):
            raise ValueError("El fin del periodo debe ser igual o posterior al inicio.")
        return self


class HealthPrepaidPaymentIn(Schema):
    """Recaudo acreditado o reportado (cac:PrepaidPayment). concept: tabla SISPRO conceptoRecaudo."""

    concept: Literal["01", "02", "03", "04"]  # 01 copago, 02 cuota moderadora, 03 pagos compartidos, 04 anticipo
    amount: Annotated[Decimal, Field(ge=0)]
    received_date: DateStr | None = None  # por defecto, la fecha de emisión


class HealthIn(Schema):
    """Campos del sector salud (Resolución 948 de 2026, Documento Técnico 2 v001)."""

    # Solo en facturas: SS-CUFE, SS-CUDE, SS-POS, SS-SNum, SS-Reporte o SS-SinAporte. Las notas usan 20 / 30.
    operation_type: str | None = None
    provider_code: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9]{1,20}$")]  # REPS / IPSnoREPS
    payment_modality: str  # tabla modalidadPago
    coverage: str  # tabla coberturaPlan
    contract_number: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9-]{1,100}$")] | None = None  # CUCON
    policy_number: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9-]{1,100}$")] | None = None
    no_contract_reason: str | None = None  # tabla facturaSinContrato; obligatorio si no hay contrato
    prepaid_payments: list[HealthPrepaidPaymentIn] = []

    @model_validator(mode="after")
    def _rules(self):
        h = health_codes
        if self.payment_modality not in h.PAYMENT_MODALITIES:
            raise ValueError(f"payment_modality debe ser uno de {sorted(h.PAYMENT_MODALITIES)} (tabla modalidadPago).")
        if self.coverage not in h.COVERAGES:
            raise ValueError(f"coverage debe ser uno de {sorted(h.COVERAGES)} (tabla coberturaPlan).")
        _, modalities, concepts = h.COVERAGES[self.coverage]
        if modalities and self.payment_modality not in modalities:
            raise ValueError(f"La cobertura {self.coverage} solo admite las modalidades de pago {sorted(modalities)}.")
        if self.contract_number and self.policy_number:
            raise ValueError("Informe contract_number o policy_number, no ambos (Documento Técnico 2, numeral 6).")
        if self.contract_number:
            if self.no_contract_reason:
                raise ValueError("no_contract_reason solo se informa cuando no hay número de contrato.")
        elif self.no_contract_reason not in h.NO_CONTRACT_REASONS:
            raise ValueError("Sin contract_number, no_contract_reason es obligatorio y debe ser uno de "
                             f"{sorted(h.NO_CONTRACT_REASONS)} (tabla facturaSinContrato).")
        seen = [p.concept for p in self.prepaid_payments]
        if len(seen) != len(set(seen)):
            raise ValueError("Solo puede haber un prepaid_payment por concepto (regla FED061).")
        not_allowed = sorted(c for c in set(seen) if concepts and c not in concepts)
        if not_allowed:
            raise ValueError(f"La cobertura {self.coverage} no admite los conceptos de recaudo {not_allowed}.")
        return self

    @property
    def prepaid_total(self) -> Decimal:
        return sum((p.amount for p in self.prepaid_payments), Decimal(0))


def _check_prepaid_total(health: HealthIn, totals: "MonetaryTotalIn", field: str) -> None:
    if not health.prepaid_payments:
        return
    if totals.pre_paid_amount is None or totals.pre_paid_amount != health.prepaid_total:
        raise ValueError(f"{field}.pre_paid_amount debe ser igual a la suma de health.prepaid_payments "
                         f"({health.prepaid_total}).")


class DocumentBase(Schema):
    type_document_id: int
    number: int
    date: DateStr | None = None
    time: TimeStr | None = None
    notes: list[Annotated[str, StringConstraints(min_length=1, max_length=500)]] = []
    invoice_period: InvoicePeriodIn | None = None
    customer: CustomerIn
    payment_form: PaymentFormIn | None = None
    allowance_charges: list[AllowanceChargeIn] = []
    tax_totals: list[TaxTotalIn] = []
    health: HealthIn | None = None  # factura / nota del sector salud


class InvoiceIn(DocumentBase):
    type_document_id: int = Field(json_schema_extra={"enum": [1]})
    due_date: DateStr | None = None
    legal_monetary_totals: MonetaryTotalIn
    invoice_lines: Annotated[list[LineIn], Field(min_length=1)]

    @model_validator(mode="after")
    def _health_rules(self):
        if self.health is None:
            return self
        h = health_codes
        if self.health.operation_type == h.COLLECTION_OPERATION:
            raise ValueError("SS-Recaudo (factura al usuario por el pago moderador) aún no está soportado: requiere "
                             "los grupos Person y de mandante que este API no genera.")
        valid = sorted(h.CREDITING_OPERATIONS | h.INFORMATIVE_OPERATIONS)
        if self.health.operation_type not in valid:
            raise ValueError(f"health.operation_type es obligatorio en facturas y debe ser uno de {valid}.")
        if self.invoice_period is None:
            raise ValueError("invoice_period es obligatorio en facturas del sector salud (VFE020 / VFE021).")
        _check_prepaid_total(self.health, self.legal_monetary_totals, "legal_monetary_totals")
        return self


class NoteBase(DocumentBase):
    """Reglas comunes de notas crédito/débito (CustomizationID, BillingReference, DiscrepancyResponse)."""

    billing_reference: BillingReferenceIn | None = None
    # Concepto de corrección (tabla 13.2.4 para NC, 13.2.5 para ND); la descripción se toma de la tabla.
    discrepancy_response_code: int

    concepts: ClassVar[dict[int, str]] = {}

    @model_validator(mode="after")
    def _note_rules(self):
        if self.discrepancy_response_code not in self.concepts:
            raise ValueError(f"discrepancy_response_code debe ser uno de {sorted(self.concepts)}.")
        if self.health is not None:
            if self.health.operation_type is not None:
                raise ValueError("En notas no se usa health.operation_type: el tipo de operación es customization_id.")
            if self.customization_id not in health_codes.NOTE_OPERATIONS:
                raise ValueError("En el sector salud las notas solo pueden ser con referencia a factura "
                                 "(customization_id 20 o 30).")
            if self.invoice_period is None:
                raise ValueError("invoice_period es obligatorio en notas del sector salud (VCN019 / VDN017).")
        if self.customization_id in OPERATIONS_WITH_REFERENCE:
            if self.billing_reference is None:
                raise ValueError(f"billing_reference es obligatorio con customization_id={self.customization_id}.")
        else:
            if self.billing_reference is not None:
                raise ValueError(
                    f"customization_id={self.customization_id} es para notas sin referencia a factura: "
                    "no envíe billing_reference."
                )
            if self.invoice_period is None:
                raise ValueError(
                    f"invoice_period es obligatorio con customization_id={self.customization_id} "
                    "(notas sin referencia deben informar el periodo que afectan)."
                )
        return self


class CreditNoteIn(NoteBase):
    type_document_id: int = Field(json_schema_extra={"enum": [4]})
    customization_id: Literal[20, 22] = 20
    legal_monetary_totals: MonetaryTotalIn
    credit_note_lines: Annotated[list[LineIn], Field(min_length=1)]

    concepts: ClassVar[dict[int, str]] = CREDIT_NOTE_CONCEPTS

    @model_validator(mode="after")
    def _no_prepaid(self):
        if self.health is not None and self.health.prepaid_payments:
            raise ValueError("Las notas crédito no admiten prepaid_payments (UBL 2.1 CreditNote no tiene PrepaidPayment).")
        return self

    @model_validator(mode="after")
    def _void_rule(self):
        if self.customization_id == 22 and self.discrepancy_response_code == CREDIT_NOTE_VOID_CONCEPT:
            raise ValueError("Con notas crédito sin referencia (22) no se puede anular facturas (regla CBF03a).")
        return self


class DebitNoteIn(NoteBase):
    type_document_id: int = Field(json_schema_extra={"enum": [5]})
    customization_id: Literal[30, 32] = 30
    requested_monetary_totals: MonetaryTotalIn
    debit_note_lines: Annotated[list[LineIn], Field(min_length=1)]

    concepts: ClassVar[dict[int, str]] = DEBIT_NOTE_CONCEPTS

    @model_validator(mode="after")
    def _health_prepaid(self):
        if self.health is not None:
            _check_prepaid_total(self.health, self.requested_monetary_totals, "requested_monetary_totals")
        return self


class AttachedDocumentIn(Schema):
    """Si no se envía, el ApplicationResponse se consulta a la DIAN con GetStatus usando el CUFE/CUDE."""

    application_response: str | None = None  # XML del ApplicationResponse de la DIAN en base64
    include_pdf: bool = True  # incluir el PDF de la representación gráfica en el ZIP para el adquiriente


class LogoIn(Schema):
    logo: str  # imagen PNG, JPEG, GIF o WebP en base64 (máximo 2 MB)


class MailSettingsIn(Schema):
    """Servidor SMTP de la empresa para enviar los documentos al adquiriente."""

    host: Annotated[str, StringConstraints(min_length=1, max_length=255)]
    port: Annotated[int, Field(ge=1, le=65535)] = 587
    username: str | None = None
    password: str | None = None
    security: Literal["starttls", "ssl", "none"] = "starttls"
    from_address: EmailStr
    from_name: str | None = None


class SendEmailIn(AttachedDocumentIn):
    """Si no se indica `to`, se usa el correo del adquiriente informado en el documento."""

    to: list[EmailStr] | None = None
    cc: list[EmailStr] = []
