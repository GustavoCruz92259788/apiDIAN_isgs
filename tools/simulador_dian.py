"""Simulador local del web service de la DIAN para nómina electrónica. SOLO PARA DESARROLLO.

    .venv/Scripts/uvicorn tools.simulador_dian:app --port 9000

Comprueba el ZIP, el XSD oficial, la firma y que ni el CUNE ni el número se hayan enviado antes. No reproduce las demás reglas
de validación de la DIAN: que un documento pase aquí no garantiza que la DIAN lo acepte. Requiere requirements-dev.txt.

Para probar un rechazo, incluya en `notes` el texto SIMULAR RECHAZO. Lo recibido se guarda en memoria y se pierde al
detener el simulador.
"""

import base64
import binascii
import io
import uuid
import zipfile
from pathlib import Path
from xml.sax.saxutils import escape

from fastapi import FastAPI, Request, Response
from lxml import etree
from signxml import XMLVerifier

XSD_DIR = Path(__file__).resolve().parent.parent / "tests" / "xsd" / "maindoc"
SCHEMAS = {root: etree.XMLSchema(etree.parse(str(XSD_DIR / f"{root}ElectronicaXSDV1.0.6.xsd")))
           for root in ("NominaIndividual", "NominaIndividualDeAjuste")}
WCF = "http://wcf.dian.colombia"
SOAP = "http://www.w3.org/2003/05/soap-envelope"
REJECT_NOTE = "SIMULAR RECHAZO"
MAX_XML_BYTES = 10_000_000

app = FastAPI(title="Simulador DIAN - nómina electrónica (solo desarrollo)")
accepted: dict[str, dict] = {}  # CUNE -> resultado
numbers: set[tuple] = set()  # (tipo de documento, NIT del empleador, número)
zips: dict[str, dict] = {}  # ZipKey -> resultado


def _parser() -> etree.XMLParser:
    return etree.XMLParser(resolve_entities=False, no_network=True)


def _result(errors: list[str], warnings: list[str] = (), key: str = "", file_name: str = "") -> dict:
    if errors:
        code, description = "99", "Validación contiene errores en campos mandatorios."
    else:
        code, description = "00", "Procesado Correctamente."
    return {"valid": not errors, "code": code, "description": f"[SIMULADOR] {description}",
            "messages": [*errors, *warnings], "key": key, "file_name": file_name}


def _read_zip(content: str) -> tuple[str, bytes]:
    try:
        with zipfile.ZipFile(io.BytesIO(base64.b64decode(content, validate=True))) as zf:
            entries = zf.infolist()
            if len(entries) != 1 or entries[0].file_size > MAX_XML_BYTES:
                raise ValueError("el ZIP debe contener un solo XML")
            return entries[0].filename, zf.read(entries[0])
    except (binascii.Error, zipfile.BadZipFile) as exc:
        raise ValueError(f"no es un ZIP válido en base64 ({exc})") from exc


def validate(content: str) -> dict:
    try:
        file_name, xml = _read_zip(content)
        root = etree.fromstring(xml, _parser())
    except (ValueError, etree.XMLSyntaxError) as exc:
        return _result([f"Archivo: {exc}."])

    schema = SCHEMAS.get(etree.QName(root).localname)
    if schema is None:
        return _result([f"Documento {etree.QName(root).localname} no soportado: el simulador solo recibe nómina."],
                       file_name=file_name)

    errors, warnings = [], []
    schema.validate(root)
    # libxml2 no admite enteros de más de ~24 dígitos, y los seriales de los certificados reales los tienen.
    errors += [f"XSD: {e.message}" for e in schema.error_log if "X509SerialNumber" not in e.message]

    certificate = root.findtext(".//{http://www.w3.org/2000/09/xmldsig#}X509Certificate")
    try:
        pem = f"-----BEGIN CERTIFICATE-----\n{certificate}\n-----END CERTIFICATE-----\n"
        XMLVerifier().verify(xml, x509_cert=pem, expect_references=3)
    except Exception as exc:  # noqa: BLE001 - cualquier fallo al verificar es una firma inválida
        errors.append(f"Firma: {type(exc).__name__}: {exc}")

    info = root.find(".//{*}InformacionGeneral")
    key = info.get("CUNE", "") if info is not None else ""
    sequence, employer = root.find(".//{*}NumeroSecuenciaXML"), root.find(".//{*}Empleador")
    number = (etree.QName(root).localname, None if employer is None else employer.get("NIT"),
              None if sequence is None else sequence.get("Numero"))
    if key in accepted or number in numbers:
        errors.append("Regla: 90, Rechazo: Documento procesado anteriormente.")
    if any((note.text or "").strip().upper() == REJECT_NOTE for note in root.iter("{*}Notas")):
        errors.append("Rechazo solicitado con la nota SIMULAR RECHAZO.")
    for predecessor in root.xpath("//@CUNEPred"):
        if predecessor not in accepted:
            warnings.append("Notificación: el simulador no ha recibido la nómina que se ajusta "
                            f"(CUNE {predecessor[:12]}...); la DIAN la rechazaría si no existe.")

    result = _result(errors, warnings, key, file_name)
    if not errors:
        accepted[key] = result
        numbers.add(number)
    return result


def _dian_response(result: dict) -> str:
    messages = "".join(f"<c:string>{escape(m)}</c:string>" for m in result["messages"])
    return (f'<b:ErrorMessage xmlns:c="http://schemas.microsoft.com/2003/10/Serialization/Arrays">{messages}</b:ErrorMessage>'
            f"<b:IsValid>{str(result['valid']).lower()}</b:IsValid><b:StatusCode>{result['code']}</b:StatusCode>"
            f"<b:StatusDescription>{escape(result['description'])}</b:StatusDescription><b:StatusMessage/>"
            f"<b:XmlDocumentKey>{escape(result['key'])}</b:XmlDocumentKey>"
            f"<b:XmlFileName>{escape(result['file_name'])}</b:XmlFileName>")


def _envelope(body: str, status: int = 200) -> Response:
    return Response(f'<s:Envelope xmlns:s="{SOAP}"><s:Body>{body}</s:Body></s:Envelope>', status,
                    media_type="application/soap+xml")


def _fault(reason: str) -> Response:
    return _envelope('<s:Fault><s:Code><s:Value>s:Sender</s:Value></s:Code><s:Reason><s:Text xml:lang="es">'
                     f"[SIMULADOR] {escape(reason)}</s:Text></s:Reason></s:Fault>", 500)


NOT_FOUND = {"valid": False, "code": "66", "description": "[SIMULADOR] NSU no encontrado", "messages": [], "key": "",
             "file_name": ""}


@app.post("/{path:path}")
async def service(path: str, request: Request) -> Response:
    try:
        root = etree.fromstring(await request.body(), _parser())
    except etree.XMLSyntaxError as exc:
        return _fault(f"El sobre SOAP no es XML válido: {exc}")
    operation = root.find(f"{{{SOAP}}}Body/{{{WCF}}}*")
    if operation is None:
        return _fault("El sobre SOAP no trae ninguna operación de la DIAN.")
    name = etree.QName(operation).localname
    params = {etree.QName(p).localname: p.text or "" for p in operation}

    if name == "SendNominaSync":
        content = _dian_response(validate(params.get("contentFile", "")))
    elif name == "SendTestSetAsync":
        zip_key = str(uuid.uuid4())
        zips[zip_key] = validate(params.get("contentFile", ""))
        content = f"<b:ErrorMessageList/><b:ZipKey>{zip_key}</b:ZipKey>"
    elif name == "GetStatusZip":
        content = f"<b:DianResponse>{_dian_response(zips.get(params.get('trackId', ''), NOT_FOUND))}</b:DianResponse>"
    elif name == "GetStatus":
        content = _dian_response(accepted.get(params.get("trackId", "").lower(), NOT_FOUND))
    else:
        return _fault(f"La operación {name} no está simulada: el simulador solo atiende nómina electrónica.")
    return _envelope(f'<{name}Response xmlns="{WCF}"><{name}Result '
                     f'xmlns:b="http://schemas.datacontract.org/2004/07/DianResponse">{content}</{name}Result></{name}Response>')


@app.get("/")
def home() -> dict:
    return {"name": app.title, "aceptados": len(accepted), "set_de_pruebas": len(zips)}
