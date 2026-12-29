"""Contenedor electrónico AttachedDocument (Anexo técnico 1.9, numerales 6.4 y 9.1).

Lleva el documento firmado (factura, nota crédito o débito) junto con el ApplicationResponse con el que la DIAN lo
validó. Es lo que se entrega al adquiriente: un ZIP con el AttachedDocument (y opcionalmente el PDF) por correo.
"""

import base64
import binascii
import io
import zipfile
from datetime import datetime
from types import SimpleNamespace

from lxml import etree
from markupsafe import Markup
from sqlalchemy.orm import Session

from app import models
from app.config import get_settings
from app.dian import COLOMBIA_TZ
from app.dian.certificate import CertificateBundle
from app.dian.xades import XadesSigner
from app.documents.builder import _env, UnprocessableError, dian_client, find_value, load_certificate, next_file
from app.documents.logo import load_logo
from app.documents.pdf import catalog_names, render_pdf
from app.payroll.codes import PAYROLL_TYPE_DOCUMENT_IDS

ATTACHED_TYPE_DOCUMENT_ID = 8  # prefijo "ad" en el nombre de archivo (numeral 6.7)
_PARSER = etree.XMLParser(resolve_entities=False, no_network=True, huge_tree=True)


def _cdata(xml: bytes) -> Markup:
    text = xml.decode("utf-8")
    if "]]>" in text:  # no puede ir dentro de un CDATA; en documentos UBL no ocurre
        raise UnprocessableError({"document": ["El XML contiene ']]>' y no se puede incluir en un CDATA."]})
    return Markup(f"<![CDATA[{text}]]>")


def _first(root, local_name: str, parent: str | None = None) -> str | None:
    """Primer elemento con ese nombre local: hijo directo de la raíz, o hijo de `parent` en cualquier nivel."""
    path = f"//*[local-name()='{parent}']/*[local-name()='{local_name}']" if parent else f"/*/*[local-name()='{local_name}']"
    found = root.xpath(path)
    return found[0].text if found else None


def _party(root, accounting_node: str) -> SimpleNamespace:
    """Toma el PartyTaxScheme del emisor o del adquiriente directamente del documento firmado."""
    ns = {"cac": "urn:oasis:names:specification:ubl:schema:xsd:CommonAggregateComponents-2",
          "cbc": "urn:oasis:names:specification:ubl:schema:xsd:CommonBasicComponents-2"}
    (pts,) = root.xpath(f"cac:{accounting_node}/cac:Party/cac:PartyTaxScheme", namespaces=ns)
    company_id = pts.find("cbc:CompanyID", ns)
    return SimpleNamespace(
        registration_name=pts.findtext("cbc:RegistrationName", namespaces=ns),
        company_id=company_id.text,
        scheme_id=company_id.get("schemeID"),
        scheme_name=company_id.get("schemeName"),
        tax_level_code=pts.findtext("cbc:TaxLevelCode", namespaces=ns),
        tax_scheme_id=pts.findtext("cac:TaxScheme/cbc:ID", namespaces=ns),
        tax_scheme_name=pts.findtext("cac:TaxScheme/cbc:Name", namespaces=ns),
        trade_name=root.xpath(f"cac:{accounting_node}/cac:Party/cac:PartyName/cbc:Name/text()", namespaces=ns),
        email=(root.xpath(f"cac:{accounting_node}/cac:Party/cac:Contact/cbc:ElectronicMail/text()", namespaces=ns)
               or [None])[0],
    )


def application_response_from_dian(client, document: models.IssuedDocument) -> bytes:
    """Consulta GetStatus por CUFE/CUDE y devuelve el ApplicationResponse; 422 si la DIAN no lo validó."""
    response = client.get_status(document.uuid)
    is_valid = find_value(response, "IsValid")
    if (is_valid or "").lower() != "true":
        errors = {"dian": [m for m in (find_value(response, "StatusCode"), find_value(response, "StatusDescription"),
                                       find_value(response, "StatusMessage")) if m]}
        messages = _error_messages(response)
        if messages:
            errors["rules"] = messages
        raise UnprocessableError(errors, message="La DIAN no ha validado el documento.")
    encoded = find_value(response, "XmlBase64Bytes")
    if not encoded:
        raise UnprocessableError({"dian": ["La respuesta de la DIAN no incluye el ApplicationResponse."]})
    return base64.b64decode(encoded)


def _error_messages(response) -> list[str]:
    def walk(data):
        if isinstance(data, dict):
            for key, value in data.items():
                if key == "ErrorMessage" and isinstance(value, dict):
                    strings = value.get("string", [])
                    yield from strings if isinstance(strings, list) else [strings]
                else:
                    yield from walk(value)
        elif isinstance(data, list):
            for item in data:
                yield from walk(item)
    return [m for m in walk(response) if isinstance(m, str)]


def _decode_application_response(value: str) -> bytes:
    try:
        xml = base64.b64decode(value, validate=True)
        etree.fromstring(xml, _PARSER)
    except (binascii.Error, ValueError, etree.XMLSyntaxError):
        raise UnprocessableError({"application_response": ["Debe ser el XML del ApplicationResponse en base64."]})
    return xml


def create_attached_document(
    db: Session,
    user: models.User,
    document: models.IssuedDocument,
    application_response_b64: str | None = None,
    include_pdf: bool = True,
) -> dict:
    if document.type_document_id in PAYROLL_TYPE_DOCUMENT_IDS:
        raise UnprocessableError({"document": ["La nómina electrónica no se entrega en un AttachedDocument."]})
    company = user.company
    cert: CertificateBundle = load_certificate(company)

    if application_response_b64:
        response_xml = _decode_application_response(application_response_b64)
    else:
        response_xml = application_response_from_dian(dian_client(company, cert), document)

    try:
        document_xml = document.xml_path.read_bytes()
    except OSError:
        raise UnprocessableError({"document": [f"No se encontró el XML firmado {document.xml_file_name}."]})

    doc_root = etree.fromstring(document_xml, _PARSER)
    ar_root = etree.fromstring(response_xml, _PARSER)
    response = SimpleNamespace(
        issue_date=_first(ar_root, "IssueDate"),
        issue_time=_first(ar_root, "IssueTime"),
        code=_first(ar_root, "ResponseCode", parent="Response"),
    )
    if not (response.issue_date and response.issue_time and response.code):
        raise UnprocessableError({"application_response": ["No tiene IssueDate, IssueTime o Response/ResponseCode."]})

    sender = _party(doc_root, "AccountingSupplierParty")
    receiver = _party(doc_root, "AccountingCustomerParty")
    uuid = doc_root.xpath("*[local-name()='UUID']")[0]

    file_name, consecutive = next_file(db, company, ATTACHED_TYPE_DOCUMENT_ID, ".xml")
    now = datetime.now(COLOMBIA_TZ)
    issue_date = max(now.strftime("%Y-%m-%d"), document.issue_date, response.issue_date)
    raw = _env.get_template("attached_document.xml.j2").render(
        environment=company.type_environment.code,
        id=consecutive,
        issue_date=issue_date,
        issue_time=now.strftime("%H:%M:%S-05:00"),
        document=SimpleNamespace(number=document.number, uuid=document.uuid,
                                 scheme_name=uuid.get("schemeName") or "CUFE-SHA384"),
        sender=sender,
        receiver=receiver,
        response=response,
        document_cdata=_cdata(document_xml),
        response_cdata=_cdata(response_xml),
    )
    parser = etree.XMLParser(remove_blank_text=True, strip_cdata=False, resolve_entities=False, no_network=True,
                             huge_tree=True)
    root = etree.fromstring(raw.lstrip().encode("utf-8"), parser)
    unsigned = etree.tostring(root.getroottree(), pretty_print=True, xml_declaration=True, encoding="UTF-8",
                              standalone=False)
    signed = XadesSigner(cert).sign(unsigned).xml

    # Para el adquiriente: un único ZIP con el AttachedDocument y, opcionalmente, el PDF de la representación
    # gráfica (numeral 9.1; los nombres de archivo los acuerdan las partes).
    zip_name = file_name.removesuffix(".xml") + ".zip"
    pdf_name = None
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(file_name, signed)
        if include_pdf:
            pdf_name = f"{document.number}.pdf"
            zf.writestr(pdf_name, render_pdf(document_xml, catalog_names(db),
                                             {"date": response.issue_date, "time": response.issue_time},
                                             logo=load_logo(company.id)))
    zip_bytes = buffer.getvalue()

    folder = get_settings().storage_path / "attached" / str(company.id)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / file_name).write_bytes(signed)
    (folder / zip_name).write_bytes(zip_bytes)
    (folder / f"ar-{document.uuid[:16]}-{consecutive}.xml").write_bytes(response_xml)

    document.attached_document_file_name = file_name
    db.commit()

    type_code = (_first(doc_root, "InvoiceTypeCode") or _first(doc_root, "CreditNoteTypeCode")
                 or document.type_document.code)
    trade_name = sender.trade_name[0] if sender.trade_name else sender.registration_name
    return {
        "message": f"Contenedor {file_name} generado con éxito",
        "cufe": document.uuid,
        "file_name": file_name,
        "zip_file_name": zip_name,
        "pdf_file_name": pdf_name,
        "AttachedDocumentBase64": base64.b64encode(signed).decode("ascii"),
        "ZipBase64": base64.b64encode(zip_bytes).decode("ascii"),
        # Asunto del correo al adquiriente (numeral 9.1): NIT;Nombre;Número;Tipo de documento;Nombre comercial
        "email_subject": ";".join([sender.company_id, sender.registration_name, document.number, type_code, trade_name]),
        "validation_code": response.code,
        # Correo de recepción del adquiriente informado en el documento (numeral 9) y datos para el mensaje.
        "receiver_email": receiver.email,
        "receiver_name": receiver.registration_name,
        "sender_name": sender.registration_name,
        "sender_id": sender.company_id,
    }
