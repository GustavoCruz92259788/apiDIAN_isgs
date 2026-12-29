"""Construcción, firma y envío de la nómina individual y su nota de ajuste.

El XML de nómina no es UBL (solo la firma usa ext:UBLExtensions), así que se arma aparte de la factura. Las tablas
ACCRUED_* y DEDUCTION_* describen cada concepto una sola vez: campo del JSON, atributos del XML y qué valores suman.
"""

import base64
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal

from lxml import etree
from sqlalchemy.orm import Session

from app import models
from app.config import get_settings
from app.dian import COLOMBIA_TZ
from app.dian.codes import QR_URL
from app.dian.soap import DianClient
from app.dian.xades import XadesSigner
from app.documents.builder import (ZIP_TYPE_DOCUMENT_ID, Catalog, UnprocessableError, find_value, load_certificate,
                                   next_send_consecutive, store_and_zip)
from app.payroll import codes
from app.payroll.schemas import Accrued, Deductions, PayrollAdjustmentIn, PayrollIn

EXT = "urn:oasis:names:specification:ubl:schema:xsd:CommonExtensionComponents-2"
XSI = "http://www.w3.org/2001/XMLSchema-instance"
_NSMAP = {
    "xs": XSI,  # así lo declara el ejemplo de la caja de herramientas de la DIAN
    "ds": "http://www.w3.org/2000/09/xmldsig#",
    "ext": EXT,
    "xades": "http://uri.etsi.org/01903/v1.3.2#",
    "xades141": "http://uri.etsi.org/01903/v1.4.1#",
    "xsi": XSI,
}

# --------------------------------------------------------------------------- conceptos


@dataclass(frozen=True)
class Group:
    """Lista del JSON -> <Contenedor><Elemento .../></Contenedor>."""

    field: str
    container: str | None
    element: str
    attributes: tuple[tuple[str, str], ...]  # (campo del JSON, atributo del XML)
    amounts: tuple[str, ...]  # campos que suman al total
    text: bool = False  # el valor va como texto del elemento y no como atributo


_RANGE = (("start_date", "FechaInicio"), ("end_date", "FechaFin"))
_DAYS = (*_RANGE, ("quantity", "Cantidad"))
_OVERTIME = (("start_time", "HoraInicio"), ("end_time", "HoraFin"), ("quantity", "Cantidad"),
             ("percentage", "Porcentaje"), ("payment", "Pago"))

# En el orden que exige el XSD.
ACCRUED_GROUPS = (
    *(Group(f"{name}s", f"{name}s", name, _OVERTIME, ("payment",)) for name in codes.OVERTIME_PERCENTAGES),
    Group("common_vacation", "Vacaciones", "VacacionesComunes", (*_DAYS, ("payment", "Pago")), ("payment",)),
    Group("paid_vacation", "Vacaciones", "VacacionesCompensadas", (("quantity", "Cantidad"), ("payment", "Pago")),
          ("payment",)),
    Group("service_bonus", None, "Primas", (("quantity", "Cantidad"), ("payment", "Pago"), ("paymentNS", "PagoNS")),
          ("payment", "paymentNS")),
    Group("severance", None, "Cesantias",
          (("payment", "Pago"), ("percentage", "Porcentaje"), ("interest_payment", "PagoIntereses")),
          ("payment", "interest_payment")),
    Group("work_disabilities", "Incapacidades", "Incapacidad", (*_DAYS, ("type", "Tipo"), ("payment", "Pago")),
          ("payment",)),
    Group("maternity_leave", "Licencias", "LicenciaMP", (*_DAYS, ("payment", "Pago")), ("payment",)),
    Group("paid_leave", "Licencias", "LicenciaR", (*_DAYS, ("payment", "Pago")), ("payment",)),
    Group("non_paid_leave", "Licencias", "LicenciaNR", _DAYS, ()),
    Group("bonuses", "Bonificaciones", "Bonificacion",
          (("salary_bonus", "BonificacionS"), ("non_salary_bonus", "BonificacionNS")),
          ("salary_bonus", "non_salary_bonus")),
    Group("aid", "Auxilios", "Auxilio",
          (("salary_assistance", "AuxilioS"), ("non_salary_assistance", "AuxilioNS")),
          ("salary_assistance", "non_salary_assistance")),
    Group("legal_strike", "HuelgasLegales", "HuelgaLegal", _DAYS, ()),
    Group("other_concepts", "OtrosConceptos", "OtroConcepto",
          (("description_concept", "DescripcionConcepto"), ("salary_concept", "ConceptoS"),
           ("non_salary_concept", "ConceptoNS")), ("salary_concept", "non_salary_concept")),
    Group("compensations", "Compensaciones", "Compensacion",
          (("ordinary_compensation", "CompensacionO"), ("extraordinary_compensation", "CompensacionE")),
          ("ordinary_compensation", "extraordinary_compensation")),
    Group("epctv_bonuses", "BonoEPCTVs", "BonoEPCTV",
          (("paymentS", "PagoS"), ("paymentNS", "PagoNS"), ("salary_food_payment", "PagoAlimentacionS"),
           ("non_salary_food_payment", "PagoAlimentacionNS")),
          ("paymentS", "paymentNS", "salary_food_payment", "non_salary_food_payment")),
    Group("commissions", "Comisiones", "Comision", (), ("commission",), True),
    Group("third_party_payments", "PagosTerceros", "PagoTercero", (), ("third_party_payment",), True),
    Group("advances", "Anticipos", "Anticipo", (), ("advance",), True),
)
ACCRUED_VALUES = (("endowment", "Dotacion"), ("sustenance_support", "ApoyoSost"), ("telecommuting", "Teletrabajo"),
                  ("withdrawal_bonus", "BonifRetiro"), ("compensation", "Indemnizacion"), ("refund", "Reintegro"))
TRANSPORT = (("transportation_allowance", "AuxilioTransporte"), ("salary_viatics", "ViaticoManuAlojS"),
             ("non_salary_viatics", "ViaticoManuAlojNS"))

DEDUCTION_GROUPS = (
    Group("labor_union", "Sindicatos", "Sindicato", (("percentage", "Porcentaje"), ("deduction", "Deduccion")),
          ("deduction",)),
    Group("sanctions", "Sanciones", "Sancion", (("public_sanction", "SancionPublic"), ("private_sanction", "SancionPriv")),
          ("public_sanction", "private_sanction")),
    Group("orders", "Libranzas", "Libranza", (("description", "Descripcion"), ("deduction", "Deduccion")),
          ("deduction",)),
    Group("third_party_payments", "PagosTerceros", "PagoTercero", (), ("third_party_payment",), True),
    Group("advances", "Anticipos", "Anticipo", (), ("advance",), True),
    Group("other_deductions", "OtrasDeducciones", "OtraDeduccion", (), ("other_deduction",), True),
)
DEDUCTION_VALUES = (("voluntary_pension", "PensionVoluntaria"), ("withholding_at_source", "RetencionFuente"),
                    ("afc", "AFC"), ("cooperative", "Cooperativa"), ("tax_liens", "EmbargoFiscal"),
                    ("supplementary_plan", "PlanComplementarios"), ("education", "Educacion"), ("refund", "Reintegro"),
                    ("debt", "Deuda"))


def _sum_groups(data, groups: tuple[Group, ...]) -> Decimal:
    return sum((getattr(item, amount) or Decimal(0) for group in groups for item in getattr(data, group.field)
                for amount in group.amounts), Decimal(0))


def _sum_fields(data, fields) -> Decimal:
    return sum((getattr(data, field) or Decimal(0) for field in fields), Decimal(0))


def accrued_sum(data: Accrued) -> Decimal:
    return (data.salary + _sum_fields(data, [f for f, _ in (*TRANSPORT, *ACCRUED_VALUES)])
            + _sum_groups(data, ACCRUED_GROUPS))


def deductions_sum(data: Deductions) -> Decimal:
    fields = ["eps_deduction", "pension_deduction", "fondosp_deduction_SP", "fondosp_deduction_sub",
              *(f for f, _ in DEDUCTION_VALUES)]
    return _sum_fields(data, fields) + _sum_groups(data, DEDUCTION_GROUPS)


# --------------------------------------------------------------------------- XML


def _text(value) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, datetime):
        return value.isoformat(timespec="seconds")
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, Decimal):
        return f"{value:.2f}"
    return str(value)


class _Writer:
    """Agrega elementos en el espacio de nombres del documento, omitiendo los atributos vacíos (None)."""

    def __init__(self, namespace: str):
        self.namespace = namespace

    def add(self, parent, tag: str, attributes=(), text=None):
        element = etree.SubElement(parent, f"{{{self.namespace}}}{tag}")
        for name, value in attributes:
            if value is not None:
                element.set(name, _text(value))
        if text is not None:
            element.text = _text(text)
        return element

    def groups(self, parent, data, groups: tuple[Group, ...]):
        containers = {}
        for group in groups:
            for item in getattr(data, group.field):
                target = parent
                if group.container:
                    if group.container not in containers:
                        containers[group.container] = self.add(parent, group.container)
                    target = containers[group.container]
                if group.text:
                    self.add(target, group.element, text=getattr(item, group.amounts[0]))
                    continue
                attributes = []
                for field, attribute in group.attributes:
                    value = getattr(item, field)
                    if value is None and field == "percentage":
                        value = codes.OVERTIME_PERCENTAGES[group.element]
                    attributes.append((attribute, value))
                self.add(target, group.element, attributes)

    def values(self, parent, data, fields):
        for field, tag in fields:
            value = getattr(data, field)
            if value is not None:
                self.add(parent, tag, text=value)


@dataclass
class BuiltPayroll:
    xml: bytes
    number: str
    cune: str
    issue_date: str


def build_payroll(db: Session, user: models.User, payload: PayrollIn | PayrollAdjustmentIn) -> BuiltPayroll:
    """Valida contra la base de datos y arma el XML sin firmar, con el CUNE ya calculado."""
    company = user.company
    software = company.payroll_software
    adjustment = isinstance(payload, PayrollAdjustmentIn)
    delete = adjustment and payload.type_note == codes.NOTE_DELETE
    xml_type = codes.XML_TYPE_ADJUSTMENT if adjustment else codes.XML_TYPE_PAYROLL
    errors: dict[str, list[str]] = {}

    if software is None:
        errors["payroll_software"] = ["El software de nómina no está configurado (PUT /ubl2.1/config/payroll-software)."]
    if company.type_document_identification.code != "31" or not company.dv:
        errors["company"] = ["El empleador debe estar identificado con NIT y dígito de verificación."]
    rows = None if delete else _check_payment_data(Catalog(db, errors), payload)
    if errors:
        raise UnprocessableError(errors)

    now = datetime.now(COLOMBIA_TZ)
    issue_date = payload.date or now.strftime("%Y-%m-%d")
    issue_time = f"{payload.time or now.strftime('%H:%M:%S')}-05:00"
    environment = software.type_environment.code
    if delete:
        accrued = deductions = total = "0.00"
        worker_document = "0"
    else:
        accrued = _text(payload.accrued.accrued_total)
        deductions = _text(payload.deductions.deductions_total)
        total = _text(payload.accrued.accrued_total - payload.deductions.deductions_total)
        worker_document = payload.worker.identification_number
    cune = codes.cune(payload.number, issue_date, issue_time, accrued, deductions, total,
                      company.identification_number, worker_document, xml_type, software.pin, environment)

    namespace = codes.NAMESPACE[xml_type]
    w = _Writer(namespace)
    root_name = "NominaIndividualDeAjuste" if adjustment else "NominaIndividual"
    root = etree.Element(f"{{{namespace}}}{root_name}", nsmap={None: namespace, **_NSMAP})
    root.set("SchemaLocation", "")
    root.set(f"{{{XSI}}}schemaLocation", f"{namespace} {root_name}ElectronicaXSD.xsd")
    extensions = etree.SubElement(root, f"{{{EXT}}}UBLExtensions")
    extension = etree.SubElement(extensions, f"{{{EXT}}}UBLExtension")
    etree.SubElement(extension, f"{{{EXT}}}ExtensionContent")  # aquí va la firma

    body = root
    if adjustment:
        w.add(root, "TipoNota", text=payload.type_note)
        body = w.add(root, codes.NOTE_TYPES[payload.type_note])
        predecessor = payload.predecessor
        w.add(body, "EliminandoPredecesor" if delete else "ReemplazandoPredecesor", [
            ("NumeroPred", predecessor.predecessor_number), ("CUNEPred", predecessor.predecessor_cune),
            ("FechaGenPred", predecessor.predecessor_issue_date)])
    elif payload.novelty and payload.novelty.novelty:
        w.add(body, "Novedad", [("CUNENov", payload.novelty.uuidnov)], text=True)

    if not delete:
        period = payload.period
        w.add(body, "Periodo", [
            ("FechaIngreso", period.admision_date), ("FechaRetiro", period.retirement_date),
            ("FechaLiquidacionInicio", period.settlement_start_date),
            ("FechaLiquidacionFin", period.settlement_end_date),
            ("TiempoLaborado", period.worked_time or codes.worked_time(
                period.admision_date, min(period.retirement_date or date.max, period.settlement_end_date))),
            ("FechaGen", issue_date)])
    w.add(body, "NumeroSecuenciaXML", [
        ("CodigoTrabajador", None if delete else payload.worker_code), ("Prefijo", payload.prefix or None),
        ("Consecutivo", payload.consecutive), ("Numero", payload.number)])

    municipality = company.municipality
    place = [("Pais", company.country.code), ("DepartamentoEstado", municipality.department.code),
             ("MunicipioCiudad", municipality.code)]
    issuer = [("RazonSocial", user.name), ("NIT", company.identification_number), ("DV", company.dv)]
    w.add(body, "LugarGeneracionXML", [*place, ("Idioma", codes.LANGUAGE)])
    w.add(body, "ProveedorXML", [
        *issuer, ("SoftwareID", software.identifier),
        ("SoftwareSC", codes.software_security_code(software.identifier, software.pin, payload.number))])
    w.add(body, "CodigoQR", text=QR_URL.get(environment, QR_URL["2"]) + cune)
    general = [("Version", codes.VERSION[xml_type]), ("Ambiente", environment), ("TipoXML", xml_type), ("CUNE", cune),
               ("EncripCUNE", codes.CUNE_ALGORITHM), ("FechaGen", issue_date), ("HoraGen", issue_time)]
    if not delete:
        general += [("PeriodoNomina", rows["period"].code), ("TipoMoneda", "COP")]
    w.add(body, "InformacionGeneral", general)
    for note in payload.notes:
        w.add(body, "Notas", text=note)
    w.add(body, "Empleador", [*issuer, *place, ("Direccion", company.address)])
    if not delete:
        _payment_data(w, body, payload, rows, accrued, deductions, total)

    # Se serializa y se vuelve a leer al firmar, para que los digests correspondan a los bytes finales.
    xml = etree.tostring(root, pretty_print=True, xml_declaration=True, encoding="UTF-8", standalone=False)
    return BuiltPayroll(xml, payload.number, cune, issue_date)


def _check_payment_data(cat: Catalog, payload) -> dict:
    """Catálogos y totales de una nómina o de un ajuste por reemplazo."""
    worker, errors = payload.worker, cat.errors
    rows = {
        "period": cat.get(models.PayrollPeriod, payload.payroll_period_id, "payroll_period_id"),
        "type": cat.get(models.TypeWorker, worker.type_worker_id, "worker.type_worker_id"),
        "sub_type": cat.get(models.SubTypeWorker, worker.sub_type_worker_id, "worker.sub_type_worker_id"),
        "id_type": cat.get(models.TypeDocumentIdentification, worker.type_document_identification_id,
                           "worker.type_document_identification_id"),
        "municipality": cat.get(models.Municipality, worker.municipality_id, "worker.municipality_id"),
        "contract": cat.get(models.TypeContract, worker.type_contract_id, "worker.type_contract_id"),
        "method": cat.get(models.PaymentMethod, payload.payment.payment_method_id, "payment.payment_method_id"),
    }
    if rows["id_type"] is not None and rows["id_type"].code not in codes.WORKER_IDENTIFICATION_CODES:
        errors.setdefault("worker.type_document_identification_id", []).append(
            f"El anexo de nómina no admite el tipo de documento {rows['id_type'].name}.")

    for field, declared, calculated in (
        ("accrued.accrued_total", payload.accrued.accrued_total, accrued_sum(payload.accrued)),
        ("deductions.deductions_total", payload.deductions.deductions_total, deductions_sum(payload.deductions)),
    ):
        if abs(declared - calculated) > codes.TOTAL_TOLERANCE:
            errors.setdefault(field, []).append(f"El total informado ({declared:.2f}) no corresponde a la suma de los "
                                                f"conceptos ({calculated:.2f}).")
    if payload.deductions.deductions_total > payload.accrued.accrued_total:
        errors.setdefault("deductions.deductions_total", []).append(
            "Las deducciones superan los devengados y la DIAN no admite un comprobante negativo.")
    return rows


def _payment_data(w: _Writer, body, payload, rows: dict, accrued: str, deductions: str, total: str) -> None:
    worker, payment = payload.worker, payload.payment
    department = rows["municipality"].department
    w.add(body, "Trabajador", [
        ("TipoTrabajador", rows["type"].code), ("SubTipoTrabajador", rows["sub_type"].code),
        ("AltoRiesgoPension", worker.high_risk_pension), ("TipoDocumento", rows["id_type"].code),
        ("NumeroDocumento", worker.identification_number), ("PrimerApellido", worker.surname),
        ("SegundoApellido", worker.second_surname), ("PrimerNombre", worker.first_name),
        ("OtrosNombres", worker.middle_name), ("LugarTrabajoPais", department.country.code),
        ("LugarTrabajoDepartamentoEstado", department.code), ("LugarTrabajoMunicipioCiudad", rows["municipality"].code),
        ("LugarTrabajoDireccion", worker.address), ("SalarioIntegral", worker.integral_salary),
        ("TipoContrato", rows["contract"].code), ("Sueldo", worker.salary), ("CodigoTrabajador", payload.worker_code)])
    w.add(body, "Pago", [
        ("Forma", codes.PAYMENT_FORM), ("Metodo", rows["method"].code), ("Banco", payment.bank_name),
        ("TipoCuenta", payment.account_type), ("NumeroCuenta", payment.account_number)])
    dates = w.add(body, "FechasPagos")
    for item in payload.payment_dates:
        w.add(dates, "FechaPago", text=item.payment_date)

    data = payload.accrued
    node = w.add(body, "Devengados")
    w.add(node, "Basico", [("DiasTrabajados", data.worked_days), ("SueldoTrabajado", data.salary)])
    transport = [(attribute, getattr(data, field)) for field, attribute in TRANSPORT]
    if any(value is not None for _, value in transport):
        w.add(node, "Transporte", transport)
    w.groups(node, data, ACCRUED_GROUPS)
    w.values(node, data, ACCRUED_VALUES)

    data = payload.deductions
    node = w.add(body, "Deducciones")
    w.add(node, "Salud", [("Porcentaje", data.eps_percentage), ("Deduccion", data.eps_deduction)])
    w.add(node, "FondoPension", [("Porcentaje", data.pension_percentage), ("Deduccion", data.pension_deduction)])
    solidarity = [("Porcentaje", data.fondosp_percentage), ("DeduccionSP", data.fondosp_deduction_SP),
                  ("PorcentajeSub", data.fondosp_sub_percentage), ("DeduccionSub", data.fondosp_deduction_sub)]
    if any(value is not None for _, value in solidarity):
        w.add(node, "FondoSP", solidarity)
    w.groups(node, data, DEDUCTION_GROUPS)
    w.values(node, data, DEDUCTION_VALUES)

    if payload.rounding is not None:
        w.add(body, "Redondeo", text=payload.rounding)
    w.add(body, "DevengadosTotal", text=accrued)
    w.add(body, "DeduccionesTotal", text=deductions)
    w.add(body, "ComprobanteTotal", text=total)


# --------------------------------------------------------------------------- envío


def file_names(db: Session, company: models.Company, type_document_id: int) -> tuple[str, str]:
    """Nombres del XML y del ZIP (numerales 3.3 a 3.5): {prefijo}{NIT 10}{AA}{consecutivo anual, 8 hexadecimales}."""
    nit = company.identification_number.rjust(10, "0")
    prefix = db.get(models.TypeDocument, type_document_id).prefix
    year, consecutive = next_send_consecutive(db, company, type_document_id)
    _, zip_consecutive = next_send_consecutive(db, company, ZIP_TYPE_DOCUMENT_ID)
    return f"{prefix}{nit}{year:02d}{consecutive:08X}.xml", f"z{nit}{year:02d}{zip_consecutive:08X}.zip"


def payroll_client(company: models.Company, cert) -> DianClient:
    settings = get_settings()
    return DianClient(cert, company.payroll_software.url, timeout=settings.dian_timeout_seconds,
                      verify=settings.dian_verify_ssl)


def process_payroll(db: Session, user: models.User, payload: PayrollIn | PayrollAdjustmentIn,
                    test_set_id: str | None = None) -> dict:
    company = user.company
    built = build_payroll(db, user, payload)
    cert = load_certificate(company)
    signed = XadesSigner(cert).sign(built.xml)

    xml_name, zip_name = file_names(db, company, payload.type_document_id)
    zip_base64 = base64.b64encode(store_and_zip(company, xml_name, zip_name, signed.xml)).decode("ascii")
    document = models.IssuedDocument(
        company_id=company.id, type_document_id=payload.type_document_id, number=built.number, uuid=built.cune,
        issue_date=built.issue_date, xml_file_name=xml_name, zip_file_name=zip_name, test_set_id=test_set_id)
    db.add(document)
    db.commit()

    client = payroll_client(company, cert)
    if test_set_id is None:
        response = client.send_nomina_sync(zip_base64)
    else:
        response = client.send_test_set_async(f"{built.number}.xml", zip_base64, test_set_id)
        document.zip_key = find_value(response, "ZipKey")
        db.commit()

    valid = find_value(response, "IsValid")
    name = "Nota de ajuste de nómina" if payload.type_document_id == codes.ADJUSTMENT_TYPE_DOCUMENT_ID else "Nómina individual"
    return {
        "message": f"{name} #{built.number} generada con éxito",
        # Resultado de la validación en el envío directo; en el set de pruebas se consulta con /status/zip/{ZipKey}.
        "is_valid": None if valid is None else valid.strip().lower() == "true",
        "ResponseDian": response,
        # Igual que en la factura, el ZIP va codificado dos veces en base64.
        "ZipBase64Bytes": base64.b64encode(zip_base64.encode("ascii")).decode("ascii"),
        "cune": built.cune,
        "xml_file_name": xml_name,
        "zip_file_name": zip_name,
    }
