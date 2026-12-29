"""Construcción, firma, empaquetado y envío de documentos electrónicos (factura, nota crédito, nota débito).

Equivale a los controladores Invoice/CreditNote/DebitNote + DocumentTrait del proyecto PHP.
"""

import base64
import io
import zipfile
from dataclasses import dataclass
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from pathlib import Path
from types import SimpleNamespace

from jinja2 import Environment, FileSystemLoader, StrictUndefined, select_autoescape
from lxml import etree
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import models
from app.config import get_settings
from app.dian import COLOMBIA_TZ
from app.dian.certificate import CertificateBundle
from app.dian.soap import DianClient
from app.dian import health as health_codes
from app.dian.codes import CREDIT_NOTE_CONCEPTS, DEBIT_NOTE_CONCEPTS, PROFILE_ID, QR_URL
from app.dian.xades import XadesSigner
from app.schemas import CreditNoteIn, DebitNoteIn, DocumentBase, InvoiceIn, LineIn, NoteBase

PPP = "000"
ZIP_TYPE_DOCUMENT_ID = 6
PAYMENT_FORM_DEFAULT = {"payment_form_id": 1, "payment_method_id": 10}


class UnprocessableError(Exception):
    """Error de validación con el formato de Laravel: {"message": ..., "errors": {campo: [mensajes]}}."""

    def __init__(self, errors: dict[str, list[str]], message: str = "The given data was invalid."):
        super().__init__(message)
        self.message = message
        self.errors = errors


@dataclass(frozen=True)
class DocumentKind:
    type_document_id: int
    root: str
    type_code_tag: str | None
    line_tag: str
    quantity_tag: str
    lines_field: str
    totals_field: str
    totals_node: str
    line_allowance_first: bool
    line_free_indicator: bool
    use_technical_key: bool  # CUFE (factura) vs CUDE (notas)
    concepts: dict | None = None  # conceptos de corrección (DiscrepancyResponse) de las notas

    @property
    def profile_id(self) -> str:
        return PROFILE_ID[self.root]


INVOICE = DocumentKind(1, "Invoice", "InvoiceTypeCode", "InvoiceLine", "InvoicedQuantity", "invoice_lines",
                       "legal_monetary_totals", "LegalMonetaryTotal", True, True, True)
CREDIT_NOTE = DocumentKind(4, "CreditNote", "CreditNoteTypeCode", "CreditNoteLine", "CreditedQuantity",
                           "credit_note_lines", "legal_monetary_totals", "LegalMonetaryTotal", False, True, False,
                           CREDIT_NOTE_CONCEPTS)
DEBIT_NOTE = DocumentKind(5, "DebitNote", None, "DebitNoteLine", "DebitedQuantity", "debit_note_lines",
                          "requested_monetary_totals", "RequestedMonetaryTotal", False, False, False,
                          DEBIT_NOTE_CONCEPTS)


# --------------------------------------------------------------------------- plantillas


def number_format(value, decimals: int = 2) -> str:
    """number_format($v, n, '.', '') de PHP (redondeo half-up)."""
    if value is None or value == "":
        value = 0
    try:
        number = Decimal(str(value))
    except InvalidOperation:
        number = Decimal(0)
    return str(number.quantize(Decimal(1).scaleb(-decimals), rounding=ROUND_HALF_UP))


_env = Environment(
    loader=FileSystemLoader(Path(__file__).parent / "templates"),
    autoescape=select_autoescape(enabled_extensions=("j2",), default=True),
    trim_blocks=True,
    lstrip_blocks=True,
    undefined=StrictUndefined,
)
_env.filters["nf"] = number_format


def render_xml(context: dict) -> bytes:
    raw = _env.get_template("document.xml.j2").render(**context)
    # Igual que DOMDocument con preserveWhiteSpace=false + formatOutput=true.
    parser = etree.XMLParser(remove_blank_text=True, resolve_entities=False, no_network=True)
    root = etree.fromstring(raw.encode("utf-8"), parser)
    return etree.tostring(root.getroottree(), pretty_print=True, xml_declaration=True, encoding="UTF-8", standalone=False)


# --------------------------------------------------------------------------- catálogos


class Catalog:
    def __init__(self, db: Session, errors: dict[str, list[str]]):
        self.db = db
        self.errors = errors

    def get(self, model, value, field: str, default_id: int | None = None):
        if value is None:
            if default_id is None:
                return None
            value = default_id
        obj = self.db.get(model, value)
        if obj is None:
            self.errors.setdefault(field, []).append(f"El {field} seleccionado no es válido.")
        return obj


def _allowance_charge(cat: Catalog, data, field: str, document_level: bool = True):
    multiplier = data.multiplier_factor_numeric
    if multiplier is None:
        try:
            multiplier = (Decimal(data.amount) / Decimal(data.base_amount)) * 100
        except (InvalidOperation, ZeroDivisionError, TypeError):
            multiplier = 0
    return SimpleNamespace(
        charge_indicator="true" if data.charge_indicator else "false",
        # AllowanceChargeReasonCode (tabla 13.3.8) solo se informa a nivel de documento (regla FAQ04)
        discount=cat.get(models.Discount, data.discount_id, f"{field}.discount_id") if document_level else None,
        allowance_charge_reason=data.allowance_charge_reason,
        multiplier_factor_numeric=number_format(multiplier, 2),
        amount=data.amount,
        base_amount=data.base_amount,
    )


def _tax_total(cat: Catalog, data, field: str):
    return SimpleNamespace(
        tax=cat.get(models.Tax, data.tax_id, f"{field}.tax_id"),
        unit_measure=cat.get(models.UnitMeasure, data.unit_measure_id, f"{field}.unit_measure_id"),
        percent=data.percent,
        tax_amount=data.tax_amount,
        taxable_amount=data.taxable_amount,
        base_unit_measure=data.base_unit_measure,
        per_unit_amount=data.per_unit_amount,
        is_fixed_value=data.is_fixed_value,
    )


def _line(cat: Catalog, data: LineIn, field: str):
    return SimpleNamespace(
        unit_measure=cat.get(models.UnitMeasure, data.unit_measure_id, f"{field}.unit_measure_id"),
        type_item_identification=cat.get(
            models.TypeItemIdentification, data.type_item_identification_id, f"{field}.type_item_identification_id"
        ),
        reference_price=cat.get(models.ReferencePrice, data.reference_price_id, f"{field}.reference_price_id"),
        invoiced_quantity=data.invoiced_quantity,
        line_extension_amount=data.line_extension_amount,
        free_of_charge_indicator="true" if data.free_of_charge_indicator else "false",
        description=data.description,
        notes=data.notes,
        code=data.code,
        price_amount=data.price_amount,
        base_quantity=data.base_quantity,
        allowance_charges=[
            _allowance_charge(cat, ac, f"{field}.allowance_charges.{i}", document_level=False)
            for i, ac in enumerate(data.allowance_charges)
        ],
        tax_totals=[_tax_total(cat, tt, f"{field}.tax_totals.{i}") for i, tt in enumerate(data.tax_totals)],
    )


def _tax_level_code(cat: Catalog, ids: list[int], field: str) -> str:
    """cbc:TaxLevelCode: responsabilidades fiscales separadas por ";" (regla FAJ26), p. ej. "O-13;O-15"."""
    codes = []
    for i, liability_id in enumerate(ids):
        liability = cat.get(models.TypeLiability, liability_id, f"{field}.{i}")
        if liability is not None:
            codes.append(liability.code)
    return ";".join(codes)


def _supplier_party(cat: Catalog, user: models.User) -> SimpleNamespace:
    company = user.company
    return SimpleNamespace(
        name=user.name,
        email=user.email,
        company=company,
        tax_level_code=_tax_level_code(cat, company.type_liability_ids or [], "company.type_liability_ids"),
        tax_scheme=company.party_tax_scheme,
    )


def _customer_party(cat: Catalog, c) -> SimpleNamespace:
    # Valores por defecto: persona natural, cédula, Colombia / Cali, R-99-PN y tributo ZZ (No aplica).
    company = SimpleNamespace(
        identification_number=c.identification_number,
        dv=c.dv,
        type_document_identification=cat.get(models.TypeDocumentIdentification, c.type_document_identification_id,
                                             "customer.type_document_identification_id", 3),
        type_organization=cat.get(models.TypeOrganization, c.type_organization_id, "customer.type_organization_id", 2),
        language=cat.get(models.Language, c.language_id, "customer.language_id", 79),
        country=cat.get(models.Country, c.country_id, "customer.country_id", 46),
        municipality=cat.get(models.Municipality, c.municipality_id, "customer.municipality_id", 1006),
        address=c.address,
        phone=c.phone,
        merchant_registration=c.merchant_registration,
    )
    return SimpleNamespace(
        name=c.name,
        email=c.email,
        company=company,
        tax_level_code=_tax_level_code(cat, c.type_liability_ids or [5], "customer.type_liability_ids"),
        tax_scheme=cat.get(models.PartyTaxScheme, c.party_tax_scheme_id, "customer.party_tax_scheme_id", 4),
    )


# --------------------------------------------------------------------------- archivos


def next_file_name(db: Session, company: models.Company, type_document_id: int, extension: str) -> str:
    """Nombre DIAN (numeral 6.7): {prefijo}{NIT 10}{PPP}{AA}{consecutivo 8}{ext}; el consecutivo es anual por tipo."""
    return next_file(db, company, type_document_id, extension)[0]


def next_send_consecutive(db: Session, company: models.Company, type_document_id: int) -> tuple[int, int]:
    """Reserva el siguiente consecutivo anual de archivos de ese tipo. Devuelve (año de dos dígitos, consecutivo)."""
    year = int(datetime.now(COLOMBIA_TZ).strftime("%y"))
    send = db.scalars(
        select(models.Send)
        .where(models.Send.company_id == company.id, models.Send.type_document_id == type_document_id,
               models.Send.year == year)
        .with_for_update()
    ).first()
    if send is None:
        send = models.Send(company_id=company.id, type_document_id=type_document_id, year=year, next_consecutive=1)
        db.add(send)
        db.flush()
    consecutive = send.next_consecutive or 1
    send.next_consecutive = consecutive + 1
    db.flush()
    return year, consecutive


def next_file(db: Session, company: models.Company, type_document_id: int, extension: str) -> tuple[str, int]:
    """Como next_file_name, pero devuelve también el consecutivo usado."""
    type_document = db.get(models.TypeDocument, type_document_id)
    year, consecutive = next_send_consecutive(db, company, type_document_id)
    name = f"{type_document.prefix}{company.identification_number.rjust(10, '0')}{PPP}{year:02d}{str(consecutive).rjust(8, '0')}{extension}"
    return name, consecutive


def store_and_zip(company: models.Company, xml_name: str, zip_name: str, xml: bytes) -> bytes:
    storage = get_settings().storage_path
    xml_path = storage / "xml" / str(company.id) / xml_name
    zip_path = storage / "zip" / str(company.id) / zip_name
    xml_path.parent.mkdir(parents=True, exist_ok=True)
    zip_path.parent.mkdir(parents=True, exist_ok=True)
    xml_path.write_bytes(xml)

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(xml_name, xml)
    data = buffer.getvalue()
    zip_path.write_bytes(data)
    return data


# --------------------------------------------------------------------------- flujo principal


def find_value(data, key: str):
    """Busca la primera ocurrencia de `key` en la respuesta DIAN convertida a dict (xml_to_object)."""
    if isinstance(data, dict):
        if key in data:
            value = data[key]
            return value if isinstance(value, str) else (value.get("_value") if isinstance(value, dict) else None)
        for value in data.values():
            found = find_value(value, key)
            if found is not None:
                return found
    elif isinstance(data, list):
        for item in data:
            found = find_value(item, key)
            if found is not None:
                return found
    return None


def load_certificate(company: models.Company) -> CertificateBundle:
    if company.certificate is None:
        raise UnprocessableError({"certificate": ["El certificado no está configurado."]})
    return CertificateBundle.from_file(company.certificate.path, company.certificate.password)


def dian_client(company: models.Company, cert: CertificateBundle) -> DianClient:
    settings = get_settings()
    url = company.software.url if company.software else settings.dian_default_url
    return DianClient(cert, url, timeout=settings.dian_timeout_seconds, verify=settings.dian_verify_ssl)


def build_document(db: Session, user: models.User, payload: DocumentBase, kind: DocumentKind):
    """Valida contra la base de datos y arma el XML sin firmar. Devuelve (xml, contexto)."""
    company = user.company
    errors: dict[str, list[str]] = {}
    cat = Catalog(db, errors)

    if payload.type_document_id != kind.type_document_id:
        errors.setdefault("type_document_id", []).append(f"El type_document_id debe ser {kind.type_document_id}.")
        raise UnprocessableError(errors)

    resolution = company.resolution_for(kind.type_document_id)
    if resolution is None:
        raise UnprocessableError({"type_document_id": ["La resolución no está configurada."]})
    if not (resolution.from_ <= payload.number <= resolution.to):
        errors.setdefault("number", []).append(f"El number debe estar entre {resolution.from_} y {resolution.to}.")
    if company.software is None:
        errors.setdefault("software", []).append("El software no está configurado.")

    type_document = cat.get(models.TypeDocument, payload.type_document_id, "type_document_id")

    pf = {**PAYMENT_FORM_DEFAULT, **(payload.payment_form.model_dump(exclude_none=True) if payload.payment_form else {})}
    payment_form_row = cat.get(models.PaymentForm, pf["payment_form_id"], "payment_form.payment_form_id")
    payment_method = cat.get(models.PaymentMethod, pf["payment_method_id"], "payment_form.payment_method_id")

    lines_data = getattr(payload, kind.lines_field)
    lines = [_line(cat, ln, f"{kind.lines_field}.{i}") for i, ln in enumerate(lines_data)]
    allowance_charges = [_allowance_charge(cat, ac, f"allowance_charges.{i}") for i, ac in enumerate(payload.allowance_charges)]
    tax_totals = [_tax_total(cat, tt, f"tax_totals.{i}") for i, tt in enumerate(payload.tax_totals)]
    customer = _customer_party(cat, payload.customer)
    supplier = _supplier_party(cat, user)
    if payload.health is not None and (company.type_document_identification.code != "31" or not company.dv):
        # Mecanismo único de validación: el emisor debe estar identificado con NIT y DV (VFE011 / VFE012).
        errors.setdefault("health", []).append(
            "Las facturas del sector salud exigen que la empresa emisora esté identificada con NIT y dígito de "
            "verificación.")

    if errors:
        raise UnprocessableError(errors)

    billing_reference = discrepancy_response = None
    customization_id = company.type_operation.code
    issue_date = payload.date or datetime.now(COLOMBIA_TZ).strftime("%Y-%m-%d")
    health = _health_context(payload.health, issue_date) if payload.health is not None else None
    if health is not None and health.operation_type:
        customization_id = health.operation_type
    if isinstance(payload, NoteBase):
        customization_id = str(payload.customization_id)
        br = payload.billing_reference
        if br is not None:
            billing_reference = SimpleNamespace(number=br.number, uuid=br.uuid, issue_date=br.issue_date,
                                                scheme_name="CUFE-SHA384")
        discrepancy_response = SimpleNamespace(
            reference_id=br.number if br is not None else None,
            code=payload.discrepancy_response_code,
            description=kind.concepts[payload.discrepancy_response_code],
        )

    now = datetime.now(COLOMBIA_TZ)
    next_consecutive = f"{resolution.prefix or ''}{payload.number}"
    context = {
        "kind": kind,
        "company": company,
        "customization_id": customization_id,
        "currency": company.type_currency.code,
        "resolution": resolution,
        "type_document": type_document,
        "next_consecutive": next_consecutive,
        "date": issue_date,
        "time": payload.time or now.strftime("%H:%M:%S"),
        "due_date": getattr(payload, "due_date", None),
        "notes": payload.notes,
        "invoice_period": payload.invoice_period,
        "discrepancy_response": discrepancy_response,
        "supplier_party": supplier,
        "customer_party": customer,
        "payment_form": SimpleNamespace(
            code=payment_form_row.code,
            payment_method_code=payment_method.code,
            payment_due_date=pf.get("payment_due_date"),
        ),
        "allowance_charges": allowance_charges,
        "tax_totals": tax_totals,
        "totals": getattr(payload, kind.totals_field),
        "lines": lines,
        "billing_reference": billing_reference,
        "health": health,
    }
    return render_xml(context), context


def _health_context(data, issue_date: str) -> SimpleNamespace:
    """Datos de la extensión del sector salud y de los PrepaidPayment (Documento Técnico 2, numerales 6 y 7)."""
    h = health_codes
    reason = data.no_contract_reason if not data.contract_number else None
    return SimpleNamespace(
        operation_type=data.operation_type,
        responsible=h.RESPONSIBLE_VALUE,
        act=h.ADMINISTRATIVE_ACT,
        provider_code=data.provider_code,
        modality=SimpleNamespace(code=data.payment_modality, name=h.PAYMENT_MODALITIES[data.payment_modality],
                                 scheme=h.SCHEME_NAMES["MODALIDAD_PAGO"]),
        coverage=SimpleNamespace(code=data.coverage, name=h.COVERAGES[data.coverage][0],
                                 scheme=h.SCHEME_NAMES["COBERTURA_PLAN_BENEFICIOS"]),
        contract_number=data.contract_number,
        policy_number=data.policy_number,
        no_contract=SimpleNamespace(code=reason, name=h.NO_CONTRACT_REASONS[reason],
                                    scheme=h.SCHEME_NAMES["FACTURA_SIN_CONTRATO"]) if reason else None,
        # IDs consecutivos desde 1, uno por concepto (FED061)
        prepaid_payments=[SimpleNamespace(id=i, concept=p.concept, amount=p.amount,
                                          received_date=p.received_date or issue_date)
                          for i, p in enumerate(data.prepaid_payments, start=1)],
    )


def process_document(
    db: Session,
    user: models.User,
    payload: InvoiceIn | CreditNoteIn | DebitNoteIn,
    kind: DocumentKind,
    test_set_id: str | None = None,
) -> dict:
    company = user.company
    xml, context = build_document(db, user, payload, kind)
    resolution = context["resolution"]

    cert = load_certificate(company)
    signer = XadesSigner(
        cert,
        software_id=company.software.identifier,
        pin=company.software.pin,
        technical_key=resolution.technical_key if kind.use_technical_key else None,
        group_of_totals=kind.totals_node,
        qr_base_url=QR_URL.get(company.type_environment.code, QR_URL["2"]),
    )
    signed = signer.sign(xml)

    xml_name = next_file_name(db, company, resolution.type_document_id, ".xml")
    zip_name = next_file_name(db, company, ZIP_TYPE_DOCUMENT_ID, ".zip")
    zip_bytes = store_and_zip(company, xml_name, zip_name, signed.xml)
    zip_base64 = base64.b64encode(zip_bytes).decode("ascii")
    document = models.IssuedDocument(
        company_id=company.id,
        type_document_id=resolution.type_document_id,
        number=context["next_consecutive"],
        uuid=signed.uuid,
        issue_date=context["date"],
        xml_file_name=xml_name,
        zip_file_name=zip_name,
        test_set_id=test_set_id,
    )
    db.add(document)
    db.commit()

    client = dian_client(company, cert)
    file_name = f"{context['next_consecutive']}.xml"
    if test_set_id is None:
        response = client.send_bill_async(file_name, zip_base64)
    else:
        response = client.send_test_set_async(file_name, zip_base64, test_set_id)
    document.zip_key = find_value(response, "ZipKey")
    db.commit()

    return {
        "message": f"{context['type_document'].name} #{context['next_consecutive']} generada con éxito",
        "ResponseDian": response,
        # Compatibilidad con el PHP: el ZIP va codificado dos veces en base64.
        "ZipBase64Bytes": base64.b64encode(zip_base64.encode("ascii")).decode("ascii"),
        "cufe": signed.uuid,
        "xml_file_name": xml_name,
        "zip_file_name": zip_name,
    }
