"""Representación gráfica (PDF) de la nómina individual y su nota de ajuste, a partir del XML firmado.

Reutiliza el encabezado y el pie de la factura. El QR lleva los datos del numeral 13.1 del anexo de nómina.
"""

from dataclasses import dataclass, field
from decimal import Decimal

from fpdf import FontFace, XPos, YPos
from lxml import etree
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import models
from app.documents.pdf import (ACCENT, FOOTER_HEIGHT_MM, GRAY, NS, QR_QUIET_ZONE_MM, DocumentView, Party, _DocumentPDF,
                               amount_in_words, latin1, money, quantity)
from app.payroll.codes import CUNE_ALGORITHM, DISABILITY_TYPES, NOTE_TYPES

# Concepto que se muestra por cada elemento o, si el elemento lleva varios valores, por elemento y atributo.
_OVERTIME = {
    "HED": "Hora extra diurna", "HEN": "Hora extra nocturna", "HRN": "Recargo nocturno",
    "HEDDF": "Hora extra diurna dominical y festiva", "HRDDF": "Recargo diurno dominical y festivo",
    "HENDF": "Hora extra nocturna dominical y festiva", "HRNDF": "Recargo nocturno dominical y festivo",
}
_ACCRUED = {
    ("Basico", "SueldoTrabajado"): "Sueldo",
    ("Transporte", "AuxilioTransporte"): "Auxilio de transporte",
    ("Transporte", "ViaticoManuAlojS"): "Viáticos, manutención y alojamiento salariales",
    ("Transporte", "ViaticoManuAlojNS"): "Viáticos, manutención y alojamiento no salariales",
    **{(tag, "Pago"): label for tag, label in _OVERTIME.items()},
    ("VacacionesComunes", "Pago"): "Vacaciones disfrutadas",
    ("VacacionesCompensadas", "Pago"): "Vacaciones compensadas",
    ("Primas", "Pago"): "Prima de servicios",
    ("Primas", "PagoNS"): "Prima no salarial",
    ("Cesantias", "Pago"): "Cesantías",
    ("Cesantias", "PagoIntereses"): "Intereses de cesantías",
    ("Incapacidad", "Pago"): "Incapacidad",
    ("LicenciaMP", "Pago"): "Licencia de maternidad o paternidad",
    ("LicenciaR", "Pago"): "Licencia remunerada",
    ("LicenciaNR", None): "Licencia no remunerada",
    ("Bonificacion", "BonificacionS"): "Bonificación salarial",
    ("Bonificacion", "BonificacionNS"): "Bonificación no salarial",
    ("Auxilio", "AuxilioS"): "Auxilio salarial",
    ("Auxilio", "AuxilioNS"): "Auxilio no salarial",
    ("HuelgaLegal", None): "Huelga legal",
    ("OtroConcepto", "ConceptoS"): "Otro concepto salarial",
    ("OtroConcepto", "ConceptoNS"): "Otro concepto no salarial",
    ("Compensacion", "CompensacionO"): "Compensación ordinaria",
    ("Compensacion", "CompensacionE"): "Compensación extraordinaria",
    ("BonoEPCTV", "PagoS"): "Bono salarial",
    ("BonoEPCTV", "PagoNS"): "Bono no salarial",
    ("BonoEPCTV", "PagoAlimentacionS"): "Bono de alimentación salarial",
    ("BonoEPCTV", "PagoAlimentacionNS"): "Bono de alimentación no salarial",
    ("Comision", None): "Comisión",
    ("PagoTercero", None): "Pago a terceros",
    ("Anticipo", None): "Anticipo",
    ("Dotacion", None): "Dotación",
    ("ApoyoSost", None): "Apoyo de sostenimiento",
    ("Teletrabajo", None): "Teletrabajo",
    ("BonifRetiro", None): "Bonificación por retiro",
    ("Indemnizacion", None): "Indemnización",
    ("Reintegro", None): "Reintegro",
}
_DEDUCTIONS = {
    ("Salud", "Deduccion"): "Salud",
    ("FondoPension", "Deduccion"): "Fondo de pensión",
    ("FondoSP", "DeduccionSP"): "Fondo de solidaridad pensional",
    ("FondoSP", "DeduccionSub"): "Fondo de subsistencia",
    ("Sindicato", "Deduccion"): "Sindicato",
    ("Sancion", "SancionPublic"): "Sanción pública",
    ("Sancion", "SancionPriv"): "Sanción privada",
    ("Libranza", "Deduccion"): "Libranza",
    ("PagoTercero", None): "Pago a terceros",
    ("Anticipo", None): "Anticipo",
    ("OtraDeduccion", None): "Otra deducción",
    ("PensionVoluntaria", None): "Pensión voluntaria",
    ("RetencionFuente", None): "Retención en la fuente",
    ("AFC", None): "Ahorro AFC",
    ("Cooperativa", None): "Cooperativa",
    ("EmbargoFiscal", None): "Embargo fiscal",
    ("PlanComplementarios", None): "Plan complementario de salud",
    ("Educacion", None): "Educación",
    ("Reintegro", None): "Reintegro",
    ("Deuda", None): "Deuda",
}


@dataclass
class PayrollView(DocumentView):
    note_type: str | None = None
    worker: dict = field(default_factory=dict)
    general: list[tuple[str, str]] = field(default_factory=list)
    accrued: list[tuple[str, str, str]] = field(default_factory=list)
    deductions: list[tuple[str, str, str]] = field(default_factory=list)


def payroll_names(db: Session, xml: bytes) -> dict:
    """Nombres de los catálogos que usa el documento."""
    root = etree.fromstring(xml)
    codes = {v for a in ("MunicipioCiudad", "LugarTrabajoMunicipioCiudad") for v in root.xpath(f"//@{a}")}

    def by_code(model):
        return {row.code: row.name for row in db.scalars(select(model))}

    return {
        "cities": {m.code: (m.name, m.department.name) for m in db.scalars(
            select(models.Municipality).where(models.Municipality.code.in_(codes)))},
        "id_types": by_code(models.TypeDocumentIdentification),
        "periods": by_code(models.PayrollPeriod),
        "contracts": by_code(models.TypeContract),
        "worker_types": by_code(models.TypeWorker),
        "methods": by_code(models.PaymentMethod),
    }


def _count(value: str, unit: str) -> str:
    return f"{quantity(value)} {unit}{'' if Decimal(value) == 1 else 's'}"


def _detail(node) -> str:
    parts = []
    a = node.attrib
    tag = etree.QName(node).localname
    if tag == "Basico":
        parts.append(_count(a["DiasTrabajados"], "día"))
    if tag == "Incapacidad":
        parts.append(DISABILITY_TYPES.get(int(a["Tipo"]), a["Tipo"]))
    if "Cantidad" in a:
        parts.append(_count(a["Cantidad"], "hora" if tag in _OVERTIME else "día"))
    if "Porcentaje" in a and tag != "FondoSP":
        parts.append(f"{quantity(a['Porcentaje'])}%")
    start = a.get("FechaInicio") or a.get("HoraInicio")
    end = a.get("FechaFin") or a.get("HoraFin")
    if start or end:
        parts.append(" a ".join(v.replace("T", " ") for v in (start, end) if v))
    text = a.get("DescripcionConcepto") or a.get("Descripcion")
    if text:
        parts.append(text)
    return ", ".join(parts)


def _concepts(parent, labels: dict) -> list[tuple[str, str, str]]:
    rows = []
    for node in parent.iterdescendants():
        tag = etree.QName(node).localname
        if (tag, None) in labels:
            value = money(node.text) if node.text and node.text.strip() else ""
            rows.append((labels[tag, None], _detail(node), value))
            continue
        for attribute, value in node.attrib.items():
            if (tag, attribute) in labels and (Decimal(value) or tag in ("Basico", "Salud", "FondoPension")):
                detail = _detail(node)
                if tag == "FondoSP":
                    percent = node.get("Porcentaje" if attribute == "DeduccionSP" else "PorcentajeSub")
                    detail = f"{quantity(percent)}%" if percent else ""
                rows.append((labels[tag, attribute], detail, money(value)))
    return rows


def parse_payroll(xml: bytes, names: dict) -> PayrollView:
    root = etree.fromstring(xml, etree.XMLParser(resolve_entities=False, no_network=True, huge_tree=True))
    note_type = root.findtext("{*}TipoNota")
    body = root if note_type is None else root.find("{*}" + NOTE_TYPES[int(note_type)])

    def node(tag):
        return body.find("{*}" + tag)

    info, employer, number = node("InformacionGeneral"), node("Empleador"), node("NumeroSecuenciaXML").get("Numero")
    provider, worker = node("ProveedorXML"), node("Trabajador")
    city, department = names["cities"].get(employer.get("MunicipioCiudad"), ("", ""))
    qr_url = node("CodigoQR").text
    totals = {tag: body.findtext("{*}" + tag) or "0.00"
              for tag in ("DevengadosTotal", "DeduccionesTotal", "ComprobanteTotal")}
    qr = [("NumNIE", number), ("FecNIE", info.get("FechaGen")), ("HorNIE", info.get("HoraGen"))]
    if note_type is not None:
        qr.append(("TipoNota", note_type))
    qr.append(("NitNIE", employer.get("NIT")))
    if worker is not None:
        qr += [("DocEmp", worker.get("NumeroDocumento")), ("ValDev", totals["DevengadosTotal"]),
               ("ValDed", totals["DeduccionesTotal"]), ("ValTol", totals["ComprobanteTotal"])]
    qr += [("CUNE", info.get("CUNE")), ("QRCode", qr_url)]

    view = PayrollView(
        kind=etree.QName(root).localname,
        number=number,
        uuid=info.get("CUNE"),
        uuid_scheme=CUNE_ALGORITHM.split("-")[0],
        issue_date=info.get("FechaGen"),
        issue_time=info.get("HoraGen"),
        environment=info.get("Ambiente"),
        currency="COP",
        qr_text=qr_url,
        qr_payload="\n".join(f"{key}: {value}" for key, value in qr),
        supplier=Party(name=employer.get("RazonSocial") or "", company_id=employer.get("NIT"), dv=employer.get("DV"),
                       id_type="NIT", address=employer.get("Direccion"), city=city, department=department),
        customer=Party(),
        signing_time=(root.xpath("//xades:SigningTime/text()", namespaces=NS) or [None])[0],
        notes=[n.text for n in body.findall("{*}Notas") if n.text],
        software_id=provider.get("SoftwareID"),
        provider_id=provider.get("NIT"),
        note_type=note_type,
        totals=totals,
    )
    predecessor = node("ReemplazandoPredecesor") if node("ReemplazandoPredecesor") is not None else node("EliminandoPredecesor")
    if predecessor is not None:
        view.reference = {"number": predecessor.get("NumeroPred"), "uuid": predecessor.get("CUNEPred"),
                          "date": predecessor.get("FechaGenPred")}
    if worker is None:
        return view

    w, period, payment = worker.attrib, node("Periodo"), node("Pago")
    work_city, work_department = names["cities"].get(w["LugarTrabajoMunicipioCiudad"], ("", ""))
    view.worker = {
        "Nombre": " ".join(p for p in (w["PrimerNombre"], w.get("OtrosNombres"), w["PrimerApellido"],
                                       w["SegundoApellido"]) if p),
        "Identificación": f"{names['id_types'].get(w['TipoDocumento'], '')} {w['NumeroDocumento']}".strip(),
        "Tipo de trabajador": names["worker_types"].get(w["TipoTrabajador"], w["TipoTrabajador"]),
        "Tipo de contrato": names["contracts"].get(w["TipoContrato"], w["TipoContrato"]),
        "Sueldo": money(w["Sueldo"]) + (" (salario integral)" if w["SalarioIntegral"] == "true" else ""),
        "Lugar de trabajo": ", ".join(p for p in (work_city, work_department) if p),
        "Fecha de ingreso": period.get("FechaIngreso"),
    }
    if w.get("CodigoTrabajador"):
        view.worker["Código"] = w["CodigoTrabajador"]
    if period.get("FechaRetiro"):
        view.worker["Fecha de retiro"] = period.get("FechaRetiro")
    view.general = [
        ("Periodo", f"{period.get('FechaLiquidacionInicio')} a {period.get('FechaLiquidacionFin')}"),
        ("Periodicidad", names["periods"].get(info.get("PeriodoNomina"), "")),
        ("Fechas de pago", ", ".join(d.text for d in node("FechasPagos"))),
        ("Medio de pago", names["methods"].get(payment.get("Metodo"), payment.get("Metodo"))),
    ]
    if payment.get("Banco"):
        view.general += [("Banco", payment.get("Banco")),
                         ("Cuenta", f"{payment.get('TipoCuenta')} {payment.get('NumeroCuenta')}")]
    view.accrued = _concepts(node("Devengados"), _ACCRUED)
    view.deductions = _concepts(node("Deducciones"), _DEDUCTIONS)
    rounding = body.findtext("{*}Redondeo")
    if rounding and Decimal(rounding):
        view.totals["Redondeo"] = rounding
    return view


class _PayrollPDF(_DocumentPDF):
    titles = {"NominaIndividual": "NÓMINA ELECTRÓNICA", "NominaIndividualDeAjuste": "NOTA DE AJUSTE DE NÓMINA"}
    representation = {
        "NominaIndividual": "Representación gráfica del documento soporte de pago de nómina electrónica",
        "NominaIndividualDeAjuste": "Representación gráfica de la nota de ajuste del documento soporte de pago de "
                                    "nómina electrónica",
    }

    def render(self) -> bytes:
        v = self.view
        self.add_page()
        self._header_block()
        if v.reference:
            self._predecessor()
        if v.worker:
            self._grid("TRABAJADOR", list(v.worker.items()))
            self._grid("PERIODO Y PAGO", v.general)
            self._concept_table("Devengados", v.accrued, v.totals["DevengadosTotal"])
            self._concept_table("Deducciones", v.deductions, v.totals["DeduccionesTotal"])
            self._net_total()
        self._notes()
        return bytes(self.output())

    def _predecessor(self):
        r, action = self.view.reference, NOTE_TYPES[int(self.view.note_type)]
        self._section_title("DOCUMENTO QUE SE AJUSTA")
        full = self.w - 20
        self._pair(full, "Tipo de ajuste", action, new_line=True)
        self._pair(full, "Documento", f"{r['number']} del {r['date']}", new_line=True)
        self.set_font("helvetica", "", 6.5)
        self.set_text_color(*GRAY)
        self.mtxt(0, 3, f"CUNE: {r['uuid']}", new_x=XPos.LMARGIN, new_y=YPos.NEXT)
        self.set_text_color(0, 0, 0)
        self.ln(2)

    def _grid(self, title: str, items: list[tuple[str, str]]):
        self._section_title(title)
        column = (self.w - 20) / 2
        for i in range(0, len(items), 2):
            pair = items[i:i + 2]
            for j, (label, value) in enumerate(pair):
                self._pair(column, label, value, new_line=j == len(pair) - 1)
        self.ln(2)

    def _concept_table(self, title: str, rows: list[tuple[str, str, str]], total: str):
        self.set_font("helvetica", "", 7.5)
        heading = FontFace(emphasis="BOLD", color=(255, 255, 255), fill_color=ACCENT)
        with self.table(col_widths=(70, 94, 32), line_height=3.8, headings_style=heading,
                        borders_layout="HORIZONTAL_LINES", text_align=("LEFT", "LEFT", "RIGHT"), padding=0.7) as table:
            for row in ((title, "Detalle", "Valor"), *rows):
                cells = table.row()
                for value in row:
                    cells.cell(latin1(value))
            cells = table.row(style=FontFace(emphasis="BOLD"))
            cells.cell(latin1(f"Total {title.lower()}"), colspan=2)
            cells.cell(latin1(money(total)))
        self.ln(3)

    def _net_total(self):
        v = self.view
        if self.get_y() + 20 > self.h - FOOTER_HEIGHT_MM - QR_QUIET_ZONE_MM - 2:
            self.add_page()
        if "Redondeo" in v.totals:
            self.set_font("helvetica", "", 8)
            self.txt(0, 4.5, f"Redondeo informado: {money(v.totals['Redondeo'])}", align="R", new_x=XPos.LMARGIN,
                     new_y=YPos.NEXT)
        width = 88
        self.set_x(self.w - 10 - width)
        self.set_fill_color(*ACCENT)
        self.set_text_color(255, 255, 255)
        self.set_font("helvetica", "B", 10)
        self.txt(width * 0.5, 7, " NETO PAGADO", fill=True, new_x=XPos.RIGHT, new_y=YPos.TOP)
        self.txt(width * 0.5, 7, money(v.totals["ComprobanteTotal"]) + " ", fill=True, align="R",
                 new_x=XPos.LMARGIN, new_y=YPos.NEXT)
        self.set_text_color(0, 0, 0)
        self.ln(1)
        self.set_font("helvetica", "I", 8)
        self.mtxt(0, 4, f"Son: {amount_in_words(v.totals['ComprobanteTotal'])}", new_x=XPos.LMARGIN, new_y=YPos.NEXT)
        self.ln(2)


def render_payroll_pdf(xml: bytes, names: dict, logo: bytes | None = None) -> bytes:
    return _PayrollPDF(parse_payroll(xml, names), None, logo).render()
