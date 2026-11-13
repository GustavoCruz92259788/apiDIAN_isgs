"""Firma XAdES-EPES de documentos UBL 2.1 DIAN y cálculo de CUFE / CUDE.

Port de Stenfrank\\UBL21dian\\XAdES\\SignInvoice (y sus variantes nota crédito / nota débito).
Los digest de KeyInfo, SignedProperties y SignedInfo se calculan con C14N inclusiva sobre el
nodo dentro del documento, que es lo mismo que hacía el PHP al inyectar los namespaces del
elemento raíz antes de canonicalizar.
"""

import base64
import hashlib
import uuid
from dataclasses import dataclass
from datetime import datetime

from cryptography.hazmat.primitives import hashes
from lxml import etree

from app.dian import COLOMBIA_TZ
from app.dian.codes import STS_NAMESPACE
from app.dian.certificate import (
    CertificateBundle,
    certificate_base64,
    certificate_digest,
    issuer_name,
    serial_number,
)

DS = "http://www.w3.org/2000/09/xmldsig#"
XADES = "http://uri.etsi.org/01903/v1.3.2#"
CAC = "urn:oasis:names:specification:ubl:schema:xsd:CommonAggregateComponents-2"
CBC = "urn:oasis:names:specification:ubl:schema:xsd:CommonBasicComponents-2"
EXT = "urn:oasis:names:specification:ubl:schema:xsd:CommonExtensionComponents-2"
STS = STS_NAMESPACE

POLITICA_FIRMA_V2 = "https://facturaelectronica.dian.gov.co/politicadefirma/v2/politicadefirmav2.pdf"
POLITICA_FIRMA_V2_VALUE = "dMoMvtcG5aIzgYo0tIsSQeVJBDnUnfSOfBpxXrmor0Y="
C14N = "http://www.w3.org/TR/2001/REC-xml-c14n-20010315"
ENVELOPED_SIGNATURE = "http://www.w3.org/2000/09/xmldsig#enveloped-signature"
SIGNED_PROPERTIES = "http://uri.etsi.org/01903#SignedProperties"

XPATH_NS = {"cac": CAC, "cbc": CBC, "ext": EXT, "sts": STS, "ds": DS, "xades": XADES}


@dataclass(frozen=True)
class Algorithm:
    rsa: str
    digest: str
    hash_name: str
    crypto_hash: type[hashes.HashAlgorithm]


ALGO_SHA1 = Algorithm(
    "http://www.w3.org/2001/04/xmldsig-more#rsa-sha1", "http://www.w3.org/2001/04/xmlenc#sha1", "sha1", hashes.SHA1
)
ALGO_SHA256 = Algorithm(
    "http://www.w3.org/2001/04/xmldsig-more#rsa-sha256", "http://www.w3.org/2001/04/xmlenc#sha256", "sha256", hashes.SHA256
)
ALGO_SHA512 = Algorithm(
    "http://www.w3.org/2001/04/xmldsig-more#rsa-sha512", "http://www.w3.org/2001/04/xmlenc#sha512", "sha512", hashes.SHA512
)


class SignError(Exception):
    pass


@dataclass
class SignedDocument:
    xml: bytes
    uuid: str | None  # CUFE o CUDE calculado
    software_security_code: str | None


def _c14n(node) -> bytes:
    return etree.tostring(node, method="c14n", exclusive=False, with_comments=False)


def _new_id(prefix: str) -> str:
    return f"{prefix}-{hashlib.sha1(uuid.uuid4().bytes).hexdigest()}".upper()


def _local(el) -> str:
    return etree.QName(el).localname


class XadesSigner:
    """Firma documentos UBL 2.1. ``group_of_totals`` es RequestedMonetaryTotal para notas débito."""

    def __init__(
        self,
        certificate: CertificateBundle,
        software_id: str | None = None,
        pin: str | None = None,
        technical_key: str | None = None,
        group_of_totals: str = "LegalMonetaryTotal",
        algorithm: Algorithm = ALGO_SHA256,
        qr_base_url: str | None = None,
    ):
        self.cert = certificate
        self.software_id = software_id
        self.pin = pin
        self.technical_key = technical_key
        self.group_of_totals = group_of_totals
        self.algorithm = algorithm
        # URL de consulta DIAN (numeral 11.1.7.1); sts:QRCode = qr_base_url + CUFE/CUDE (regla FAB36)
        self.qr_base_url = qr_base_url

    # ------------------------------------------------------------------ helpers DOM

    def _tag(self, root, local_name: str, index: int = 0):
        """getElementsByTagName: descendientes del raíz cuyo nombre local coincide, en orden."""
        matches = [el for el in root.iterdescendants() if isinstance(el.tag, str) and _local(el) == local_name]
        if not matches:
            raise SignError(f"The tag name {local_name} does not exist.")
        return matches[index]

    def _query(self, root, query: str, required: bool = True) -> str | None:
        result = root.xpath(query, namespaces=XPATH_NS)
        if not result:
            if required:
                raise SignError(f"The query {query} does not exist.")
            return None
        return result[0].text

    def _digest(self, data: bytes) -> str:
        return base64.b64encode(hashlib.new(self.algorithm.hash_name, data).digest()).decode("ascii")

    # ------------------------------------------------------------------ CUFE / CUDE

    def _security_code(self, root) -> str | None:
        if self.software_id is None or self.pin is None:
            return None
        document_id = self._tag(root, "ID").text or ""
        code = hashlib.sha384(f"{self.software_id}{self.pin}{document_id}".encode()).hexdigest()
        self._tag(root, "SoftwareSecurityCode").text = code
        return code

    def _unique_code(self, root) -> str | None:
        if self.technical_key is not None:
            key = self.technical_key  # CUFE
        elif self.pin is not None:
            key = self.pin  # CUDE
        else:
            return None

        def tax(code: str) -> str:
            value = self._query(
                root,
                f"cac:TaxTotal[cac:TaxSubtotal/cac:TaxCategory/cac:TaxScheme/cbc:ID={code}]/cbc:TaxAmount",
                required=False,
            )
            return value if value is not None else "0.00"

        totals = self.group_of_totals
        source = (
            f"{self._tag(root, 'ID').text}"
            f"{self._tag(root, 'IssueDate').text}"
            f"{self._tag(root, 'IssueTime').text}"
            f"{self._query(root, f'cac:{totals}/cbc:LineExtensionAmount')}"
            f"01{tax('01')}04{tax('04')}03{tax('03')}"
            f"{self._query(root, f'cac:{totals}/cbc:PayableAmount')}"
            f"{self._query(root, 'cac:AccountingSupplierParty/cac:Party/cac:PartyTaxScheme/cbc:CompanyID')}"
            f"{self._query(root, 'cac:AccountingCustomerParty/cac:Party/cac:PartyTaxScheme/cbc:CompanyID')}"
            f"{key}"
            f"{self._tag(root, 'ProfileExecutionID').text}"
        )
        value = hashlib.sha384(source.encode("utf-8")).hexdigest()
        self._tag(root, "UUID").text = value
        return value

    # ------------------------------------------------------------------ firma

    def sign(self, xml: bytes | str) -> SignedDocument:
        if isinstance(xml, str):
            xml = xml.encode("utf-8")
        # strip_cdata=False conserva los CDATA del AttachedDocument (la C14N los trata como texto igual);
        # huge_tree permite contenedores con documentos grandes embebidos.
        parser = etree.XMLParser(remove_blank_text=False, resolve_entities=False, no_network=True,
                                 strip_cdata=False, huge_tree=True)
        root = etree.fromstring(xml, parser)
        tree = root.getroottree()

        security_code = self._security_code(root)
        unique_code = self._unique_code(root)
        if self.qr_base_url and unique_code:
            qr = [el for el in root.iterdescendants() if isinstance(el.tag, str) and _local(el) == "QRCode"]
            if qr:
                qr[0].text = f"{self.qr_base_url}{unique_code}"

        # Digest del documento antes de insertar la firma (transformación enveloped).
        document_digest = self._digest(_c14n(tree))

        contents = [el for el in root.iterdescendants() if isinstance(el.tag, str) and _local(el) == "ExtensionContent"]
        # La firma va en el último ext:ExtensionContent (el segundo en factura/notas, el único en AttachedDocument).
        if not contents or len(contents[-1]):
            raise SignError("El documento debe terminar con un ext:ExtensionContent vacío para la firma.")
        extension_content = contents[-1]

        ids = {
            "signed_properties": _new_id("xmldsig-signedprops"),
            "signature_value": _new_id("xmldsig-sigvalue"),
            "signature": _new_id("xmldsig"),
            "key_info": _new_id("xmldsig-keyinfo"),
            "reference": _new_id("xmldsig-ref"),
        }
        algo = self.algorithm

        def ds(parent, name, text=None, **attrs):
            el = etree.SubElement(parent, f"{{{DS}}}{name}", attrs)
            if text is not None:
                el.text = text
            return el

        def xades(parent, name, text=None, **attrs):
            el = etree.SubElement(parent, f"{{{XADES}}}{name}", attrs)
            if text is not None:
                el.text = text
            return el

        signature = ds(extension_content, "Signature", Id=ids["signature"])
        signed_info = ds(signature, "SignedInfo")
        ds(signature, "SignatureValue", "", Id=ids["signature_value"])

        key_info = ds(signature, "KeyInfo", Id=ids["key_info"])
        x509_data = ds(key_info, "X509Data")
        ds(x509_data, "X509Certificate", certificate_base64(self.cert.certificate))

        obj = ds(signature, "Object")
        qualifying = xades(obj, "QualifyingProperties", Target=f"#{ids['signature']}")
        signed_properties = xades(qualifying, "SignedProperties", Id=ids["signed_properties"])
        ssp = xades(signed_properties, "SignedSignatureProperties")
        xades(ssp, "SigningTime", datetime.now(COLOMBIA_TZ).isoformat(timespec="milliseconds"))

        signing_certificate = xades(ssp, "SigningCertificate")
        for cert in [self.cert.certificate, *self.cert.extra_certificates]:
            cert_el = xades(signing_certificate, "Cert")
            cert_digest = xades(cert_el, "CertDigest")
            ds(cert_digest, "DigestMethod", Algorithm=algo.digest)
            ds(cert_digest, "DigestValue", certificate_digest(cert, algo.hash_name))
            issuer_serial = xades(cert_el, "IssuerSerial")
            ds(issuer_serial, "X509IssuerName", issuer_name(cert))
            ds(issuer_serial, "X509SerialNumber", serial_number(cert))

        policy_identifier = xades(ssp, "SignaturePolicyIdentifier")
        policy_id = xades(policy_identifier, "SignaturePolicyId")
        sig_policy_id = xades(policy_id, "SigPolicyId")
        xades(sig_policy_id, "Identifier", POLITICA_FIRMA_V2)
        sig_policy_hash = xades(policy_id, "SigPolicyHash")
        ds(sig_policy_hash, "DigestMethod", Algorithm=algo.digest)
        ds(sig_policy_hash, "DigestValue", POLITICA_FIRMA_V2_VALUE)

        signer_role = xades(ssp, "SignerRole")
        claimed_roles = xades(signer_role, "ClaimedRoles")
        xades(claimed_roles, "ClaimedRole", "supplier")

        # SignedInfo
        ds(signed_info, "CanonicalizationMethod", Algorithm=C14N)
        ds(signed_info, "SignatureMethod", Algorithm=algo.rsa)

        ref_doc = ds(signed_info, "Reference", Id=ids["reference"], URI="")
        transforms = ds(ref_doc, "Transforms")
        ds(transforms, "Transform", Algorithm=ENVELOPED_SIGNATURE)
        ds(ref_doc, "DigestMethod", Algorithm=algo.digest)
        ds(ref_doc, "DigestValue", document_digest)

        ref_key_info = ds(signed_info, "Reference", URI=f"#{ids['key_info']}")
        ds(ref_key_info, "DigestMethod", Algorithm=algo.digest)
        ds(ref_key_info, "DigestValue", "")

        ref_props = ds(signed_info, "Reference", Type=SIGNED_PROPERTIES, URI=f"#{ids['signed_properties']}")
        ds(ref_props, "DigestMethod", Algorithm=algo.digest)
        ds(ref_props, "DigestValue", "")

        # Serializar y volver a leer: los digest se calculan sobre exactamente el mismo árbol que se
        # entrega (después de esto solo se modifican nodos de texto).
        # En UTF-8: serializado en ASCII, libxml2 escribe "&#243;" literal dentro de los CDATA y altera el texto.
        root = etree.fromstring(etree.tostring(tree, encoding="UTF-8"), parser)
        tree = root.getroottree()

        def by_id(value):
            (node,) = root.xpath("//*[@Id=$v]", v=value)
            return node

        signature = by_id(ids["signature"])
        signed_info = signature.find(f"{{{DS}}}SignedInfo")
        references = signed_info.findall(f"{{{DS}}}Reference")
        references[1].find(f"{{{DS}}}DigestValue").text = self._digest(_c14n(by_id(ids["key_info"])))
        references[2].find(f"{{{DS}}}DigestValue").text = self._digest(_c14n(by_id(ids["signed_properties"])))

        raw_signature = self.cert.sign(_c14n(signed_info), algo.crypto_hash())
        by_id(ids["signature_value"]).text = base64.b64encode(raw_signature).decode("ascii")

        output = etree.tostring(tree, xml_declaration=True, encoding="UTF-8", standalone=False)
        return SignedDocument(xml=output, uuid=unique_code, software_security_code=security_code)
