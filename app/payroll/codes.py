"""Constantes, tablas y cálculos del anexo técnico de nómina electrónica versión 1.0."""

import hashlib
from calendar import monthrange
from datetime import date
from decimal import Decimal

PAYROLL_TYPE_DOCUMENT_ID = 9
ADJUSTMENT_TYPE_DOCUMENT_ID = 10
PAYROLL_TYPE_DOCUMENT_IDS = (PAYROLL_TYPE_DOCUMENT_ID, ADJUSTMENT_TYPE_DOCUMENT_ID)

XML_TYPE_PAYROLL = "102"  # tabla 5.5.7
XML_TYPE_ADJUSTMENT = "103"
VERSION = {
    XML_TYPE_PAYROLL: "V1.0: Documento Soporte de Pago de Nómina Electrónica",
    XML_TYPE_ADJUSTMENT: "V1.0: Nota de Ajuste de Documento Soporte de Pago de Nómina Electrónica",
}
NAMESPACE = {
    XML_TYPE_PAYROLL: "dian:gov:co:facturaelectronica:NominaIndividual",
    XML_TYPE_ADJUSTMENT: "dian:gov:co:facturaelectronica:NominaIndividualDeAjuste",
}
CUNE_ALGORITHM = "CUNE-SHA384"
PAYMENT_FORM = "1"  # tabla 5.3.3.1: solo "Contado"
LANGUAGE = "es"

NOTE_REPLACE = 1  # tabla 5.5.8
NOTE_DELETE = 2
NOTE_TYPES = {NOTE_REPLACE: "Reemplazar", NOTE_DELETE: "Eliminar"}

# Tabla 5.2.1. El XSD define NumeroDocumento como entero, así que no admite documentos alfanuméricos.
WORKER_IDENTIFICATION_CODES = {"11", "12", "13", "21", "22", "31", "41", "42", "47", "50", "91"}

# Tabla 5.5.5. El anexo no se ha actualizado con los recargos dominicales de la Ley 2466 de 2025: son el valor por
# defecto y el JSON puede informar otro porcentaje.
OVERTIME_PERCENTAGES = {
    "HED": Decimal("25.00"),
    "HEN": Decimal("75.00"),
    "HRN": Decimal("35.00"),
    "HEDDF": Decimal("100.00"),
    "HRDDF": Decimal("75.00"),
    "HENDF": Decimal("150.00"),
    "HRNDF": Decimal("110.00"),
}
DISABILITY_TYPES = {1: "Común", 2: "Profesional", 3: "Laboral"}  # tabla 5.5.6

TOTAL_TOLERANCE = Decimal("2.00")  # numeral 1.1.1.1

DIAN_URLS = {
    "1": "https://vpfe.dian.gov.co/WcfDianCustomerServices.svc",
    "2": "https://vpfe-hab.dian.gov.co/WcfDianCustomerServices.svc",
}


def cune(number: str, issue_date: str, issue_time: str, accrued: str, deductions: str, total: str, nit: str,
         worker_document: str, xml_type: str, pin: str, environment: str) -> str:
    """CUNE (numeral 8.1): SHA-384 de los valores tal como van en el XML, sin separadores."""
    source = (f"{number}{issue_date}{issue_time}{accrued}{deductions}{total}{nit}{worker_document}{xml_type}{pin}"
              f"{environment}")
    return hashlib.sha384(source.encode("utf-8")).hexdigest()


def software_security_code(software_id: str, pin: str, number: str) -> str:
    return hashlib.sha384(f"{software_id}{pin}{number}".encode("utf-8")).hexdigest()


def worked_time(start: date, end: date) -> int:
    """Días laborados desde el ingreso, ambos inclusive, con año de 360 días y mes de 30 (numeral 8.3.1)."""
    def day(value: date) -> int:
        return 30 if value.day == monthrange(value.year, value.month)[1] else min(value.day, 30)

    first = min(start.day, 30)
    return max(1, (end.year - start.year) * 360 + (end.month - start.month) * 30 + day(end) - first + 1)
