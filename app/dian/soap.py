"""Cliente SOAP 1.2 del web service DIAN con firma WS-Security (BinarySecurityToken X.509).

Port de Stenfrank\\UBL21dian\\BinarySecurityToken\\SOAP, Templates\\SOAP\\* y Client.
"""

import base64
import hashlib
from datetime import datetime, timedelta, timezone
from xml.sax.saxutils import escape

import httpx
from lxml import etree

from app.dian.certificate import CertificateBundle, certificate_base64
from app.dian.xades import _new_id

ADDRESSING = "http://www.w3.org/2005/08/addressing"
SOAP_ENVELOPE = "http://www.w3.org/2003/05/soap-envelope"
DIAN_COLOMBIA = "http://wcf.dian.colombia"
XMLDSIG = "http://www.w3.org/2000/09/xmldsig#"
WSSE = "http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-wssecurity-secext-1.0.xsd"
WSU = "http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-wssecurity-utility-1.0.xsd"
EXC_C14N = "http://www.w3.org/2001/10/xml-exc-c14n#"
RSA_SHA256 = "http://www.w3.org/2001/04/xmldsig-more#rsa-sha256"
SHA256 = "http://www.w3.org/2001/04/xmlenc#sha256"
X509V3 = "http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-x509-token-profile-1.0#X509v3"
BASE64BINARY = "http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-soap-message-security-1.0#Base64Binary"

ACTION_BASE = "http://wcf.dian.colombia/IWcfDianCustomerServices/"
TIME_TO_LIVE_SECONDS = 60000  # mismo valor por defecto del proyecto PHP


class DianClientError(Exception):
    pass


def _body(operation: str, **params: str) -> str:
    fields = "".join(f"<wcf:{name}>{escape(str(value))}</wcf:{name}>" for name, value in params.items())
    return (
        f'<soap:Envelope xmlns:soap="{SOAP_ENVELOPE}" xmlns:wcf="{DIAN_COLOMBIA}">'
        f"<soap:Body><wcf:{operation}>{fields}</wcf:{operation}></soap:Body>"
        f"</soap:Envelope>"
    )


def _exc_c14n(node, prefixes: list[str]) -> bytes:
    return etree.tostring(node, method="c14n", exclusive=True, inclusive_ns_prefixes=prefixes, with_comments=False)


def sign_envelope(envelope: str, action: str, to: str, cert: CertificateBundle, now: datetime | None = None) -> bytes:
    """Agrega el encabezado WS-Addressing + WS-Security firmado al sobre SOAP."""
    root = etree.fromstring(envelope.encode("utf-8"))
    for old in root.findall(f"{{{SOAP_ENVELOPE}}}Header"):
        root.remove(old)

    now = now or datetime.now(timezone.utc)
    ids = {
        "token": _new_id("X509"),
        "str": _new_id("STR"),
        "signature": _new_id("SIG"),
        "timestamp": _new_id("TS"),
        "key_info": _new_id("KI"),
        "to": _new_id("ID"),
    }

    header = etree.Element(f"{{{SOAP_ENVELOPE}}}Header", nsmap={"wsa": ADDRESSING})
    root.insert(0, header)

    security = etree.SubElement(header, f"{{{WSSE}}}Security", nsmap={"wsse": WSSE, "wsu": WSU})
    etree.SubElement(header, f"{{{ADDRESSING}}}Action").text = action
    to_el = etree.SubElement(header, f"{{{ADDRESSING}}}To", {f"{{{WSU}}}Id": ids["to"]}, nsmap={"wsu": WSU})
    to_el.text = to

    timestamp = etree.SubElement(security, f"{{{WSU}}}Timestamp", {f"{{{WSU}}}Id": ids["timestamp"]})
    etree.SubElement(timestamp, f"{{{WSU}}}Created").text = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    etree.SubElement(timestamp, f"{{{WSU}}}Expires").text = (now + timedelta(seconds=TIME_TO_LIVE_SECONDS)).strftime(
        "%Y-%m-%dT%H:%M:%SZ"
    )

    token = etree.SubElement(
        security,
        f"{{{WSSE}}}BinarySecurityToken",
        {"EncodingType": BASE64BINARY, "ValueType": X509V3, f"{{{WSU}}}Id": ids["token"]},
    )
    token.text = certificate_base64(cert.certificate)

    signature = etree.SubElement(security, f"{{{XMLDSIG}}}Signature", {"Id": ids["signature"]}, nsmap={"ds": XMLDSIG})
    signed_info = etree.SubElement(signature, f"{{{XMLDSIG}}}SignedInfo")

    c14n_method = etree.SubElement(signed_info, f"{{{XMLDSIG}}}CanonicalizationMethod", Algorithm=EXC_C14N)
    etree.SubElement(c14n_method, f"{{{EXC_C14N}}}InclusiveNamespaces", PrefixList="wsa soap wcf", nsmap={"ec": EXC_C14N})
    etree.SubElement(signed_info, f"{{{XMLDSIG}}}SignatureMethod", Algorithm=RSA_SHA256)

    reference = etree.SubElement(signed_info, f"{{{XMLDSIG}}}Reference", URI=f"#{ids['to']}")
    transforms = etree.SubElement(reference, f"{{{XMLDSIG}}}Transforms")
    transform = etree.SubElement(transforms, f"{{{XMLDSIG}}}Transform", Algorithm=EXC_C14N)
    etree.SubElement(transform, f"{{{EXC_C14N}}}InclusiveNamespaces", PrefixList="soap wcf", nsmap={"ec": EXC_C14N})
    etree.SubElement(reference, f"{{{XMLDSIG}}}DigestMethod", Algorithm=SHA256)
    etree.SubElement(reference, f"{{{XMLDSIG}}}DigestValue")
    etree.SubElement(signature, f"{{{XMLDSIG}}}SignatureValue")

    key_info = etree.SubElement(signature, f"{{{XMLDSIG}}}KeyInfo", Id=ids["key_info"])
    str_el = etree.SubElement(key_info, f"{{{WSSE}}}SecurityTokenReference", {f"{{{WSU}}}Id": ids["str"]})
    etree.SubElement(str_el, f"{{{WSSE}}}Reference", URI=f"#{ids['token']}", ValueType=X509V3)

    # Se serializa y se vuelve a leer antes de canonicalizar: la C14N de lxml sobre nodos movidos
    # con insert() puede omitir declaraciones de namespace que sí aparecen en el XML final.
    root = etree.fromstring(etree.tostring(root, encoding="UTF-8"))
    ds_ns = {"ds": XMLDSIG, "wsa": ADDRESSING, "soap": SOAP_ENVELOPE}
    to_el = root.find("soap:Header/wsa:To", ds_ns)
    signature = root.find(f".//ds:Signature[@Id='{ids['signature']}']", ds_ns)
    signed_info = signature.find("ds:SignedInfo", ds_ns)

    digest = base64.b64encode(hashlib.sha256(_exc_c14n(to_el, ["soap", "wcf"])).digest()).decode("ascii")
    signed_info.find("ds:Reference/ds:DigestValue", ds_ns).text = digest

    raw_signature = cert.sign_sha256(_exc_c14n(signed_info, ["wsa", "soap", "wcf"]))
    signature.find("ds:SignatureValue", ds_ns).text = base64.b64encode(raw_signature).decode("ascii")

    return etree.tostring(root, xml_declaration=True, encoding="UTF-8")


def xml_to_object(node) -> dict | str:
    """Convierte la respuesta XML en dict con la misma forma que Client::xmlToObject del PHP."""
    if isinstance(node, etree._ElementTree):
        root = node.getroot()
        return {etree.QName(root).localname: xml_to_object(root)}

    data: dict = {}
    if node.attrib:
        data["_attributes"] = {etree.QName(k).localname: v for k, v in node.attrib.items()}

    children = [c for c in node if isinstance(c.tag, str)]
    if not children:
        if node.text is not None and node.text != "":
            if not data:
                return node.text
            data["_value"] = node.text
        return data

    groups: set[str] = set()  # nombres repetidos que ya se convirtieron en lista
    for child in children:
        name = etree.QName(child).localname
        value = xml_to_object(child)
        if name not in data:
            data[name] = value
        elif name in groups:
            data[name].append(value)
        else:
            data[name] = [data[name], value]
            groups.add(name)
    return data


class DianClient:
    """Firma y envía las operaciones del web service WcfDianCustomerServices."""

    def __init__(self, cert: CertificateBundle, url: str, timeout: float = 180, verify: bool = True):
        self.cert = cert
        self.url = url
        self.timeout = timeout
        self.verify = verify

    def _call(self, operation: str, **params: str) -> dict:
        envelope = _body(operation, **params)
        signed = sign_envelope(envelope, ACTION_BASE + operation, self.url, self.cert)
        try:
            response = httpx.post(
                self.url,
                content=signed,
                headers={"Accept": "application/xml", "Content-type": "application/soap+xml"},
                timeout=self.timeout,
                verify=self.verify,
            )
        except httpx.HTTPError as exc:
            raise DianClientError(f"Error de comunicación con la DIAN ({self.url}): {exc}") from exc
        try:
            parsed = etree.fromstring(response.content, etree.XMLParser(resolve_entities=False, no_network=True))
        except etree.XMLSyntaxError as exc:
            raise DianClientError(f"{self.url} {response.text}") from exc
        return xml_to_object(parsed.getroottree())

    def send_bill_async(self, file_name: str, content_file: str) -> dict:
        return self._call("SendBillAsync", fileName=file_name, contentFile=content_file)

    def send_test_set_async(self, file_name: str, content_file: str, test_set_id: str) -> dict:
        return self._call("SendTestSetAsync", fileName=file_name, contentFile=content_file, testSetId=test_set_id)

    def send_nomina_sync(self, content_file: str) -> dict:
        """Nómina electrónica: la respuesta trae de una vez el resultado de la validación."""
        return self._call("SendNominaSync", contentFile=content_file)

    def get_status(self, track_id: str) -> dict:
        return self._call("GetStatus", trackId=track_id)

    def get_status_zip(self, track_id: str) -> dict:
        return self._call("GetStatusZip", trackId=track_id)
