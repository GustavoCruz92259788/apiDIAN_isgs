"""Representación gráfica (PDF) de factura, nota crédito y nota débito electrónicas.

Se genera a partir del XML firmado: según el anexo técnico 1.9 (numeral 11.1.7) la representación gráfica es una
imagen de lo consignado en el XML, el diseño es libre y debe incluir el código QR (mínimo 2 cm) en todas las páginas.
"""

import io
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

import segno
from fpdf import FPDF, FontFace, XPos, YPos
from lxml import etree
from PIL import Image
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import models
from app.dian.codes import CREDIT_NOTE_OPERATIONS, DEBIT_NOTE_OPERATIONS, QR_URL
from app.dian.health import COLLECTION_CONCEPTS, CREDITING_OPERATIONS as HEALTH_CREDITING

HEALTH_OPERATION_NAMES = ("SS-CUFE", "SS-CUDE", "SS-POS", "SS-SNum", "SS-Reporte", "SS-SinAporte", "SS-Recaudo")
HEALTH_CONCEPTS = {"01": "Copago", "02": "Cuota moderadora", "03": "Pagos compartidos", "04": "Anticipo"}
assert set(HEALTH_CONCEPTS) == set(COLLECTION_CONCEPTS)

NS = {
    "cac": "urn:oasis:names:specification:ubl:schema:xsd:CommonAggregateComponents-2",
    "cbc": "urn:oasis:names:specification:ubl:schema:xsd:CommonBasicComponents-2",
    "xades": "http://uri.etsi.org/01903/v1.3.2#",
}
TITLES = {
    "Invoice": "FACTURA ELECTRÓNICA DE VENTA",
    "CreditNote": "NOTA CRÉDITO ELECTRÓNICA",
    "DebitNote": "NOTA DÉBITO ELECTRÓNICA",
}
REPRESENTATION = {
    "Invoice": "Representación gráfica de la factura electrónica de venta",
    "CreditNote": "Representación gráfica de la nota crédito electrónica",
    "DebitNote": "Representación gráfica de la nota débito electrónica",
}
QR_SIZE_MM = 30  # el anexo exige mínimo 2 cm
QR_QUIET_ZONE_MM = 4  # zona libre alrededor del QR (mínimo 4 módulos) para que los lectores lo detecten
FOOTER_HEIGHT_MM = 42
LOGO_MAX_W_MM = 45
LOGO_MAX_H_MM = 20

# --------------------------------------------------------------------------- texto y números

_TYPOGRAPHIC = str.maketrans({"–": "-", "—": "-", "“": '"', "”": '"', "‘": "'", "’": "'", "…": "...", "•": "-",
                              " ": " ", "\t": " "})


def latin1(text) -> str:
    """Las fuentes estándar del PDF cubren Latin-1 (todo el español); el resto se reemplaza."""
    if text is None:
        return ""
    return str(text).translate(_TYPOGRAPHIC).encode("latin-1", "replace").decode("latin-1")


def money(value, currency: str = "COP") -> str:
    """Formato colombiano: $ 1.234.567,89."""
    try:
        number = Decimal(str(value)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    except (InvalidOperation, TypeError):
        return ""
    sign = "-" if number < 0 else ""
    integer, decimals = f"{abs(number):.2f}".split(".")
    groups = f"{int(integer):,}".replace(",", ".")
    symbol = "$ " if currency == "COP" else f"{currency} "
    return f"{sign}{symbol}{groups},{decimals}"


def quantity(value) -> str:
    try:
        number = Decimal(str(value)).normalize()
    except (InvalidOperation, TypeError):
        return str(value or "")
    text = f"{number:f}"
    integer, _, decimals = text.partition(".")
    return f"{int(integer):,}".replace(",", ".") + ("," + decimals if decimals else "")


_UNITS = ["", "un", "dos", "tres", "cuatro", "cinco", "seis", "siete", "ocho", "nueve"]
_TEENS = {10: "diez", 11: "once", 12: "doce", 13: "trece", 14: "catorce", 15: "quince", 16: "dieciséis",
          17: "diecisiete", 18: "dieciocho", 19: "diecinueve"}
_TWENTIES = ["veinte", "veintiún", "veintidós", "veintitrés", "veinticuatro", "veinticinco", "veintiséis",
             "veintisiete", "veintiocho", "veintinueve"]
_TENS = {3: "treinta", 4: "cuarenta", 5: "cincuenta", 6: "sesenta", 7: "setenta", 8: "ochenta", 9: "noventa"}
_HUNDREDS = ["", "ciento", "doscientos", "trescientos", "cuatrocientos", "quinientos", "seiscientos", "setecientos",
             "ochocientos", "novecientos"]


def _below_hundred(n: int) -> str:
    if n < 10:
        return _UNITS[n]
    if n < 20:
        return _TEENS[n]
    if n < 30:
        return _TWENTIES[n - 20]
    tens, units = divmod(n, 10)
    return _TENS[tens] + (f" y {_UNITS[units]}" if units else "")


def _below_thousand(n: int) -> str:
    if n == 100:
        return "cien"
    hundreds, rest = divmod(n, 100)
    return " ".join(p for p in (_HUNDREDS[hundreds], _below_hundred(rest)) if p)


def _below_million(n: int) -> str:
    thousands, rest = divmod(n, 1000)
    parts = []
    if thousands:
        parts.append("mil" if thousands == 1 else f"{_below_thousand(thousands)} mil")
    if rest:
        parts.append(_below_thousand(rest))
    return " ".join(parts)


def number_to_words(n: int) -> str:
    """Entero en letras, con apócope ("un", "veintiún") porque siempre precede a un sustantivo (pesos)."""
    if n == 0:
        return "cero"
    millions, rest = divmod(n, 1_000_000)
    parts = []
    if millions:
        parts.append("un millón" if millions == 1 else f"{_below_million(millions)} millones")
    if rest:
        parts.append(_below_million(rest))
    return " ".join(parts)


def amount_in_words(value, currency: str = "COP") -> str:
    amount = Decimal(str(value)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    integer = int(amount)
    cents = int((amount - integer) * 100)
    words = number_to_words(integer)
    if currency == "COP":
        noun = "peso" if integer == 1 else "pesos"
        # "un millón de pesos", "dos millones de pesos"
        joiner = " de " if integer >= 1_000_000 and integer % 1_000_000 == 0 else " "
        text = f"{words}{joiner}{noun}"
        suffix = " m/cte"
    else:
        text, suffix = f"{words} {currency}", ""
    if cents:
        text += f" con {cents:02d}/100"
    return (text + suffix).upper()


# --------------------------------------------------------------------------- lectura del XML


@dataclass
class Party:
    name: str = ""
    trade_name: str = ""
    company_id: str = ""
    dv: str | None = None
    id_type: str = ""
    tax_level_code: str = ""
    tax_scheme: str = ""
    address: str = ""
    city: str = ""
    department: str = ""
    phone: str = ""
    email: str = ""

    @property
    def identification(self) -> str:
        return f"{self.company_id}-{self.dv}" if self.dv else self.company_id


@dataclass
class Line:
    number: str
    code: str
    description: str
    quantity: str
    unit: str
    price: str
    discount: Decimal
    charge: Decimal
    taxes: list[str]
    total: str
    free: bool = False
    notes: list[str] = field(default_factory=list)
    reference_price: str | None = None


@dataclass
class TaxSummary:
    name: str
    percent: str | None
    taxable: str
    amount: str


@dataclass
class DocumentView:
    kind: str
    number: str
    uuid: str
    uuid_scheme: str
    issue_date: str
    issue_time: str
    environment: str
    currency: str
    qr_text: str  # URL de consulta en la DIAN
    supplier: Party
    customer: Party
    type_code: str | None = None
    customization_id: str | None = None
    operation_name: str | None = None
    due_date: str | None = None
    signing_time: str | None = None
    notes: list[str] = field(default_factory=list)
    authorization: dict | None = None
    software_id: str | None = None
    provider_id: str | None = None
    payment_form: str | None = None
    payment_means: str | None = None
    payment_due_date: str | None = None
    period: tuple[str, str] | None = None
    reference: dict | None = None
    discrepancy: dict | None = None
    allowance_charges: list[dict] = field(default_factory=list)
    health: dict | None = None  # campos de la extensión del sector salud (Name -> (Value, schemeID))
    prepaid_payments: list[dict] = field(default_factory=list)
    taxes: list[TaxSummary] = field(default_factory=list)
    totals: dict = field(default_factory=dict)
    lines: list[Line] = field(default_factory=list)
    qr_payload: str | None = None  # contenido del QR cuando no es solo la URL (nómina)


def _text(node, path: str) -> str | None:
    if node is None:
        return None
    found = node.find(path, NS)
    return found.text if found is not None else None


def _dec(value) -> Decimal:
    try:
        return Decimal(str(value))
    except (InvalidOperation, TypeError):
        return Decimal(0)


def _party(root, node: str, names: dict) -> Party:
    party = root.find(f"cac:{node}/cac:Party", NS)
    pts = party.find("cac:PartyTaxScheme", NS)
    company_id = pts.find("cbc:CompanyID", NS)
    address = pts.find("cac:RegistrationAddress", NS)
    if address is None:
        address = party.find("cac:PhysicalLocation/cac:Address", NS)
    levels = [c for c in (_text(pts, "cbc:TaxLevelCode") or "").split(";") if c]
    scheme_name = company_id.get("schemeName", "")
    return Party(
        name=_text(pts, "cbc:RegistrationName") or "",
        trade_name=_text(party, "cac:PartyName/cbc:Name") or "",
        company_id=company_id.text or "",
        dv=company_id.get("schemeID") if scheme_name == "31" else None,
        id_type=names.get("id_types", {}).get(scheme_name, scheme_name),
        tax_level_code=", ".join(names.get("liabilities", {}).get(c, c) for c in levels),
        tax_scheme=_text(pts, "cac:TaxScheme/cbc:Name") or "",
        address=_text(address, "cac:AddressLine/cbc:Line") or "",
        city=_text(address, "cbc:CityName") or "",
        department=_text(address, "cbc:CountrySubentity") or "",
        phone=_text(party, "cac:Contact/cbc:Telephone") or "",
        email=_text(party, "cac:Contact/cbc:ElectronicMail") or "",
    )


def parse_document(xml: bytes, names: dict | None = None) -> DocumentView:
    names = names or {}
    root = etree.fromstring(xml, etree.XMLParser(resolve_entities=False, no_network=True, huge_tree=True))
    kind = etree.QName(root).localname
    if kind not in TITLES:
        raise ValueError(f"Tipo de documento no soportado para PDF: {kind}")
    currency = _text(root, "cbc:DocumentCurrencyCode") or "COP"
    uuid = root.find("cbc:UUID", NS)
    environment = _text(root, "cbc:ProfileExecutionID") or "2"

    def ext(local: str):
        found = root.xpath(f"//*[local-name()='DianExtensions']//*[local-name()='{local}']")
        return found[0] if found else None

    qr = ext("QRCode")
    qr_text = qr.text if qr is not None and (qr.text or "").startswith("http") else QR_URL.get(environment, QR_URL["2"]) + (uuid.text or "")

    authorization = None
    if ext("InvoiceAuthorization") is not None:
        authorization = {
            "number": ext("InvoiceAuthorization").text,
            "start": ext("StartDate").text if ext("StartDate") is not None else "",
            "end": ext("EndDate").text if ext("EndDate") is not None else "",
            "prefix": ext("Prefix").text if ext("Prefix") is not None else "",
            "from": ext("From").text if ext("From") is not None else "",
            "to": ext("To").text if ext("To") is not None else "",
        }

    payment = root.find("cac:PaymentMeans", NS)
    period = root.find("cac:InvoicePeriod", NS)
    reference = root.find("cac:BillingReference/cac:InvoiceDocumentReference", NS)
    discrepancy = root.find("cac:DiscrepancyResponse", NS)
    totals_node = root.find("cac:LegalMonetaryTotal", NS)
    if totals_node is None:
        totals_node = root.find("cac:RequestedMonetaryTotal", NS)

    view = DocumentView(
        kind=kind,
        number=_text(root, "cbc:ID") or "",
        uuid=uuid.text or "",
        uuid_scheme=(uuid.get("schemeName") or "").split("-")[0] or ("CUFE" if kind == "Invoice" else "CUDE"),
        issue_date=_text(root, "cbc:IssueDate") or "",
        issue_time=_text(root, "cbc:IssueTime") or "",
        environment=environment,
        currency=currency,
        qr_text=qr_text,
        supplier=_party(root, "AccountingSupplierParty", names),
        customer=_party(root, "AccountingCustomerParty", names),
        type_code=_text(root, "cbc:InvoiceTypeCode") or _text(root, "cbc:CreditNoteTypeCode"),
        customization_id=_text(root, "cbc:CustomizationID"),
        operation_name=names.get("operations", {}).get(_text(root, "cbc:CustomizationID")),
        due_date=_text(root, "cbc:DueDate"),
        signing_time=(root.xpath("//xades:SigningTime/text()", namespaces=NS) or [None])[0],
        notes=[n.text for n in root.findall("cbc:Note", NS) if n.text],
        authorization=authorization,
        software_id=ext("SoftwareID").text if ext("SoftwareID") is not None else None,
        provider_id=ext("ProviderID").text if ext("ProviderID") is not None else None,
        payment_form=names.get("payment_forms", {}).get(_text(payment, "cbc:ID"), _text(payment, "cbc:ID")),
        payment_means=names.get("payment_means", {}).get(_text(payment, "cbc:PaymentMeansCode"),
                                                          _text(payment, "cbc:PaymentMeansCode")),
        payment_due_date=_text(payment, "cbc:PaymentDueDate"),
        period=(" ".join(filter(None, (_text(period, "cbc:StartDate"), (_text(period, "cbc:StartTime") or "")[:8]))),
                " ".join(filter(None, (_text(period, "cbc:EndDate"), (_text(period, "cbc:EndTime") or "")[:8]))))
        if period is not None else None,
        reference={"number": _text(reference, "cbc:ID"), "uuid": _text(reference, "cbc:UUID"),
                   "date": _text(reference, "cbc:IssueDate")} if reference is not None else None,
        discrepancy={"code": _text(discrepancy, "cbc:ResponseCode"),
                     "description": _text(discrepancy, "cbc:Description")} if discrepancy is not None else None,
    )

    info = root.xpath("//*[local-name()='Interoperabilidad']/*[local-name()='Group'][@schemeName='Sector Salud']"
                      "//*[local-name()='AdditionalInformation']")
    if info:
        view.health = {}
        for item in info:
            name = item.xpath("*[local-name()='Name']/text()")
            value = item.xpath("*[local-name()='Value']")
            if name and value:
                view.health[name[0]] = (value[0].text or "", value[0].get("schemeID"))
    for prepaid in root.findall("cac:PrepaidPayment", NS):
        concept = prepaid.find("cbc:ID", NS)
        view.prepaid_payments.append({
            "concept": HEALTH_CONCEPTS.get(concept.get("schemeID") if concept is not None else None, "Recaudo"),
            "amount": money(_text(prepaid, "cbc:PaidAmount"), currency),
            "date": _text(prepaid, "cbc:ReceivedDate") or "",
        })

    for ac in root.findall("cac:AllowanceCharge", NS):
        view.allowance_charges.append({
            "charge": _text(ac, "cbc:ChargeIndicator") == "true",
            "reason": _text(ac, "cbc:AllowanceChargeReason") or "",
            "amount": money(_text(ac, "cbc:Amount"), currency),
        })
    for subtotal in root.findall("cac:TaxTotal/cac:TaxSubtotal", NS):
        percent = _text(subtotal, "cac:TaxCategory/cbc:Percent")
        per_unit = _text(subtotal, "cbc:PerUnitAmount")
        view.taxes.append(TaxSummary(
            name=_text(subtotal, "cac:TaxCategory/cac:TaxScheme/cbc:Name") or "",
            percent=f"{_dec(percent).normalize():f}%" if percent else (f"{money(per_unit, currency)} c/u" if per_unit else None),
            taxable=money(_text(subtotal, "cbc:TaxableAmount"), currency) if not per_unit else quantity(_text(subtotal, "cbc:TaxableAmount")),
            amount=money(_text(subtotal, "cbc:TaxAmount"), currency),
        ))
    for key in ("LineExtensionAmount", "TaxExclusiveAmount", "TaxInclusiveAmount", "AllowanceTotalAmount",
                "ChargeTotalAmount", "PrepaidAmount", "PayableAmount"):
        value = _text(totals_node, f"cbc:{key}")
        if value is not None:
            view.totals[key] = value

    line_tag = {"Invoice": "InvoiceLine", "CreditNote": "CreditNoteLine", "DebitNote": "DebitNoteLine"}[kind]
    quantity_tag = {"Invoice": "InvoicedQuantity", "CreditNote": "CreditedQuantity", "DebitNote": "DebitedQuantity"}[kind]
    for line in root.findall(f"cac:{line_tag}", NS):
        qty = line.find(f"cbc:{quantity_tag}", NS)
        unit_code = qty.get("unitCode", "") if qty is not None else ""
        discount = charge = Decimal(0)
        for ac in line.findall("cac:AllowanceCharge", NS):
            if _text(ac, "cbc:ChargeIndicator") == "true":
                charge += _dec(_text(ac, "cbc:Amount"))
            else:
                discount += _dec(_text(ac, "cbc:Amount"))
        taxes = []
        for st in line.findall("cac:TaxTotal/cac:TaxSubtotal", NS):
            name = _text(st, "cac:TaxCategory/cac:TaxScheme/cbc:Name") or ""
            percent = _text(st, "cac:TaxCategory/cbc:Percent")
            taxes.append(f"{name} {_dec(percent).normalize():f}%" if percent else name)
        free = _text(line, "cbc:FreeOfChargeIndicator") == "true"
        view.lines.append(Line(
            number=_text(line, "cbc:ID") or "",
            code=_text(line, "cac:Item/cac:StandardItemIdentification/cbc:ID") or "",
            description=_text(line, "cac:Item/cbc:Description") or "",
            quantity=quantity(qty.text if qty is not None else ""),
            unit=names.get("units", {}).get(unit_code, unit_code),
            price=money(_text(line, "cac:Price/cbc:PriceAmount"), currency),
            discount=discount,
            charge=charge,
            taxes=taxes,
            total=money(_text(line, "cbc:LineExtensionAmount"), currency),
            free=free,
            notes=[n.text for n in line.findall("cbc:Note", NS) if n.text],
            reference_price=money(_text(line, "cac:PricingReference/cac:AlternativeConditionPrice/cbc:PriceAmount"),
                                  currency) if free else None,
        ))
    return view


def catalog_names(db: Session) -> dict:
    """Nombres de los catálogos por código, para mostrar textos en lugar de códigos en el PDF."""
    def by_code(model):
        return {row.code: row.name for row in db.scalars(select(model))}
    return {
        "units": by_code(models.UnitMeasure),
        "payment_means": by_code(models.PaymentMethod),
        "payment_forms": by_code(models.PaymentForm),
        "id_types": by_code(models.TypeDocumentIdentification),
        "liabilities": by_code(models.TypeLiability),
        "operations": {**by_code(models.TypeOperation), **{op: f"Sector salud {op}" for op in HEALTH_OPERATION_NAMES},
                       **{str(k): v.rstrip(".") for k, v in {**CREDIT_NOTE_OPERATIONS, **DEBIT_NOTE_OPERATIONS}.items()}},
    }


# --------------------------------------------------------------------------- PDF

GRAY = (90, 90, 90)
LIGHT = (235, 239, 244)
ACCENT = (31, 78, 121)


class _DocumentPDF(FPDF):
    titles = TITLES
    representation = REPRESENTATION

    def __init__(self, view: DocumentView, validation: dict | None, logo: bytes | None = None):
        self.logo = logo
        self.logo_size = Image.open(io.BytesIO(logo)).size if logo else None
        super().__init__(orientation="P", unit="mm", format="letter")
        self.view = view
        self.validation = validation
        self.set_margins(10, 10, 10)
        self.set_auto_page_break(True, margin=FOOTER_HEIGHT_MM + QR_QUIET_ZONE_MM + 2)
        self.set_title(latin1(f"{self.titles[view.kind]} {view.number}"))
        self.set_author(latin1(view.supplier.name))
        self.set_creator("API DIAN UBL 2.1")

    # Texto con conversión Latin-1 en un solo lugar
    def txt(self, w, h, text, **kw):
        self.cell(w, h, latin1(text), **kw)

    def mtxt(self, w, h, text, **kw):
        kw.setdefault("align", "L")  # fpdf2 justifica por defecto y abre huecos en columnas angostas
        self.multi_cell(w, h, latin1(text), **kw)

    def header(self):
        """Desde la segunda página: tipo y número del documento para identificar las hojas sueltas."""
        if self.page_no() == 1:
            return
        self.set_font("helvetica", "B", 8)
        self.set_text_color(*GRAY)
        self.txt(0, 5, f"{self.titles[self.view.kind]} No. {self.view.number} - {self.view.supplier.name} (continuación)",
                 align="R", new_x=XPos.LMARGIN, new_y=YPos.NEXT)
        self.set_text_color(0, 0, 0)
        self.ln(1)

    def footer(self):
        """Pie en todas las páginas: QR (requisito del anexo), CUFE/CUDE y datos del software."""
        v = self.view
        top = self.h - FOOTER_HEIGHT_MM
        self.set_draw_color(*GRAY)
        self.line(10, top - QR_QUIET_ZONE_MM, self.w - 10, top - QR_QUIET_ZONE_MM)
        self._draw_qr(v.qr_payload or v.qr_text, 10, top, QR_SIZE_MM)

        x = 10 + QR_SIZE_MM + QR_QUIET_ZONE_MM
        width = self.w - x - 10
        self.set_xy(x, top)
        self.set_font("helvetica", "B", 7.5)
        self.txt(width, 3.6, f"{v.uuid_scheme}:", new_x=XPos.LMARGIN, new_y=YPos.NEXT)
        self.set_x(x)
        self.set_font("courier", "", 7)
        self.mtxt(width, 3.2, v.uuid, new_x=XPos.LMARGIN, new_y=YPos.NEXT)
        self.set_font("helvetica", "", 7)
        lines = [self.representation[v.kind] + "."]
        if v.signing_time:
            lines.append(f"Fecha y hora de firma: {v.signing_time.replace('T', ' ')}")
        if self.validation:
            lines.append(f"Validado por la DIAN el {self.validation['date']} a las {self.validation['time']}.")
        software = []
        if v.provider_id:
            software.append(f"Proveedor del software NIT {v.provider_id}")
        if v.software_id:
            software.append(f"Software {v.software_id}")
        if software:
            lines.append(" - ".join(software))
        lines.append(f"Consulte el documento en {v.qr_text.split('?')[0].replace('/document/searchqr', '')}")
        for text in lines:
            self.set_x(x)
            self.mtxt(width, 3.3, text, new_x=XPos.LMARGIN, new_y=YPos.NEXT)
        self.set_xy(x, self.h - 8)
        self.set_text_color(*GRAY)
        self.txt(width, 4, f"Página {self.page_no()} de {{nb}}", align="R")
        self.set_text_color(0, 0, 0)

    def _draw_qr(self, data: str, x: float, y: float, size: float):
        qr = segno.make(data, error="m")
        matrix = [list(row) for row in qr.matrix]
        module = size / len(matrix)
        self.set_fill_color(0, 0, 0)
        for r, row in enumerate(matrix):
            c = 0
            while c < len(row):
                if row[c]:
                    start = c
                    while c < len(row) and row[c]:
                        c += 1
                    self.rect(x + start * module, y + r * module, (c - start) * module, module, style="F")
                else:
                    c += 1

    # ----------------------------------------------------------------- secciones

    def render(self) -> bytes:
        self.add_page()
        self._header_block()
        self._parties()
        self._payment_and_references()
        self._health()
        self._lines_table()
        self._totals()
        self._notes()
        return bytes(self.output())

    def _section_title(self, text: str):
        self.set_font("helvetica", "B", 8)
        self.set_fill_color(*LIGHT)
        self.txt(0, 5, text, fill=True, new_x=XPos.LMARGIN, new_y=YPos.NEXT)

    def _header_block(self):
        v, s = self.view, self.view.supplier
        right_w = 72
        left_w = self.w - 20 - right_w - 4
        top = self.get_y()

        # Logo arriba a la izquierda; los datos del emisor quedan a su derecha.
        text_x, logo_bottom = self.l_margin, top
        if self.logo:
            logo_w, logo_h = _fit(self.logo_size, LOGO_MAX_W_MM, LOGO_MAX_H_MM)
            self.image(io.BytesIO(self.logo), x=self.l_margin, y=top, w=logo_w, h=logo_h)
            text_x = self.l_margin + logo_w + 4
            left_w -= logo_w + 4
            logo_bottom = top + logo_h
        self.set_xy(text_x, top)

        self.set_font("helvetica", "B", 13)
        self.set_text_color(*ACCENT)
        self.mtxt(left_w, 6, s.trade_name or s.name, new_x=XPos.LEFT, new_y=YPos.NEXT)
        self.set_text_color(0, 0, 0)
        self.set_font("helvetica", "", 8)
        details = []
        if s.trade_name and s.trade_name != s.name:
            details.append(s.name)
        details += [
            f"{s.id_type or 'NIT'}: {s.identification}",
            f"Responsabilidades: {s.tax_level_code}" if s.tax_level_code else "",
            f"Tributo: {s.tax_scheme}" if s.tax_scheme else "",
            ", ".join(p for p in (s.address, s.city, s.department) if p),
            " - ".join(p for p in (f"Tel. {s.phone}" if s.phone else "", s.email) if p),
        ]
        for line in filter(None, details):
            self.set_x(text_x)
            self.mtxt(left_w, 3.8, line, new_x=XPos.LEFT, new_y=YPos.NEXT)
        left_bottom = max(self.get_y(), logo_bottom)

        # Recuadro del documento
        x = self.w - 10 - right_w
        self.set_xy(x, top)
        self.set_fill_color(*ACCENT)
        self.set_text_color(255, 255, 255)
        self.set_font("helvetica", "B", 9.5)
        self.txt(right_w, 7, self.titles[v.kind], align="C", fill=True, new_x=XPos.LEFT, new_y=YPos.NEXT)
        self.set_text_color(0, 0, 0)
        self.set_font("helvetica", "B", 12)
        self.txt(right_w, 7, f"No. {v.number}", align="C", border="LR", new_x=XPos.LEFT, new_y=YPos.NEXT)
        self.set_font("helvetica", "", 8)
        rows = [("Fecha de emisión", v.issue_date), ("Hora de emisión", v.issue_time)]
        if v.due_date:
            rows.append(("Fecha de vencimiento", v.due_date))
        for label, value in rows:
            self.txt(right_w / 2, 4.5, f" {label}:", border="L", new_x=XPos.RIGHT, new_y=YPos.TOP)
            self.txt(right_w / 2, 4.5, f"{value} ", border="R", align="R", new_x=XPos.LEFT, new_y=YPos.NEXT)
            self.set_x(x)
        self.txt(right_w, 0.1, "", border="B", new_x=XPos.LEFT, new_y=YPos.NEXT)
        if v.environment != "1":
            self.set_x(x)
            self.set_text_color(180, 30, 30)
            self.set_font("helvetica", "B", 7.5)
            self.txt(right_w, 5, "AMBIENTE DE PRUEBAS - SIN VALIDEZ FISCAL", align="C", new_x=XPos.LEFT, new_y=YPos.NEXT)
            self.set_text_color(0, 0, 0)
        self.set_y(max(left_bottom, self.get_y()) + 2)

        if v.authorization:
            a = v.authorization
            self.set_font("helvetica", "", 7.5)
            self.set_text_color(*GRAY)
            self.mtxt(0, 3.6,
                      f"Autorización de numeración de facturación DIAN No. {a['number']}, vigencia del {a['start']} al "
                      f"{a['end']}. Rango autorizado: {a['prefix']}{a['from']} al {a['prefix']}{a['to']}.",
                      align="L", new_x=XPos.LMARGIN, new_y=YPos.NEXT)
            self.set_text_color(0, 0, 0)
        self.ln(2)

    def _parties(self):
        c = self.view.customer
        self._section_title("ADQUIRIENTE")
        self.set_font("helvetica", "", 8)
        col = (self.w - 20) / 2
        left = [("Nombre", c.name), ("Identificación", f"{c.id_type} {c.identification}".strip()),
                ("Responsabilidades", c.tax_level_code), ("Tributo", c.tax_scheme)]
        right = [("Dirección", c.address), ("Ciudad", ", ".join(p for p in (c.city, c.department) if p)),
                 ("Teléfono", c.phone), ("Correo", c.email)]
        for (l_label, l_value), (r_label, r_value) in zip(left, right):
            self._pair(col, l_label, l_value, new_line=False)
            self._pair(col, r_label, r_value, new_line=True)
        self.ln(2)

    def _pair(self, width: float, label: str, value: str, new_line: bool):
        label_w = 31
        self.set_font("helvetica", "B", 8)
        self.txt(label_w, 4.2, f"{label}:", new_x=XPos.RIGHT, new_y=YPos.TOP)
        self.set_font("helvetica", "", 8)
        text = latin1(value or "-")
        while self.get_string_width(text) > width - label_w - 2 and len(text) > 3:
            text = text[:-4] + "..."
        self.cell(width - label_w, 4.2, text, new_x=XPos.LMARGIN if new_line else XPos.RIGHT,
                  new_y=YPos.NEXT if new_line else YPos.TOP)

    def _payment_and_references(self):
        v = self.view
        self._section_title("CONDICIONES Y REFERENCIAS")
        col = (self.w - 20) / 2
        items = [("Forma de pago", v.payment_form), ("Medio de pago", v.payment_means)]
        if v.payment_due_date:
            items.append(("Vence", v.payment_due_date))
        if v.period:
            items.append(("Periodo", f"{v.period[0]} a {v.period[1]}"))
        if v.customization_id:
            items.append(("Tipo de operación", v.operation_name or v.customization_id))
        for i in range(0, len(items), 2):
            first = items[i]
            second = items[i + 1] if i + 1 < len(items) else ("", "")
            self._pair(col, first[0], first[1], new_line=not second[0])
            if second[0]:
                self._pair(col, second[0], second[1], new_line=True)
        full = self.w - 20
        if v.discrepancy:
            self._pair(full, "Concepto", f"{v.discrepancy['code']} - {v.discrepancy['description']}", new_line=True)
        if v.reference:
            self._pair(full, "Factura referida", f"{v.reference['number']} del {v.reference['date']}", new_line=True)
            if v.reference.get("uuid"):
                self.set_font("helvetica", "", 6.5)
                self.set_text_color(*GRAY)
                self.mtxt(0, 3, f"CUFE de la factura referida: {v.reference['uuid']}", align="L",
                          new_x=XPos.LMARGIN, new_y=YPos.NEXT)
                self.set_text_color(0, 0, 0)
        self.ln(2)

    def _health(self):
        """Datos del sector salud (Resolución 948 de 2026) y recaudos de pagos moderadores."""
        v = self.view
        if not v.health and not v.prepaid_payments:
            return
        self._section_title("SECTOR SALUD")
        col = (self.w - 20) / 2
        h = v.health or {}

        def value(name):
            text, code = h.get(name, ("", None))
            return f"{code} - {text}" if code and text else text

        items = [("Código prestador", value("CODIGO_PRESTADOR")), ("Modalidad de pago", value("MODALIDAD_PAGO")),
                 ("Póliza", value("NUMERO_POLIZA"))]
        items = [(label, text) for label, text in items if text]
        for i in range(0, len(items), 2):
            first = items[i]
            second = items[i + 1] if i + 1 < len(items) else ("", "")
            self._pair(col, first[0], first[1], new_line=not second[0])
            if second[0]:
                self._pair(col, second[0], second[1], new_line=True)
        full = self.w - 20
        if value("NUMERO_CONTRATO"):  # el CUCON tiene 64 caracteres: va a ancho completo
            self._pair(full, "Contrato", value("NUMERO_CONTRATO"), new_line=True)
        if value("COBERTURA_PLAN_BENEFICIOS"):
            self._pair(full, "Cobertura", value("COBERTURA_PLAN_BENEFICIOS"), new_line=True)
        if value("FACTURA_SIN_CONTRATO"):
            self._pair(full, "Sin contrato", value("FACTURA_SIN_CONTRATO"), new_line=True)
        if v.prepaid_payments:
            credited = v.customization_id in HEALTH_CREDITING
            kind = "Acreditados" if credited else "Informativos"
            text = "; ".join(f"{p['concept']} {p['amount']} ({p['date']})" for p in v.prepaid_payments)
            self._pair(full, "Recaudos", f"{kind}: {text}", new_line=True)
        self.ln(2)

    def _lines_table(self):
        v = self.view
        self.set_font("helvetica", "", 7.5)
        heading = FontFace(emphasis="BOLD", color=(255, 255, 255), fill_color=ACCENT)
        widths = (8, 20, 60, 16, 18, 22, 18, 16, 22)
        with self.table(col_widths=widths, line_height=3.8, headings_style=heading, borders_layout="HORIZONTAL_LINES",
                        text_align=("CENTER", "LEFT", "LEFT", "RIGHT", "LEFT", "RIGHT", "RIGHT", "LEFT", "RIGHT"),
                        padding=0.8) as table:
            header = table.row()
            for title in ("#", "Código", "Descripción", "Cant.", "Unidad", "Valor unit.", "Desc./Cargo", "Impuestos",
                          "Total"):
                header.cell(latin1(title))
            for line in v.lines:
                adjustments = []
                if line.discount:
                    adjustments.append("-" + money(line.discount, v.currency))
                if line.charge:
                    adjustments.append("+" + money(line.charge, v.currency))
                description = line.description
                if line.free:
                    description += f" (Obsequio, valor de referencia {line.reference_price})"
                if line.notes:
                    description += "\n" + "\n".join(line.notes)
                row = table.row()
                for value in (line.number, line.code, description, line.quantity, line.unit, line.price,
                              "\n".join(adjustments), "\n".join(line.taxes), line.total):
                    row.cell(latin1(value))
        self.ln(3)

    def _totals(self):
        v = self.view
        labels = [
            ("LineExtensionAmount", "Subtotal"),
            ("AllowanceTotalAmount", "Descuentos"),
            ("ChargeTotalAmount", "Cargos"),
            ("TaxExclusiveAmount", "Base gravable"),
        ]
        rows = [(label, money(v.totals[key], v.currency)) for key, label in labels if key in v.totals
                and (key in ("LineExtensionAmount", "TaxExclusiveAmount") or _dec(v.totals[key]))]
        rows += [(f"{t.name} {t.percent or ''}".strip(), t.amount) for t in v.taxes]
        if "PrepaidAmount" in v.totals and _dec(v.totals["PrepaidAmount"]):
            # En salud con SS-CUFE/CUDE/POS/SNum los pagos moderadores y anticipos se restan del total (método
            # de cálculo del sector salud); en los demás casos son informativos (anexo DIAN 1.9, 11.1.9.2).
            label = ("Pagos moderadores y anticipos" if v.customization_id in HEALTH_CREDITING
                     else "Anticipos y recaudos (informativo)")
            rows.append((label, "-" + money(v.totals["PrepaidAmount"], v.currency)
                         if v.customization_id in HEALTH_CREDITING else money(v.totals["PrepaidAmount"], v.currency)))

        box_w = 78
        needed = 6 + 4.5 * len(rows) + 8
        if self.get_y() + needed > self.h - FOOTER_HEIGHT_MM - QR_QUIET_ZONE_MM - 2:
            self.add_page()
        top = self.get_y()

        # Resumen de impuestos (izquierda)
        left_w = self.w - 20 - box_w - 4
        if v.taxes:
            self.set_font("helvetica", "B", 7.5)
            self.set_fill_color(*LIGHT)
            for title, w in (("Impuesto", left_w * 0.34), ("Tarifa", left_w * 0.2), ("Base", left_w * 0.23),
                             ("Valor", left_w * 0.23)):
                self.txt(w, 4.5, title, fill=True, align="C")
            self.ln()
            self.set_font("helvetica", "", 7.5)
            for t in v.taxes:
                self.txt(left_w * 0.34, 4.2, t.name)
                self.txt(left_w * 0.2, 4.2, t.percent or "", align="C")
                self.txt(left_w * 0.23, 4.2, t.taxable, align="R")
                self.txt(left_w * 0.23, 4.2, t.amount, align="R", new_x=XPos.LMARGIN, new_y=YPos.NEXT)
        for ac in v.allowance_charges:
            self.set_font("helvetica", "", 7.5)
            label = "Cargo" if ac["charge"] else "Descuento"
            self.mtxt(left_w, 4, f"{label} global: {ac['reason']} ({ac['amount']})", new_x=XPos.LMARGIN,
                      new_y=YPos.NEXT)
        left_bottom = self.get_y()

        # Totales (derecha)
        x = self.w - 10 - box_w
        self.set_xy(x, top)
        self.set_font("helvetica", "", 8.5)
        for label, value in rows:
            self.txt(box_w * 0.55, 4.5, label, new_x=XPos.RIGHT, new_y=YPos.TOP)
            self.txt(box_w * 0.45, 4.5, value, align="R", new_x=XPos.LEFT, new_y=YPos.NEXT)
            self.set_x(x)
        self.set_fill_color(*ACCENT)
        self.set_text_color(255, 255, 255)
        self.set_font("helvetica", "B", 10)
        total_label = {"Invoice": " TOTAL A PAGAR", "CreditNote": " TOTAL NOTA CRÉDITO",
                       "DebitNote": " TOTAL NOTA DÉBITO"}[v.kind]
        self.txt(box_w * 0.55, 7, total_label, fill=True, new_x=XPos.RIGHT, new_y=YPos.TOP)
        self.txt(box_w * 0.45, 7, money(v.totals.get("PayableAmount", 0), v.currency) + " ", fill=True, align="R",
                 new_x=XPos.LMARGIN, new_y=YPos.NEXT)
        self.set_text_color(0, 0, 0)
        self.set_y(max(left_bottom, self.get_y()) + 2)

        self.set_font("helvetica", "I", 8)
        self.mtxt(0, 4, f"Son: {amount_in_words(v.totals.get('PayableAmount', 0), v.currency)}",
                  new_x=XPos.LMARGIN, new_y=YPos.NEXT)
        self.ln(2)

    def _notes(self):
        if not self.view.notes:
            return
        self._section_title("OBSERVACIONES")
        self.set_font("helvetica", "", 8)
        for note in self.view.notes:
            self.mtxt(0, 4, note, align="L", new_x=XPos.LMARGIN, new_y=YPos.NEXT)


def _fit(size_px: tuple[int, int], max_w: float, max_h: float) -> tuple[float, float]:
    """Tamaño en mm que cabe en max_w x max_h conservando la proporción de la imagen."""
    width, height = size_px
    scale = min(max_w / width, max_h / height)
    return width * scale, height * scale


def render_pdf(xml: bytes, names: dict | None = None, validation: dict | None = None,
               logo: bytes | None = None) -> bytes:
    """PDF a partir del XML firmado. `validation` = {"date", "time"} del ApplicationResponse, si se conoce;
    `logo` = PNG del logo de la empresa (ver app/documents/logo.py)."""
    return _DocumentPDF(parse_document(xml, names), validation, logo).render()
