import base64
import copy
import hashlib
import io
import zipfile
from pathlib import Path

import httpx
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding
from fastapi.testclient import TestClient
from lxml import etree
from signxml import XMLVerifier
from sqlalchemy import select

from app import models
from app.database import SessionLocal
from app.dian import soap
from app.dian.codes import CREDIT_NOTE_CONCEPTS, DEBIT_NOTE_CONCEPTS, PROFILE_ID, QR_URL, STS_NAMESPACE
from app.dian.xades import XadesSigner
from app.logs import redact_existing
from app.main import app
from tests.conftest import P12_PASSWORD

NS = {
    "ds": "http://www.w3.org/2000/09/xmldsig#",
    "xades": "http://uri.etsi.org/01903/v1.3.2#",
    "cac": "urn:oasis:names:specification:ubl:schema:xsd:CommonAggregateComponents-2",
    "cbc": "urn:oasis:names:specification:ubl:schema:xsd:CommonBasicComponents-2",
    "sts": STS_NAMESPACE,
    "soap": "http://www.w3.org/2003/05/soap-envelope",
    "wsa": "http://www.w3.org/2005/08/addressing",
    "wsse": "http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-wssecurity-secext-1.0.xsd",
    "wsu": "http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-wssecurity-utility-1.0.xsd",
    "wcf": "http://wcf.dian.colombia",
}
TECHNICAL_KEY = "fc8eac422eba16e22ffd8c6f94b3f40a6e38162c"
SOFTWARE_ID = "56f2ae4e-9812-4fad-9255-08fcfcd5ccb0"
PIN = "12345"
XSD_DIR = Path(__file__).parent / "xsd"

FAKE_RESPONSE = (
    '<s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope" xmlns:a="http://www.w3.org/2005/08/addressing">'
    '<s:Header><a:Action s:mustUnderstand="1">http://wcf.dian.colombia/IWcfDianCustomerServices/SendBillAsyncResponse</a:Action></s:Header>'
    '<s:Body><SendBillAsyncResponse xmlns="http://wcf.dian.colombia">'
    '<SendBillAsyncResult xmlns:b="http://schemas.datacontract.org/2004/07/UploadDocumentResponse">'
    "<b:ErrorMessageList/><b:ZipKey>zip-key-123</b:ZipKey>"
    "</SendBillAsyncResult></SendBillAsyncResponse></s:Body></s:Envelope>"
)

# ApplicationResponse simplificado como el que devuelve la DIAN al validar (ResponseCode 02 = documento validado).
FAKE_APPLICATION_RESPONSE = (
    '<?xml version="1.0" encoding="utf-8" standalone="no"?>'
    '<ApplicationResponse xmlns="urn:oasis:names:specification:ubl:schema:xsd:ApplicationResponse-2" '
    'xmlns:cac="urn:oasis:names:specification:ubl:schema:xsd:CommonAggregateComponents-2" '
    'xmlns:cbc="urn:oasis:names:specification:ubl:schema:xsd:CommonBasicComponents-2">'
    "<cbc:UBLVersionID>UBL 2.1</cbc:UBLVersionID><cbc:ID>9876</cbc:ID>"
    "<cbc:IssueDate>2026-11-14</cbc:IssueDate><cbc:IssueTime>08:30:00-05:00</cbc:IssueTime>"
    "<cac:DocumentResponse><cac:Response><cbc:ResponseCode>02</cbc:ResponseCode>"
    "<cbc:Description>Documento validado por la DIAN</cbc:Description></cac:Response></cac:DocumentResponse>"
    "</ApplicationResponse>"
).encode()

DIAN_STATE = {"valid": True}


def fake_get_status_response() -> bytes:
    if DIAN_STATE["valid"]:
        result = ("<b:ErrorMessage xmlns:c=\"http://schemas.microsoft.com/2003/10/Serialization/Arrays\"/>"
                  "<b:IsValid>true</b:IsValid><b:StatusCode>00</b:StatusCode>"
                  "<b:StatusDescription>Procesado Correctamente.</b:StatusDescription>"
                  f"<b:XmlBase64Bytes>{base64.b64encode(FAKE_APPLICATION_RESPONSE).decode()}</b:XmlBase64Bytes>")
    else:
        result = ("<b:ErrorMessage xmlns:c=\"http://schemas.microsoft.com/2003/10/Serialization/Arrays\">"
                  "<c:string>Regla: FAD06, Rechazo: Valor del CUFE no está calculado correctamente.</c:string>"
                  "<c:string>Regla: FAJ44b, Rechazo: Nit o Documento de Identificación informado No corresponde.</c:string>"
                  "</b:ErrorMessage><b:IsValid>false</b:IsValid><b:StatusCode>99</b:StatusCode>"
                  "<b:StatusDescription>Validación contiene errores en campos mandatorios.</b:StatusDescription>")
    return (
        '<s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope"><s:Body>'
        '<GetStatusResponse xmlns="http://wcf.dian.colombia"><GetStatusResult '
        'xmlns:b="http://schemas.datacontract.org/2004/07/DianResponse" '
        f'xmlns:i="http://www.w3.org/2001/XMLSchema-instance">{result}</GetStatusResult></GetStatusResponse>'
        "</s:Body></s:Envelope>"
    ).encode()

# Inconsistencia conocida del XSD oficial de la DIAN: enumera tipos de documento en @schemeID de ProviderID y
# AuthorizationProviderID, pero el anexo (reglas FAB22/FAB34) exige allí el DV. Los XML de ejemplo de la propia
# DIAN fallan igual, así que se ignora solo este error.
KNOWN_XSD_ISSUES = ("ProviderID', attribute 'schemeID'", "AuthorizationProviderID', attribute 'schemeID'")


def _b64sha256(data: bytes) -> str:
    return base64.b64encode(hashlib.sha256(data).digest()).decode()


def _c14n(node, exclusive=False, prefixes=None) -> bytes:
    return etree.tostring(node, method="c14n", exclusive=exclusive, inclusive_ns_prefixes=prefixes, with_comments=False)


@pytest.fixture(scope="module")
def ubl_schema():
    base = XSD_DIR.resolve().as_uri()
    wrapper = f"""<xsd:schema xmlns:xsd="http://www.w3.org/2001/XMLSchema" targetNamespace="urn:wrapper">
      <xsd:import namespace="urn:oasis:names:specification:ubl:schema:xsd:Invoice-2" schemaLocation="{base}/maindoc/UBL-Invoice-2.1.xsd"/>
      <xsd:import namespace="urn:oasis:names:specification:ubl:schema:xsd:CreditNote-2" schemaLocation="{base}/maindoc/UBL-CreditNote-2.1.xsd"/>
      <xsd:import namespace="urn:oasis:names:specification:ubl:schema:xsd:DebitNote-2" schemaLocation="{base}/maindoc/UBL-DebitNote-2.1.xsd"/>
      <xsd:import namespace="urn:oasis:names:specification:ubl:schema:xsd:AttachedDocument-2" schemaLocation="{base}/maindoc/UBL-AttachedDocument-2.1.xsd"/>
      <xsd:import namespace="{STS_NAMESPACE}" schemaLocation="{base}/maindoc/DIAN_UBL_Structures.xsd"/>
    </xsd:schema>"""
    return etree.XMLSchema(etree.fromstring(wrapper.encode()))


def assert_valid_xsd(schema, xml: bytes):
    schema.validate(etree.fromstring(xml))
    errors = [e.message for e in schema.error_log if not any(k in e.message for k in KNOWN_XSD_ISSUES)]
    assert errors == [], errors


@pytest.fixture(scope="module")
def sent():
    """Captura lo que se envía a la DIAN en lugar de hacer la llamada real."""
    calls = []

    def fake_post(url, content, headers, timeout, verify):
        calls.append({"url": url, "content": content, "headers": headers})
        if b"<wcf:GetStatus>" in content:
            return httpx.Response(200, content=fake_get_status_response())
        return httpx.Response(200, content=FAKE_RESPONSE.encode())

    original = soap.httpx.post
    soap.httpx.post = fake_post
    yield calls
    soap.httpx.post = original


@pytest.fixture(scope="module")
def client(sent):
    with TestClient(app) as c:
        yield c


@pytest.fixture(scope="module")
def token(client, p12_bytes):
    r = client.post("/ubl2.1/config/900123456/7", json={
        "type_document_identification_id": 6, "type_organization_id": 1, "type_liability_ids": [3, 2],
        "party_tax_scheme_id": 1, "business_name": "Empresa de Prueba SAS", "municipality_id": 1006,
        "merchant_registration": "0000000-00", "address": "Calle 1 # 2-3", "phone": "3001234567",
        "email": "empresa@example.com",
    })
    assert r.status_code == 200, r.text
    tok = r.json()["token"]
    h = {"Authorization": f"Bearer {tok}"}

    r = client.put("/ubl2.1/config/software", headers=h, json={"id": SOFTWARE_ID, "pin": PIN})
    assert r.status_code == 200, r.text
    r = client.put("/ubl2.1/config/certificate", headers=h, json={
        "certificate": base64.b64encode(p12_bytes).decode(), "password": P12_PASSWORD})
    assert r.status_code == 200, r.text
    r = client.put("/ubl2.1/config/resolution", headers=h, json={
        "type_document_id": 1, "prefix": "SETP", "resolution": 18760000001, "resolution_date": "2019-01-19",
        "technical_key": TECHNICAL_KEY, "from": 990000000, "to": 995000000,
        "date_from": "2019-01-19", "date_to": "2030-01-19"})
    assert r.status_code == 200, r.text
    for type_document_id, prefix in ((4, "NC"), (5, "ND")):
        r = client.put("/ubl2.1/config/resolution", headers=h, json={
            "type_document_id": type_document_id, "prefix": prefix, "from": 1, "to": 1000})
        assert r.status_code == 200, r.text
    return tok


def _customer():
    return {"identification_number": "123456789", "dv": "1", "type_document_identification_id": 3,
            "type_organization_id": 2, "municipality_id": 1,
            "name": "Cliente de Prueba", "phone": "3109876543", "address": "Carrera 4 # 5-6",
            "email": "cliente@example.com"}


def _line():
    return {"unit_measure_id": 70, "invoiced_quantity": "1", "line_extension_amount": "100000.00",
            "free_of_charge_indicator": False,
            "allowance_charges": [{"charge_indicator": False, "allowance_charge_reason": "Descuento",
                                   "amount": "0.00", "base_amount": "100000.00"}],
            "tax_totals": [{"tax_id": 1, "tax_amount": "19000.00", "taxable_amount": "100000.00", "percent": "19"}],
            "description": "Producto de prueba", "code": "P001", "type_item_identification_id": 4,
            "price_amount": "100000.00", "base_quantity": "1"}


def _totals():
    return {"line_extension_amount": "100000.00", "tax_exclusive_amount": "100000.00",
            "tax_inclusive_amount": "119000.00", "allowance_total_amount": "0.00",
            "charge_total_amount": "0.00", "payable_amount": "119000.00"}


def _tax_totals():
    return [{"tax_id": 1, "tax_amount": "19000.00", "taxable_amount": "100000.00", "percent": "19"}]


def invoice_payload(number=990000001):
    return {"type_document_id": 1, "number": number, "date": "2026-11-13", "time": "10:20:30",
            "due_date": "2026-12-13", "notes": ["Gracias por su compra"], "customer": _customer(),
            "payment_form": {"payment_form_id": 2, "payment_method_id": 47, "payment_due_date": "2026-12-13",
                             "duration_measure": "30"},
            "tax_totals": _tax_totals(), "legal_monetary_totals": _totals(), "invoice_lines": [_line()]}


def _zip_xml(response_json) -> tuple[str, bytes]:
    zip_bytes = base64.b64decode(base64.b64decode(response_json["ZipBase64Bytes"]))
    with zipfile.ZipFile(io.BytesIO(zip_bytes)) as zf:
        (name,) = zf.namelist()
        return name, zf.read(name)


def verify_xades(xml: bytes) -> etree._Element:
    """Verificación independiente de la firma XMLDSig/XAdES sobre los bytes finales."""
    root = etree.fromstring(xml)
    sig = root.find(".//ds:Signature", NS)
    cert_b64 = sig.findtext("ds:KeyInfo/ds:X509Data/ds:X509Certificate", namespaces=NS)
    cert = x509.load_der_x509_certificate(base64.b64decode(cert_b64))

    refs = sig.findall("ds:SignedInfo/ds:Reference", NS)
    assert len(refs) == 3
    # 1) documento completo con transformación enveloped
    doc_copy = copy.deepcopy(root)
    s = doc_copy.find(".//ds:Signature", NS)
    s.getparent().remove(s)
    assert refs[0].findtext("ds:DigestValue", namespaces=NS) == _b64sha256(_c14n(doc_copy.getroottree()))
    # 2) KeyInfo y 3) SignedProperties
    for ref in refs[1:]:
        target_id = ref.get("URI")[1:]
        (target,) = root.xpath(f"//*[@Id='{target_id}']")
        assert ref.findtext("ds:DigestValue", namespaces=NS) == _b64sha256(_c14n(target))
    # SignatureValue
    signature = base64.b64decode(sig.findtext("ds:SignatureValue", namespaces=NS))
    cert.public_key().verify(signature, _c14n(sig.find("ds:SignedInfo", NS)), padding.PKCS1v15(), hashes.SHA256())

    # Verificación con signxml (implementación independiente).
    pem = cert.public_bytes(serialization.Encoding.PEM)
    results = XMLVerifier().verify(xml, x509_cert=pem, expect_references=3)
    assert len(results) == 3
    return root


def verify_ws_security(envelope: bytes) -> etree._Element:
    root = etree.fromstring(envelope)
    sig = root.find("soap:Header/wsse:Security/ds:Signature", NS)
    to = root.find("soap:Header/wsa:To", NS)
    ref = sig.find("ds:SignedInfo/ds:Reference", NS)
    assert ref.get("URI") == "#" + to.get(f"{{{NS['wsu']}}}Id")
    assert ref.findtext("ds:DigestValue", namespaces=NS) == _b64sha256(_c14n(to, True, ["soap", "wcf"]))
    token = root.findtext("soap:Header/wsse:Security/wsse:BinarySecurityToken", namespaces=NS)
    cert = x509.load_der_x509_certificate(base64.b64decode(token))
    signature = base64.b64decode(sig.findtext("ds:SignatureValue", namespaces=NS))
    signed_info = _c14n(sig.find("ds:SignedInfo", NS), True, ["wsa", "soap", "wcf"])
    cert.public_key().verify(signature, signed_info, padding.PKCS1v15(), hashes.SHA256())
    return root


def expected_unique_code(root, key: str, totals_node: str) -> str:
    def x(path):
        r = root.xpath(path, namespaces=NS)
        return r[0].text if r else None

    def tax(code):
        return x(f"cac:TaxTotal[cac:TaxSubtotal/cac:TaxCategory/cac:TaxScheme/cbc:ID='{code}']/cbc:TaxAmount") or "0.00"

    source = (x("cbc:ID") + x("cbc:IssueDate") + x("cbc:IssueTime") + x(f"cac:{totals_node}/cbc:LineExtensionAmount")
              + "01" + tax("01") + "04" + tax("04") + "03" + tax("03") + x(f"cac:{totals_node}/cbc:PayableAmount")
              + x("cac:AccountingSupplierParty/cac:Party/cac:PartyTaxScheme/cbc:CompanyID")
              + x("cac:AccountingCustomerParty/cac:Party/cac:PartyTaxScheme/cbc:CompanyID")
              + key + x("cbc:ProfileExecutionID"))
    return hashlib.sha384(source.encode()).hexdigest()


def _note_payload(kind: str, number: int, **extra):
    lines_field = "credit_note_lines" if kind == "credit" else "debit_note_lines"
    totals_field = "legal_monetary_totals" if kind == "credit" else "requested_monetary_totals"
    payload = {"type_document_id": 4 if kind == "credit" else 5, "number": number, "date": "2026-11-13",
               "time": "11:00:00", "customer": _customer(), totals_field: _totals(), lines_field: [_line(), _line()],
               "tax_totals": _tax_totals(),
               "billing_reference": {"number": "SETP990000001", "uuid": "a" * 96, "issue_date": "2026-11-13"},
               "discrepancy_response_code": 1}
    payload.update(extra)
    return payload


# --------------------------------------------------------------------------- pruebas


def test_invoice_full_flow(client, token, sent, ubl_schema):
    r = client.post("/ubl2.1/invoice", headers={"Authorization": f"Bearer {token}"}, json=invoice_payload())
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["message"] == "Factura electrónica de Venta #SETP990000001 generada con éxito"
    assert body["ResponseDian"]["Envelope"]["Body"]["SendBillAsyncResponse"]["SendBillAsyncResult"]["ZipKey"] == "zip-key-123"

    name, xml = _zip_xml(body)
    assert name == body["xml_file_name"]
    assert name.startswith("fv0900123456000") and name.endswith(".xml") and len(name) == len("fv") + 10 + 3 + 2 + 8 + 4
    assert body["zip_file_name"].startswith("z0900123456000")

    assert_valid_xsd(ubl_schema, xml)
    root = verify_xades(xml)
    assert root.findtext("cbc:ID", namespaces=NS) == "SETP990000001"
    assert root.findtext("cbc:IssueTime", namespaces=NS) == "10:20:30-05:00"
    assert root.findtext("cbc:ProfileExecutionID", namespaces=NS) == "2"
    cufe = root.findtext("cbc:UUID", namespaces=NS)
    assert cufe == body["cufe"] == expected_unique_code(root, TECHNICAL_KEY, "LegalMonetaryTotal")
    assert root.findtext(".//sts:SoftwareSecurityCode", namespaces=NS) == hashlib.sha384(
        f"{SOFTWARE_ID}{PIN}SETP990000001".encode()).hexdigest()
    assert root.find(".//sts:InvoiceControl", NS) is not None
    # El certificado firmante y la CA aparecen en SigningCertificate.
    assert len(root.findall(".//xades:SigningCertificate/xades:Cert", NS)) == 2

    # Sobre SOAP firmado con WS-Security
    envelope = verify_ws_security(sent[-1]["content"])
    assert envelope.findtext("soap:Header/wsa:Action", namespaces=NS).endswith("/SendBillAsync")
    assert envelope.findtext("soap:Body/wcf:SendBillAsync/wcf:fileName", namespaces=NS) == "SETP990000001.xml"
    content = envelope.findtext("soap:Body/wcf:SendBillAsync/wcf:contentFile", namespaces=NS)
    assert base64.b64decode(content) == base64.b64decode(base64.b64decode(body["ZipBase64Bytes"]))


def test_invoice_follows_annex_1_9(client, token):
    r = client.post("/ubl2.1/invoice", headers={"Authorization": f"Bearer {token}"}, json=invoice_payload(990000003))
    assert r.status_code == 200, r.text
    _, xml = _zip_xml(r.json())
    root = etree.fromstring(xml)
    assert root.nsmap["sts"] == "dian:gov:co:facturaelectronica:Structures-2-1"
    assert root.findtext("cbc:ProfileID", namespaces=NS) == "DIAN 2.1: Factura Electrónica de Venta"
    assert root.findtext("cbc:CustomizationID", namespaces=NS) == "10"
    assert root.findtext("cbc:DueDate", namespaces=NS) == "2026-12-13"
    assert root.findtext("cbc:Note", namespaces=NS) == "Gracias por su compra"
    # FAB36: URL de consulta (habilitación, ambiente 2) + CUFE
    assert root.findtext(".//sts:QRCode", namespaces=NS) == QR_URL["2"] + r.json()["cufe"]

    supplier = root.find("cac:AccountingSupplierParty/cac:Party/cac:PartyTaxScheme", NS)
    level = supplier.find("cbc:TaxLevelCode", NS)
    assert level.text == "O-23;O-15" and "listName" not in level.attrib
    assert supplier.findtext("cac:TaxScheme/cbc:ID", namespaces=NS) == "01"
    customer = root.find("cac:AccountingCustomerParty/cac:Party/cac:PartyTaxScheme", NS)
    assert customer.findtext("cbc:TaxLevelCode", namespaces=NS) == "R-99-PN"
    assert [customer.findtext("cac:TaxScheme/cbc:ID", namespaces=NS),
            customer.findtext("cac:TaxScheme/cbc:Name", namespaces=NS)] == ["ZZ", "No aplica"]
    # El cliente no tiene matrícula mercantil: no se informa CorporateRegistrationScheme vacío.
    assert root.find("cac:AccountingCustomerParty//cac:CorporateRegistrationScheme", NS) is None

    payment = root.find("cac:PaymentMeans", NS)
    assert [payment.findtext("cbc:ID", namespaces=NS), payment.findtext("cbc:PaymentMeansCode", namespaces=NS),
            payment.findtext("cbc:PaymentDueDate", namespaces=NS)] == ["2", "47", "2026-12-13"]
    assert root.find("cac:PaymentTerms", NS) is None

    item_id = root.find("cac:InvoiceLine/cac:Item/cac:StandardItemIdentification/cbc:ID", NS)
    assert item_id.get("schemeID") == "999" and "schemeAgencyID" not in item_id.attrib


def test_invoice_test_set(client, token, sent):
    r = client.post("/ubl2.1/invoice/test-set-uuid", headers={"Authorization": f"Bearer {token}"},
                    json=invoice_payload(990000002))
    assert r.status_code == 200, r.text
    envelope = verify_ws_security(sent[-1]["content"])
    assert envelope.findtext("soap:Body/wcf:SendTestSetAsync/wcf:testSetId", namespaces=NS) == "test-set-uuid"
    # El consecutivo del nombre de archivo avanza con cada envío (la primera factura usó el 1).
    assert int(r.json()["xml_file_name"][-12:-4]) > 1


def test_credit_note_uses_cude(client, token, ubl_schema):
    r = client.post("/ubl2.1/credit-note", headers={"Authorization": f"Bearer {token}"},
                    json=_note_payload("credit", 1))
    assert r.status_code == 200, r.text
    _, xml = _zip_xml(r.json())
    assert_valid_xsd(ubl_schema, xml)
    root = verify_xades(xml)
    assert etree.QName(root).localname == "CreditNote"
    assert root.findtext("cbc:ProfileID", namespaces=NS) == PROFILE_ID["CreditNote"]
    assert root.findtext("cbc:CustomizationID", namespaces=NS) == "20"
    assert root.findtext("cbc:CreditNoteTypeCode", namespaces=NS) == "91"
    assert root.findtext("cbc:UUID", namespaces=NS) == expected_unique_code(root, PIN, "LegalMonetaryTotal")
    assert root.findtext(".//sts:QRCode", namespaces=NS).endswith(root.findtext("cbc:UUID", namespaces=NS))
    assert [e.text for e in root.findall("cac:CreditNoteLine/cbc:ID", NS)] == ["1", "2"]
    discrepancy = root.find("cac:DiscrepancyResponse", NS)
    assert discrepancy.findtext("cbc:ReferenceID", namespaces=NS) == "SETP990000001"
    assert discrepancy.findtext("cbc:ResponseCode", namespaces=NS) == "1"
    assert discrepancy.findtext("cbc:Description", namespaces=NS) == CREDIT_NOTE_CONCEPTS[1]
    assert root.find("cac:BillingReference", NS) is not None


def test_credit_note_without_reference(client, token, ubl_schema):
    h = {"Authorization": f"Bearer {token}"}
    payload = _note_payload("credit", 2, customization_id=22, billing_reference=None, discrepancy_response_code=6,
                            invoice_period={"start_date": "2026-10-01", "end_date": "2026-10-31"})
    r = client.post("/ubl2.1/credit-note", headers=h, json=payload)
    assert r.status_code == 200, r.text
    _, xml = _zip_xml(r.json())
    assert_valid_xsd(ubl_schema, xml)
    root = etree.fromstring(xml)
    assert root.findtext("cbc:CustomizationID", namespaces=NS) == "22"
    assert root.find("cac:BillingReference", NS) is None
    assert root.findtext("cac:InvoicePeriod/cbc:StartDate", namespaces=NS) == "2026-10-01"
    assert root.find("cac:DiscrepancyResponse/cbc:ReferenceID", NS) is None
    assert root.findtext("cac:DiscrepancyResponse/cbc:Description", namespaces=NS) == CREDIT_NOTE_CONCEPTS[6]

    # Sin periodo, o anulando una factura (CBF03a), se rechaza.
    del payload["invoice_period"]
    assert client.post("/ubl2.1/credit-note", headers=h, json=payload).status_code == 422
    payload.update(invoice_period={"start_date": "2026-10-01", "end_date": "2026-10-31"}, discrepancy_response_code=2)
    r = client.post("/ubl2.1/credit-note", headers=h, json=payload)
    assert r.status_code == 422 and "CBF03a" in r.text


def test_debit_note_uses_requested_monetary_total(client, token, ubl_schema):
    r = client.post("/ubl2.1/debit-note", headers={"Authorization": f"Bearer {token}"},
                    json=_note_payload("debit", 1, discrepancy_response_code=3))
    assert r.status_code == 200, r.text
    _, xml = _zip_xml(r.json())
    assert_valid_xsd(ubl_schema, xml)
    root = verify_xades(xml)
    assert root.findtext("cbc:ProfileID", namespaces=NS) == PROFILE_ID["DebitNote"]
    assert root.findtext("cbc:CustomizationID", namespaces=NS) == "30"
    assert root.find("cac:RequestedMonetaryTotal", NS) is not None
    assert root.findtext("cac:DiscrepancyResponse/cbc:Description", namespaces=NS) == DEBIT_NOTE_CONCEPTS[3]
    assert root.findtext("cbc:UUID", namespaces=NS) == expected_unique_code(root, PIN, "RequestedMonetaryTotal")


@pytest.mark.parametrize(("totals", "key", "expected"), [
    # Anexo 1.9, numeral 11.1.2: ejemplo de CUFE de factura electrónica de venta
    (("323200000129", "2019-01-16", "10:53:10-05:00", "1500000.00", "285000.00", None, None, "1785000.00",
      "700085371", "800199436", "1"),
     "693ff6f2a553c3646a063436fd4dd9ded0311471",
     "8bb918b19ba22a694f1da11c643b5e9de39adf60311cf179179e9b33381030bcd4c3c3f156c506ed5908f9276f5bd9b4"),
    # Numeral 11.1.4.1: CUDE con PIN del software (contingencia), incluye ICA
    (("8110007871", "2019-02-20", "16:46:55-05:00", "235.28", "19.00", None, "8.28", "262.56",
      "900373076", "8355990", "2"),
     "12345",
     "955327eb55f8bdf16d069358a063d87e1577a292cb088ec186ed60bbc38e750b7b3980659b278ead789b95f9c51a9ef7"),
    # Numeral 11.1.4.3: CUDE de nota crédito
    (("8110007871", "2019-01-12", "07:00:00-05:00", "5000.00", "950.00", None, None, "5950.00",
      "900373076", "8355990", "1"),
     "12301",
     "907e4444decc9e59c160a2fb3b6659b33dc5b632a5008922b9a62f83f757b1c448e47f5867f2b50dbdb96f48c7681168"),
])
def test_unique_code_matches_annex_examples(totals, key, expected):
    number, date, time, value, iva, inc, ica, total, supplier, customer, env = totals

    def tax(code, amount):
        if amount is None:
            return ""
        return (f"<cac:TaxTotal><cbc:TaxAmount>{amount}</cbc:TaxAmount><cac:TaxSubtotal><cac:TaxCategory>"
                f"<cac:TaxScheme><cbc:ID>{code}</cbc:ID></cac:TaxScheme></cac:TaxCategory></cac:TaxSubtotal></cac:TaxTotal>")

    xml = (f'<Invoice xmlns="urn:oasis:names:specification:ubl:schema:xsd:Invoice-2" xmlns:cac="{NS["cac"]}" '
           f'xmlns:cbc="{NS["cbc"]}"><cbc:ProfileExecutionID>{env}</cbc:ProfileExecutionID><cbc:ID>{number}</cbc:ID>'
           f'<cbc:UUID/><cbc:IssueDate>{date}</cbc:IssueDate><cbc:IssueTime>{time}</cbc:IssueTime>'
           f'<cac:AccountingSupplierParty><cac:Party><cac:PartyTaxScheme><cbc:CompanyID>{supplier}</cbc:CompanyID>'
           f'</cac:PartyTaxScheme></cac:Party></cac:AccountingSupplierParty>'
           f'<cac:AccountingCustomerParty><cac:Party><cac:PartyTaxScheme><cbc:CompanyID>{customer}</cbc:CompanyID>'
           f'</cac:PartyTaxScheme></cac:Party></cac:AccountingCustomerParty>'
           f'{tax("01", iva)}{tax("04", inc)}{tax("03", ica)}'
           f'<cac:LegalMonetaryTotal><cbc:LineExtensionAmount>{value}</cbc:LineExtensionAmount>'
           f'<cbc:PayableAmount>{total}</cbc:PayableAmount></cac:LegalMonetaryTotal></Invoice>')
    root = etree.fromstring(xml)
    signer = XadesSigner(None, technical_key=key)
    assert signer._unique_code(root) == expected


def test_status_document(client, token, sent):
    r = client.post("/ubl2.1/status/document/abc", headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 200, r.text
    envelope = verify_ws_security(sent[-1]["content"])
    assert envelope.findtext("soap:Body/wcf:GetStatus/wcf:trackId", namespaces=NS) == "abc"


def test_validation_errors_use_laravel_format(client, token):
    h = {"Authorization": f"Bearer {token}"}
    bad = invoice_payload()
    bad["customer"]["municipality_id"] = 999999
    r = client.post("/ubl2.1/invoice", headers=h, json=bad)
    assert r.status_code == 422
    assert r.json()["errors"] == {"customer.municipality_id": ["El customer.municipality_id seleccionado no es válido."]}

    bad = invoice_payload(number=5)
    r = client.post("/ubl2.1/invoice", headers=h, json=bad)
    assert r.status_code == 422 and "number" in r.json()["errors"]

    r = client.post("/ubl2.1/invoice", headers=h, json={"type_document_id": 1})
    assert r.status_code == 422 and "invoice_lines" in r.json()["errors"]


def test_legacy_fields_are_rejected_with_guidance(client, token):
    bad = invoice_payload()
    bad["customer"]["type_liability_id"] = 22
    r = client.post("/ubl2.1/invoice", headers={"Authorization": f"Bearer {token}"}, json=bad)
    assert r.status_code == 422 and "type_liability_ids" in r.text


def test_requires_token(client):
    assert client.post("/ubl2.1/invoice", json=invoice_payload()).status_code == 401
    assert client.post("/ubl2.1/invoice", headers={"Authorization": "Bearer wrong"}, json=invoice_payload()).status_code == 401


def test_logs_redact_secrets(client, token):
    with SessionLocal() as db:
        logs = db.scalars(select(models.Log)).all()
    cert_logs = [log for log in logs if log.payload["uri"] == "/ubl2.1/config/certificate"]
    assert cert_logs and cert_logs[0].payload["body"] == {"certificate": "***", "password": "***"}
    resolutions = [log.payload["body"] for log in logs if log.payload["uri"] == "/ubl2.1/config/resolution"]
    keys = [body["technical_key"] for body in resolutions if "technical_key" in body]
    assert keys and set(keys) == {"***"}


def test_redact_existing_logs(client):
    old = {"uri": "/ubl2.1/config/software", "body": {"id": "abc", "pin": "12345", "list": [{"technical_key": "k", "n": 1}]}}
    with SessionLocal() as db:
        log = models.Log(payload=old)
        db.add(log)
        db.commit()
        log_id = log.id
        assert redact_existing(db) == 1
    with SessionLocal() as db:
        assert db.get(models.Log, log_id).payload == {
            "uri": "/ubl2.1/config/software", "body": {"id": "abc", "pin": "***", "list": [{"technical_key": "***", "n": 1}]}}
        assert redact_existing(db) == 0


# --------------------------------------------------------------------------- AttachedDocument

AD_NS = {**NS, "ad": "urn:oasis:names:specification:ubl:schema:xsd:AttachedDocument-2"}


def _attached(body) -> tuple[bytes, etree._Element]:
    xml = base64.b64decode(body["AttachedDocumentBase64"])
    return xml, etree.fromstring(xml, etree.XMLParser(strip_cdata=False))


def test_attached_document_from_dian(client, token, sent, ubl_schema):
    h = {"Authorization": f"Bearer {token}"}
    invoice = client.post("/ubl2.1/invoice", headers=h, json=invoice_payload(990000004)).json()
    cufe = invoice["cufe"]
    _, signed_invoice = _zip_xml(invoice)
    with SessionLocal() as db:
        stored = db.scalars(select(models.IssuedDocument).where(models.IssuedDocument.uuid == cufe)).one()
        assert (stored.number, stored.zip_key, stored.xml_file_name) == ("SETP990000004", "zip-key-123",
                                                                          invoice["xml_file_name"])

    r = client.post(f"/ubl2.1/attached-document/{cufe}", headers=h)
    assert r.status_code == 200, r.text
    body = r.json()
    # Se consultó GetStatus con el CUFE.
    status = etree.fromstring(sent[-1]["content"])
    assert status.findtext("soap:Body/wcf:GetStatus/wcf:trackId", namespaces=NS) == cufe

    assert body["file_name"].startswith("ad0900123456000") and len(body["file_name"]) == 29
    xml, root = _attached(body)
    assert b"<![CDATA[<?xml" in xml  # el documento va en CDATA (numeral 6.4, AE37)
    assert_valid_xsd(ubl_schema, xml)
    verify_xades(xml)  # firmado por el emisor

    assert root.findtext("cbc:CustomizationID", namespaces=AD_NS) == "Documentos adjuntos"
    assert root.findtext("cbc:ProfileID", namespaces=AD_NS) == "Factura Electrónica de Venta"
    assert root.findtext("cbc:DocumentType", namespaces=AD_NS) == "Contenedor de Factura Electrónica"
    assert root.findtext("cbc:ParentDocumentID", namespaces=AD_NS) == "SETP990000004"
    assert root.findtext("cbc:IssueDate", namespaces=AD_NS) >= "2026-11-14"  # no anterior a lo que contiene
    sender = root.find("cac:SenderParty/cac:PartyTaxScheme", AD_NS)
    assert sender.findtext("cbc:CompanyID", namespaces=AD_NS) == "900123456"
    assert sender.find("cbc:CompanyID", AD_NS).get("schemeID") == "7"
    assert sender.findtext("cbc:TaxLevelCode", namespaces=AD_NS) == "O-23;O-15"
    receiver = root.find("cac:ReceiverParty/cac:PartyTaxScheme", AD_NS)
    assert receiver.findtext("cbc:CompanyID", namespaces=AD_NS) == "123456789"
    assert receiver.findtext("cac:TaxScheme/cbc:ID", namespaces=AD_NS) == "ZZ"

    # El documento embebido es byte a byte el firmado y su firma sigue siendo verificable por el adquiriente.
    embedded = root.findtext("cac:Attachment/cac:ExternalReference/cbc:Description", namespaces=AD_NS)
    assert embedded.encode() == signed_invoice
    verify_xades(embedded.encode())

    reference = root.find("cac:ParentDocumentLineReference/cac:DocumentReference", AD_NS)
    assert reference.findtext("cbc:ID", namespaces=AD_NS) == "SETP990000004"
    assert reference.find("cbc:UUID", AD_NS).text == cufe
    assert reference.find("cbc:UUID", AD_NS).get("schemeName") == "CUFE-SHA384"
    assert reference.findtext("cbc:DocumentType", namespaces=AD_NS) == "ApplicationResponse"
    ar = reference.findtext("cac:Attachment/cac:ExternalReference/cbc:Description", namespaces=AD_NS)
    assert ar.encode() == FAKE_APPLICATION_RESPONSE
    result = reference.find("cac:ResultOfVerification", AD_NS)
    assert [result.findtext(f"cbc:{t}", namespaces=AD_NS) for t in
            ("ValidationResultCode", "ValidationDate", "ValidationTime")] == ["02", "2026-11-14", "08:30:00-05:00"]

    # ZIP para el adquiriente y asunto del correo (numeral 9.1)
    with zipfile.ZipFile(io.BytesIO(base64.b64decode(body["ZipBase64"]))) as zf:
        assert zf.namelist() == [body["file_name"], "SETP990000004.pdf"] and zf.read(body["file_name"]) == xml
    assert body["email_subject"] == "900123456;Empresa de Prueba SAS;SETP990000004;01;Empresa de Prueba SAS"


def test_attached_document_with_given_application_response(client, token, sent):
    h = {"Authorization": f"Bearer {token}"}
    note = client.post("/ubl2.1/credit-note", headers=h, json=_note_payload("credit", 3)).json()
    calls = len(sent)
    r = client.post(f"/ubl2.1/attached-document/{note['cufe']}", headers=h,
                    json={"application_response": base64.b64encode(FAKE_APPLICATION_RESPONSE).decode()})
    assert r.status_code == 200, r.text
    assert len(sent) == calls  # no se consultó a la DIAN
    _, root = _attached(r.json())
    uuid = root.find("cac:ParentDocumentLineReference/cac:DocumentReference/cbc:UUID", AD_NS)
    assert uuid.get("schemeName") == "CUDE-SHA384"
    assert r.json()["email_subject"].split(";")[2:4] == ["NC3", "91"]

    bad = client.post(f"/ubl2.1/attached-document/{note['cufe']}", headers=h,
                      json={"application_response": "no es base64 de un xml"})
    assert bad.status_code == 422 and "application_response" in bad.json()["errors"]


def test_attached_document_rejected_by_dian(client, token):
    h = {"Authorization": f"Bearer {token}"}
    cufe = client.post("/ubl2.1/invoice", headers=h, json=invoice_payload(990000005)).json()["cufe"]
    DIAN_STATE["valid"] = False
    try:
        r = client.post(f"/ubl2.1/attached-document/{cufe}", headers=h)
    finally:
        DIAN_STATE["valid"] = True
    assert r.status_code == 422
    body = r.json()
    assert body["message"] == "La DIAN no ha validado el documento."
    assert body["errors"]["dian"][0] == "99"
    assert any("FAD06" in m for m in body["errors"]["rules"])


def test_attached_document_unknown_document(client, token):
    r = client.post("/ubl2.1/attached-document/" + "f" * 96, headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 404


# --------------------------------------------------------------------------- PDF (representación gráfica)


def _pdf_pages(data: bytes) -> list[str]:
    from pypdf import PdfReader
    return [" ".join(page.extract_text().split()) for page in PdfReader(io.BytesIO(data)).pages]


def test_document_pdf(client, token):
    h = {"Authorization": f"Bearer {token}"}
    payload = invoice_payload(990000006)
    payload["invoice_lines"] = [{**_line(), "description": f"Producto de prueba {i}", "code": f"P{i:03d}"}
                                for i in range(1, 61)]  # fuerza varias páginas
    cufe = client.post("/ubl2.1/invoice", headers=h, json=payload).json()["cufe"]

    r = client.get(f"/ubl2.1/document/{cufe}/pdf", headers=h)
    assert r.status_code == 200, r.text
    assert r.headers["content-type"] == "application/pdf"
    assert 'filename="SETP990000006.pdf"' in r.headers["content-disposition"]
    pages = _pdf_pages(r.content)
    assert len(pages) > 1
    for number, text in enumerate(pages, start=1):
        # El pie con el QR y el CUFE va en todas las páginas (numeral 11.1.7)
        assert cufe in text.replace(" ", "")
        assert f"Página {number} de {len(pages)}" in text
    first, everything = pages[0], " ".join(pages)
    assert "FACTURA ELECTRÓNICA DE VENTA" in first and "SETP990000006" in first
    assert "NIT: 900123456-7" in first
    assert "Gran contribuyente" not in first and "Agente de retención IVA" in first
    assert "Crédito" in first and "Transferencia Débito Bancaria" in first and "Estándar" in first
    assert "Cédula de ciudadanía 123456789" in first
    assert "AMBIENTE DE PRUEBAS" in first
    assert "Autorización de numeración de facturación DIAN No. 18760000001" in first
    assert "Producto de prueba 60" in everything and "unidad" in everything
    assert "$ 119.000,00" in everything and "CIENTO DIECINUEVE MIL PESOS M/CTE" in everything
    assert "Gracias por su compra" in everything

    assert client.get("/ubl2.1/document/" + "f" * 96 + "/pdf", headers=h).status_code == 404


def test_attached_document_zip_includes_pdf(client, token):
    h = {"Authorization": f"Bearer {token}"}
    note = client.post("/ubl2.1/debit-note", headers=h,
                       json=_note_payload("debit", 2, discrepancy_response_code=1)).json()
    body = client.post(f"/ubl2.1/attached-document/{note['cufe']}", headers=h).json()
    assert body["pdf_file_name"] == "ND2.pdf"
    with zipfile.ZipFile(io.BytesIO(base64.b64decode(body["ZipBase64"]))) as zf:
        assert sorted(zf.namelist()) == sorted([body["file_name"], "ND2.pdf"])
        text = " ".join(_pdf_pages(zf.read("ND2.pdf")))
    assert "NOTA DÉBITO ELECTRÓNICA" in text and "Validado por la DIAN el 2026-11-14" in text
    assert "1 - Intereses" in text and "Factura referida: SETP990000001" in text

    without = client.post(f"/ubl2.1/attached-document/{note['cufe']}", headers=h, json={"include_pdf": False}).json()
    assert without["pdf_file_name"] is None
    with zipfile.ZipFile(io.BytesIO(base64.b64decode(without["ZipBase64"]))) as zf:
        assert zf.namelist() == [without["file_name"]]


def test_company_logo_in_pdf(client, token):
    from PIL import Image, ImageDraw
    from pypdf import PdfReader

    h = {"Authorization": f"Bearer {token}"}
    image = Image.new("RGBA", (600, 240), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle((0, 0, 599, 239), radius=40, fill=(31, 78, 121, 255))
    draw.ellipse((40, 40, 200, 200), fill=(242, 169, 0, 255))
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")

    r = client.put("/ubl2.1/config/logo", headers=h, json={"logo": base64.b64encode(buffer.getvalue()).decode()})
    assert r.status_code == 200, r.text
    assert r.json()["logo"] == {"width": 600, "height": 240, "format": "PNG"}

    cufe = client.post("/ubl2.1/invoice", headers=h, json=invoice_payload(990000007)).json()["cufe"]
    reader = PdfReader(io.BytesIO(client.get(f"/ubl2.1/document/{cufe}/pdf", headers=h).content))
    assert len(reader.pages[0].images) == 1
    assert "Empresa de Prueba SAS" in reader.pages[0].extract_text()

    # Errores de validación y registro sin el contenido del logo
    assert client.put("/ubl2.1/config/logo", headers=h, json={"logo": "%%%"}).status_code == 422
    bad = client.put("/ubl2.1/config/logo", headers=h, json={"logo": base64.b64encode(b"texto").decode()})
    assert bad.status_code == 422 and "no es una imagen" in bad.text
    with SessionLocal() as db:
        logs = [log for log in db.scalars(select(models.Log)) if log.payload["uri"] == "/ubl2.1/config/logo"]
    assert logs and all(log.payload["body"].get("logo") == "***" for log in logs)

    assert client.delete("/ubl2.1/config/logo", headers=h).json()["message"] == "Logo eliminado con éxito"
    reader = PdfReader(io.BytesIO(client.get(f"/ubl2.1/document/{cufe}/pdf", headers=h).content))
    assert len(reader.pages[0].images) == 0


# --------------------------------------------------------------------------- correo al adquiriente

import email  # noqa: E402
import email.policy  # noqa: E402
import socket  # noqa: E402

from app import mail as mail_module  # noqa: E402
from app.config import Settings  # noqa: E402


@pytest.fixture(scope="module")
def smtp_server():
    """Servidor SMTP real en 127.0.0.1 que guarda los mensajes recibidos."""
    from aiosmtpd.controller import Controller

    class Handler:
        def __init__(self):
            self.messages = []

        async def handle_DATA(self, server, session, envelope):
            self.messages.append(envelope)
            return "250 OK"

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    handler = Handler()
    controller = Controller(handler, hostname="127.0.0.1", port=port)
    controller.start()
    yield handler, port
    controller.stop()


def _received(envelope):
    return email.message_from_bytes(envelope.content, policy=email.policy.default)


def _zip_names(message) -> tuple[str, list[str]]:
    (attachment,) = list(message.iter_attachments())
    with zipfile.ZipFile(io.BytesIO(attachment.get_content())) as zf:
        return attachment.get_filename(), sorted(zf.namelist())


def test_email_to_customer_with_real_smtp(client, token, smtp_server):
    handler, port = smtp_server
    h = {"Authorization": f"Bearer {token}"}
    r = client.put("/ubl2.1/config/email", headers=h, json={
        "host": "127.0.0.1", "port": port, "security": "none", "username": None,
        "password": "no-se-devuelve", "from_address": "facturacion@empresa.example", "from_name": "Facturación"})
    assert r.status_code == 200, r.text
    assert "password" not in r.json()["email"]

    cufe = client.post("/ubl2.1/invoice", headers=h, json=invoice_payload(990000008)).json()["cufe"]
    before = len(handler.messages)
    r = client.post(f"/ubl2.1/attached-document/{cufe}/email", headers=h)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["to"] == ["cliente@example.com"]  # correo del adquiriente tomado del documento

    (envelope,) = handler.messages[before:]
    assert envelope.mail_from == "facturacion@empresa.example"
    assert envelope.rcpt_tos == ["cliente@example.com"]
    message = _received(envelope)
    # Numeral 9.1: asunto NIT;Nombre;Número;Tipo;Nombre comercial y un único ZIP adjunto
    assert message["Subject"] == "900123456;Empresa de Prueba SAS;SETP990000008;01;Empresa de Prueba SAS"
    assert message["From"] == "Facturación <facturacion@empresa.example>"
    zip_name, contents = _zip_names(message)
    assert zip_name == body["zip_file_name"]
    assert contents == sorted([body["file_name"], "SETP990000008.pdf"])
    text = message.get_body(preferencelist=("plain",)).get_content()
    assert cufe in text and "Señores Cliente de Prueba" in text and "representación gráfica en PDF" in text

    with SessionLocal() as db:
        log = db.scalars(select(models.EmailLog).order_by(models.EmailLog.id.desc())).first()
    assert (log.status, log.recipients, log.attachment_name) == ("sent", ["cliente@example.com"], zip_name)

    # Destinatarios indicados por el cliente del API y ZIP sin PDF
    before = len(handler.messages)
    r = client.post(f"/ubl2.1/attached-document/{cufe}/email", headers=h, json={
        "to": ["recepcion@cliente.example"], "cc": ["contabilidad@empresa.example"], "include_pdf": False})
    assert r.status_code == 200, r.text
    (envelope,) = handler.messages[before:]
    assert sorted(envelope.rcpt_tos) == ["contabilidad@empresa.example", "recepcion@cliente.example"]
    message = _received(envelope)
    assert message["Cc"] == "contabilidad@empresa.example"
    assert _zip_names(message)[1] == [r.json()["file_name"]]


def test_email_starttls_login_and_failure(client, token, monkeypatch):
    h = {"Authorization": f"Bearer {token}"}
    calls = []

    class FakeSMTP:
        fail = False

        def __init__(self, host, port, timeout):
            calls.append(("connect", host, port))

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def ehlo(self):
            calls.append(("ehlo",))

        def starttls(self, context):
            calls.append(("starttls", context.verify_mode.name))

        def login(self, user, password):
            calls.append(("login", user, password))
            if FakeSMTP.fail:
                raise mail_module.smtplib.SMTPAuthenticationError(535, b"Credenciales invalidas")

        def send_message(self, message):
            calls.append(("send", message["To"]))

    monkeypatch.setattr(mail_module.smtplib, "SMTP", FakeSMTP)
    assert client.put("/ubl2.1/config/email", headers=h, json={
        "host": "smtp.empresa.example", "port": 587, "security": "starttls", "username": "facturas",
        "password": "secreta", "from_address": "facturacion@empresa.example"}).status_code == 200
    cufe = client.post("/ubl2.1/invoice", headers=h, json=invoice_payload(990000009)).json()["cufe"]

    r = client.post(f"/ubl2.1/attached-document/{cufe}/email", headers=h)
    assert r.status_code == 200, r.text
    assert calls == [("connect", "smtp.empresa.example", 587), ("ehlo",), ("starttls", "CERT_REQUIRED"), ("ehlo",),
                     ("login", "facturas", "secreta"), ("send", "cliente@example.com")]

    FakeSMTP.fail = True
    r = client.post(f"/ubl2.1/attached-document/{cufe}/email", headers=h)
    assert r.status_code == 502 and "SMTPAuthenticationError" in r.json()["payload"]
    with SessionLocal() as db:
        log = db.scalars(select(models.EmailLog).order_by(models.EmailLog.id.desc())).first()
    assert log.status == "failed" and "SMTPAuthenticationError" in log.error
    # La contraseña del SMTP no queda en el log de peticiones.
    with SessionLocal() as db:
        logs = [x for x in db.scalars(select(models.Log)) if x.payload["uri"] == "/ubl2.1/config/email"]
    assert all(x.payload["body"].get("password") == "***" for x in logs)


def test_email_needs_configuration_and_falls_back_to_env(client, token, smtp_server, monkeypatch):
    handler, port = smtp_server
    h = {"Authorization": f"Bearer {token}"}
    assert client.delete("/ubl2.1/config/email", headers=h).status_code == 200
    cufe = client.post("/ubl2.1/invoice", headers=h, json=invoice_payload(990000010)).json()["cufe"]

    r = client.post(f"/ubl2.1/attached-document/{cufe}/email", headers=h)
    assert r.status_code == 422 and "No hay servidor de correo" in r.text

    monkeypatch.setattr(mail_module, "get_settings", lambda: Settings(
        smtp_host="127.0.0.1", smtp_port=port, smtp_security="none", smtp_from_address="api@proveedor.example"))
    before = len(handler.messages)
    r = client.post(f"/ubl2.1/attached-document/{cufe}/email", headers=h)
    assert r.status_code == 200, r.text
    (envelope,) = handler.messages[before:]
    assert envelope.mail_from == "api@proveedor.example"
    # Sin nombre configurado, el remitente se muestra con la razón social del emisor.
    assert _received(envelope)["From"] == "Empresa de Prueba SAS <api@proveedor.example>"

    monkeypatch.setattr(mail_module, "MAX_ATTACHMENT_BYTES", 100)
    r = client.post(f"/ubl2.1/attached-document/{cufe}/email", headers=h)
    assert r.status_code == 422 and "máximo 2 MB" in r.text


# --------------------------------------------------------------------------- sector salud (Res. 948 de 2026)

CUCON = "ab12" * 16  # 64 caracteres hexadecimales
EXT_NS = "urn:oasis:names:specification:ubl:schema:xsd:CommonExtensionComponents-2"


def _health(**extra):
    data = {"operation_type": "SS-CUFE", "provider_code": "7600100001", "payment_modality": "04",
            "coverage": "16", "contract_number": CUCON,
            "prepaid_payments": [{"concept": "01", "amount": "5000.00", "received_date": "2026-11-10"},
                                 {"concept": "02", "amount": "3000.00"}]}
    data.update(extra)
    return data


def _health_invoice(number, **health):
    payload = invoice_payload(number)
    payload["health"] = _health(**health)
    payload["invoice_period"] = {"start_date": "2026-11-01", "start_time": "08:00:00",
                                 "end_date": "2026-11-12", "end_time": "17:30:00"}
    payload["legal_monetary_totals"] = {**_totals(), "pre_paid_amount": "8000.00", "payable_amount": "111000.00"}
    payload["invoice_lines"][0]["notes"] = ["CUPS 890201 - Consulta de primera vez por medicina general"]
    return payload


def _health_extension(root):
    (ext,) = root.xpath("ext:UBLExtensions/ext:UBLExtension[2]/ext:ExtensionContent/*", namespaces={"ext": EXT_NS})
    return ext


def _health_values(ext) -> dict:
    values = {}
    for item in ext.xpath(".//*[local-name()='AdditionalInformation']"):
        name = item.xpath("*[local-name()='Name']/text()")[0]
        value = item.xpath("*[local-name()='Value']")[0]
        values[name] = (value.text, value.get("schemeID"), value.get("schemeName"))
    return values


def test_health_invoice(client, token, ubl_schema):
    h = {"Authorization": f"Bearer {token}"}
    r = client.post("/ubl2.1/invoice", headers=h, json=_health_invoice(990000020))
    assert r.status_code == 200, r.text
    _, xml = _zip_xml(r.json())
    assert_valid_xsd(ubl_schema, xml)
    root = verify_xades(xml)
    assert root.findtext("cbc:CustomizationID", namespaces=NS) == "SS-CUFE"
    assert root.findtext("cbc:UUID", namespaces=NS) == expected_unique_code(root, TECHNICAL_KEY, "LegalMonetaryTotal")

    # Extensiones: [1] DIAN, [2] sector salud, [3] firma (la última)
    extensions = root.findall(f"{{{EXT_NS}}}UBLExtensions/{{{EXT_NS}}}UBLExtension")
    assert len(extensions) == 3 and extensions[-1].find(".//ds:Signature", NS) is not None
    ext = _health_extension(root)
    assert etree.QName(ext).localname == "CustomTagGeneral"
    assert ext.xpath("*[local-name()='Name']/text()") == ["Responsable",
                                                         "Tipo, identificador:año del acto administrativo"]
    assert ext.xpath("*[local-name()='Value']/text()") == ["url www.minsalud.gov.co", "Resolución 948:2026"]
    assert ext.xpath("*[local-name()='Interoperabilidad']/*[local-name()='Group']/@schemeName") == ["Sector Salud"]
    assert ext.xpath(".//*[local-name()='Collection']/@schemeName") == ["Usuario"]
    assert _health_values(ext) == {
        "CODIGO_PRESTADOR": ("7600100001", None, None),
        "MODALIDAD_PAGO": ("Pago por evento", "04", "salud_modalidad_pago.gc"),
        "COBERTURA_PLAN_BENEFICIOS": ("Plan de beneficios en salud financiado con UPC Contributivo", "16",
                                      "salud_cobertura.gc"),
        "NUMERO_CONTRATO": (CUCON, None, None),
        "NUMERO_POLIZA": (None, None, None),
    }

    prepaid = root.findall("cac:PrepaidPayment", NS)
    assert [(p.find("cbc:ID", NS).get("schemeID"), p.findtext("cbc:ID", namespaces=NS),
             p.findtext("cbc:PaidAmount", namespaces=NS), p.findtext("cbc:ReceivedDate", namespaces=NS))
            for p in prepaid] == [("01", "1", "5000.00", "2026-11-10"), ("02", "2", "3000.00", "2026-11-13")]
    assert root.findtext("cac:LegalMonetaryTotal/cbc:PrepaidAmount", namespaces=NS) == "8000.00"
    assert root.findtext("cac:LegalMonetaryTotal/cbc:PayableAmount", namespaces=NS) == "111000.00"
    period = root.find("cac:InvoicePeriod", NS)
    assert [period.findtext(f"cbc:{t}", namespaces=NS) for t in ("StartDate", "StartTime", "EndDate", "EndTime")] == [
        "2026-11-01", "08:00:00-05:00", "2026-11-12", "17:30:00-05:00"]
    assert root.findtext("cac:InvoiceLine/cbc:Note", namespaces=NS).startswith("CUPS 890201")

    pdf = " ".join(_pdf_pages(client.get(f"/ubl2.1/document/{r.json()['cufe']}/pdf", headers=h).content))
    assert "SECTOR SALUD" in pdf and "16 - Plan de beneficios en salud financiado con UPC Contributivo" in pdf
    assert "Recaudos: Acreditados: Copago" in pdf and "CUPS 890201" in pdf and "Pagos moderadores y anticipos" in pdf and "Sector salud SS-CUFE" in pdf


def test_health_invoice_without_contract(client, token, ubl_schema):
    payload = _health_invoice(990000021, operation_type="SS-Reporte", coverage="04", payment_modality="01",
                              contract_number=None, policy_number="SOAT-998877", no_contract_reason="02",
                              prepaid_payments=[])
    payload["legal_monetary_totals"] = _totals()
    r = client.post("/ubl2.1/invoice", headers={"Authorization": f"Bearer {token}"}, json=payload)
    assert r.status_code == 200, r.text
    _, xml = _zip_xml(r.json())
    assert_valid_xsd(ubl_schema, xml)
    values = _health_values(_health_extension(etree.fromstring(xml)))
    assert values["NUMERO_CONTRATO"] == (None, None, None)
    assert values["NUMERO_POLIZA"] == ("SOAT-998877", None, None)
    assert values["FACTURA_SIN_CONTRATO"] == (
        "ATENCION A CARGO DE ADRES O DE ASEGURADORA SOAT, PLANES VOLUNTARIOS DE SALUD", "02",
        "salud_facturaSinContrato.gc")


def test_health_notes(client, token, ubl_schema):
    h = {"Authorization": f"Bearer {token}"}
    period = {"start_date": "2026-11-01", "end_date": "2026-11-12"}
    credit = _note_payload("credit", 4, health=_health(operation_type=None, prepaid_payments=[]),
                           invoice_period=period)
    r = client.post("/ubl2.1/credit-note", headers=h, json=credit)
    assert r.status_code == 200, r.text
    _, xml = _zip_xml(r.json())
    assert_valid_xsd(ubl_schema, xml)
    root = verify_xades(xml)
    assert root.findtext("cbc:CustomizationID", namespaces=NS) == "20"
    assert "COBERTURA_PLAN_BENEFICIOS" in _health_values(_health_extension(root))

    # Nota débito con recaudo y con descuento global: verifica el orden UBL (PrepaidPayment, AllowanceCharge,
    # PaymentMeans) que exige el XSD de DebitNote.
    debit = _note_payload("debit", 3, health=_health(operation_type=None, prepaid_payments=[
        {"concept": "01", "amount": "2000.00"}]), invoice_period=period,
        allowance_charges=[{"charge_indicator": False, "discount_id": 1, "allowance_charge_reason": "Descuento",
                            "amount": "1000.00", "base_amount": "100000.00"}])
    debit["requested_monetary_totals"] = {**_totals(), "pre_paid_amount": "2000.00"}
    r = client.post("/ubl2.1/debit-note", headers=h, json=debit)
    assert r.status_code == 200, r.text
    _, xml = _zip_xml(r.json())
    assert_valid_xsd(ubl_schema, xml)
    names = [etree.QName(e).localname for e in etree.fromstring(xml)]
    assert names.index("PrepaidPayment") < names.index("AllowanceCharge") < names.index("PaymentMeans")


@pytest.mark.parametrize(("change", "message"), [
    ({"coverage": "02", "payment_modality": "01"}, "solo admite las modalidades"),
    ({"policy_number": "P-1"}, "no ambos"),
    ({"contract_number": None}, "no_contract_reason es obligatorio"),
    ({"no_contract_reason": "01"}, "solo se informa cuando no hay"),
    ({"prepaid_payments": [{"concept": "03", "amount": "8000.00"}]}, "no admite los conceptos"),
    ({"prepaid_payments": [{"concept": "01", "amount": "4000.00"}, {"concept": "01", "amount": "4000.00"}]},
     "un prepaid_payment por concepto"),
    ({"prepaid_payments": [{"concept": "01", "amount": "100.00"}]}, "pre_paid_amount debe ser igual"),
    ({"operation_type": "SS-Recaudo"}, "SS-Recaudo"),
    ({"operation_type": None}, "operation_type es obligatorio"),
    ({"payment_modality": "05"}, "tabla modalidadPago"),
    ({"coverage": "99"}, "tabla coberturaPlan"),
])
def test_health_invoice_rules(client, token, change, message):
    r = client.post("/ubl2.1/invoice", headers={"Authorization": f"Bearer {token}"},
                    json=_health_invoice(990000030, **change))
    assert r.status_code == 422 and message in r.text, r.text


def test_health_period_and_note_rules(client, token):
    h = {"Authorization": f"Bearer {token}"}
    payload = _health_invoice(990000031)
    del payload["invoice_period"]
    r = client.post("/ubl2.1/invoice", headers=h, json=payload)
    assert r.status_code == 422 and "invoice_period es obligatorio" in r.text

    period = {"start_date": "2026-11-01", "end_date": "2026-11-12"}
    no_ref = _note_payload("credit", 5, customization_id=22, billing_reference=None, discrepancy_response_code=6,
                           invoice_period=period, health=_health(operation_type=None, prepaid_payments=[]))
    r = client.post("/ubl2.1/credit-note", headers=h, json=no_ref)
    assert r.status_code == 422 and "customization_id 20 o 30" in r.text

    with_prepaid = _note_payload("credit", 5, invoice_period=period, health=_health(operation_type=None))
    r = client.post("/ubl2.1/credit-note", headers=h, json=with_prepaid)
    assert r.status_code == 422 and "no admiten prepaid_payments" in r.text
