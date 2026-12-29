import base64
import copy
import hashlib
import io
import json
import re
import zipfile
from datetime import date
from decimal import Decimal
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from lxml import etree
from sqlalchemy import select

from app import models
from app.database import SessionLocal
from app.dian import soap
from app.main import app
from app.payroll import codes
from app.payroll.builder import accrued_sum, deductions_sum
from app.payroll.schemas import Accrued, Deductions
from tests.conftest import P12_PASSWORD
from tests.test_flow import NS, XSD_DIR, _zip_xml, verify_ws_security, verify_xades

EXAMPLES = Path(__file__).parent.parent / "ejemplos" / "nomina"
SOFTWARE_ID, PIN, NIT = "a1b2c3d4-0000-4000-8000-000000000001", "54321", "901234567"
CUNE_96 = "ab" * 48
VALID = {"value": True}


def _response(operation: str) -> bytes:
    if operation == "SendTestSetAsync":
        result = "<b:ZipKey>nomina-zip-key</b:ZipKey>"
    else:
        result = (f"<b:IsValid>{'true' if VALID['value'] else 'false'}</b:IsValid>"
                  f"<b:StatusCode>{'00' if VALID['value'] else '99'}</b:StatusCode>")
    return (f'<s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope"><s:Body><{operation}Response '
            f'xmlns="http://wcf.dian.colombia"><{operation}Result xmlns:b="urn:b">{result}</{operation}Result>'
            f"</{operation}Response></s:Body></s:Envelope>").encode()


@pytest.fixture(scope="module")
def sent():
    calls = []

    def fake_post(url, content, headers, timeout, verify):
        operation = re.search(rb"<wcf:(\w+)>", content).group(1).decode()
        calls.append({"url": url, "content": content, "operation": operation})
        return httpx.Response(200, content=_response(operation))

    original = soap.httpx.post
    soap.httpx.post = fake_post
    yield calls
    soap.httpx.post = original


@pytest.fixture(scope="module")
def client(sent):
    with TestClient(app) as c:
        yield c


@pytest.fixture(scope="module")
def headers(client, p12_bytes):
    r = client.post(f"/ubl2.1/config/{NIT}/1", json={
        "type_document_identification_id": 6, "type_organization_id": 1, "type_liability_ids": [5],
        "business_name": "Clínica & Compañía de Prueba SAS", "municipality_id": 1006,
        "merchant_registration": "0", "address": "Av. 1 # 2-3", "phone": "3001234567", "email": "nomina@example.com"})
    assert r.status_code == 200, r.text
    h = {"Authorization": f"Bearer {r.json()['token']}"}
    r = client.post("/ubl2.1/payroll", headers=h, json=payload("nomina"))
    assert r.status_code == 422 and "payroll_software" in r.json()["errors"]
    r = client.put("/ubl2.1/config/payroll-software", headers=h, json={"id": SOFTWARE_ID, "pin": PIN})
    assert r.status_code == 200 and "vpfe-hab" in r.json()["payroll_software"]["url"]
    r = client.put("/ubl2.1/config/certificate", headers=h, json={
        "certificate": base64.b64encode(p12_bytes).decode(), "password": P12_PASSWORD})
    assert r.status_code == 200, r.text
    return h


@pytest.fixture(scope="module")
def schemas():
    return {root: etree.XMLSchema(etree.parse(str(XSD_DIR / "maindoc" / f"{root}ElectronicaXSDV1.0.6.xsd")))
            for root in ("NominaIndividual", "NominaIndividualDeAjuste")}


def payload(name: str, **changes) -> dict:
    data = json.loads((EXAMPLES / f"{name}.json").read_text(encoding="utf-8"))
    data.update(changes)
    return data


def full_payload(**changes) -> dict:
    """Todos los conceptos que admite el anexo."""
    hours = {"start_time": "2026-11-10T17:00:00", "end_time": "2026-11-10T18:00:00", "quantity": 1, "payment": 1000}
    days = {"start_date": "2026-11-01", "end_date": "2026-11-02", "quantity": 2}
    accrued = {
        "worked_days": 30, "salary": 1000, "transportation_allowance": 1000, "salary_viatics": 1000,
        "non_salary_viatics": 1000, **{f"{k}s": [hours, {"quantity": "1.5", "payment": 1000}] for k in codes.OVERTIME_PERCENTAGES},
        "common_vacation": [{**days, "payment": 1000}], "paid_vacation": [{"quantity": 2, "payment": 1000}],
        "service_bonus": [{"quantity": 180, "payment": 1000, "paymentNS": 1000}],
        "severance": [{"payment": 1000, "percentage": 12, "interest_payment": 1000}],
        "work_disabilities": [{**days, "type": 1, "payment": 1000}], "maternity_leave": [{**days, "payment": 1000}],
        "paid_leave": [{**days, "payment": 1000}], "non_paid_leave": [days],
        "bonuses": [{"salary_bonus": 1000, "non_salary_bonus": 1000}],
        "aid": [{"salary_assistance": 1000, "non_salary_assistance": 1000}], "legal_strike": [days],
        "other_concepts": [{"description_concept": "Otro <concepto>", "salary_concept": 1000, "non_salary_concept": 1000}],
        "compensations": [{"ordinary_compensation": 1000, "extraordinary_compensation": 1000}],
        "epctv_bonuses": [{"paymentS": 1000, "paymentNS": 1000, "salary_food_payment": 1000, "non_salary_food_payment": 1000}],
        "commissions": [{"commission": 1000}, {"commission": 1000}], "third_party_payments": [{"third_party_payment": 1000}],
        "advances": [{"advance": 1000}], "endowment": 1000, "sustenance_support": 1000, "telecommuting": 1000,
        "withdrawal_bonus": 1000, "compensation": 1000, "refund": 1000, "accrued_total": 0}
    deductions = {
        "eps_percentage": 4, "eps_deduction": 100, "pension_percentage": 4, "pension_deduction": 100,
        "fondosp_percentage": 1, "fondosp_deduction_SP": 100, "fondosp_sub_percentage": 1, "fondosp_deduction_sub": 100,
        "labor_union": [{"percentage": 1, "deduction": 100}], "sanctions": [{"public_sanction": 100, "private_sanction": 100}],
        "orders": [{"description": "Libranza", "deduction": 100}], "third_party_payments": [{"third_party_payment": 100}],
        "advances": [{"advance": 100}], "other_deductions": [{"other_deduction": 100}],
        **{k: 100 for k in ("voluntary_pension", "withholding_at_source", "afc", "cooperative", "tax_liens",
                            "supplementary_plan", "education", "refund", "debt")}, "deductions_total": 0}
    accrued["accrued_total"] = str(accrued_total(accrued))
    deductions["deductions_total"] = str(sum_amounts(deductions, 100))
    return payload("nomina", accrued=accrued, deductions=deductions, rounding="0.50", **changes)


def sum_amounts(value, amount) -> int:
    """Suma independiente de la del código: cada valor pagado de la muestra vale exactamente `amount`."""
    if isinstance(value, dict):
        return sum(sum_amounts(v, amount) for v in value.values())
    if isinstance(value, list):
        return sum(sum_amounts(v, amount) for v in value)
    return amount if value == amount else 0


def accrued_total(accrued) -> int:
    return sum_amounts(accrued, 1000)


def post(client, headers, path, data) -> tuple[dict, bytes, etree._Element]:
    r = client.post(f"/ubl2.1/{path}", headers=headers, json=data)
    assert r.status_code == 200, r.text
    name, xml = _zip_xml(r.json())
    assert name == r.json()["xml_file_name"]
    return r.json(), xml, etree.fromstring(xml)


def assert_schema(schemas, root):
    schema = schemas[etree.QName(root).localname]
    schema.validate(root)
    assert [e.message for e in schema.error_log] == []


def recompute_cune(body, xml_type) -> str:
    """CUNE recalculado desde el XML, sin usar el código de la aplicación."""
    def attr(node, name):
        return body.find("{*}" + node).get(name)

    worker = body.find("{*}Trabajador")
    totals = [body.findtext("{*}" + t) or "0.00" for t in ("DevengadosTotal", "DeduccionesTotal", "ComprobanteTotal")]
    source = "".join([attr("NumeroSecuenciaXML", "Numero"), attr("InformacionGeneral", "FechaGen"),
                      attr("InformacionGeneral", "HoraGen"), *totals, attr("Empleador", "NIT"),
                      worker.get("NumeroDocumento") if worker is not None else "0", xml_type, PIN,
                      attr("InformacionGeneral", "Ambiente")])
    return hashlib.sha384(source.encode()).hexdigest()


# --------------------------------------------------------------------------- cálculos del anexo


def test_cune_matches_independent_implementation():
    """Datos del ejemplo del numeral 8.1.1.3, con la hora tal como la imprime el anexo en la composición (1053:10).

    El CUNE impreso en el anexo (16560dc8...) no corresponde a su propia cadena de ejemplo. El valor esperado es el de
    las pruebas de facho (github.com/bit4bit/facho, tests/test_nomina.py), que parte de los mismos datos.
    """
    assert codes.cune("N00001", "2020-01-16", "1053:10-05:00", "3500000.00", "1000000.00", "2500000.00", "700085371",
                      "800199436", "102", "693", "1") == (
        "b8f9b6c24de07ffd92ea5467433a3b69357cfaffa7c19722db94b2e0eca41d057085a54f484b5da15ff585e773b0b0ab")


@pytest.mark.parametrize("start,end,days", [
    ("2026-11-01", "2026-11-30", 30), ("2026-02-01", "2026-02-28", 30), ("2026-01-01", "2026-01-31", 30),
    ("2025-01-01", "2025-12-31", 360), ("2026-11-15", "2026-11-15", 1), ("2026-11-16", "2026-11-30", 15),
    ("2021-01-01", "2026-04-18", 5 * 360 + 3 * 30 + 18),  # ejemplo del anexo: 5 años + 3 meses + 18 días
    ("2026-11-30", "2026-11-30", 1), ("2026-01-31", "2026-01-31", 1), ("2026-02-28", "2026-02-28", 3),  # fin de febrero: el mes se completa a 30
])
def test_worked_time(start, end, days):
    assert codes.worked_time(date.fromisoformat(start), date.fromisoformat(end)) == days


def test_sums_include_every_concept():
    data = full_payload()
    assert accrued_sum(Accrued(**data["accrued"])) == Decimal(data["accrued"]["accrued_total"])
    assert deductions_sum(Deductions(**data["deductions"])) == Decimal(data["deductions"]["deductions_total"])


# --------------------------------------------------------------------------- documentos


def test_payroll_full_flow(client, headers, sent, schemas):
    body, xml, root = post(client, headers, "payroll", payload("nomina", date="2026-11-30", time="10:20:30"))
    assert body["message"] == "Nómina individual #NE1 generada con éxito" and body["is_valid"] is True
    assert re.fullmatch(rf"nie0{NIT}\d\d00000001\.xml", body["xml_file_name"])
    assert re.fullmatch(rf"z0{NIT}\d\d[0-9A-F]{{8}}\.zip", body["zip_file_name"])

    assert_schema(schemas, root)
    verify_xades(xml)
    info = root.find("{*}InformacionGeneral")
    assert info.get("CUNE") == body["cune"] == recompute_cune(root, "102")
    assert info.get("Version") == "V1.0: Documento Soporte de Pago de Nómina Electrónica"
    assert (info.get("Ambiente"), info.get("HoraGen"), info.get("PeriodoNomina")) == ("2", "10:20:30-05:00", "5")
    assert root.findtext("{*}CodigoQR") == (
        "https://catalogo-vpfe-hab.dian.gov.co/document/searchqr?documentkey=" + body["cune"])
    assert root.find("{*}ProveedorXML").get("SoftwareSC") == hashlib.sha384(f"{SOFTWARE_ID}{PIN}NE1".encode()).hexdigest()
    assert root.find("{*}Periodo").get("TiempoLaborado") == str(2 * 360 + 10 * 30)
    assert root.find("{*}Empleador").get("RazonSocial") == "Clínica & Compañía de Prueba SAS"
    assert root.find("{*}Novedad") is None
    assert root.findtext("{*}ComprobanteTotal") == "2281000.00"

    assert sent[-1]["operation"] == "SendNominaSync" and "vpfe-hab" in sent[-1]["url"]
    envelope = verify_ws_security(sent[-1]["content"])
    content = envelope.findtext("soap:Body/wcf:SendNominaSync/wcf:contentFile", namespaces=NS)
    with zipfile.ZipFile(io.BytesIO(base64.b64decode(content))) as zf:
        assert zf.read(body["xml_file_name"]) == xml


def test_payroll_with_every_concept(client, headers, schemas):
    data = full_payload(consecutive=2, novelty={"novelty": True, "uuidnov": CUNE_96})
    data["period"]["retirement_date"] = "2026-11-20"
    body, xml, root = post(client, headers, "payroll", data)
    assert_schema(schemas, root)
    verify_xades(xml)
    assert body["cune"] == recompute_cune(root, "102")
    assert root.find("{*}Novedad").text == "true"
    for name, percent in codes.OVERTIME_PERCENTAGES.items():  # sin percentage se usa el de la tabla 5.5.5
        assert [n.get("Porcentaje") for n in root.iter(f"{{*}}{name}")] == [f"{percent:.2f}"] * 2
    assert root.find(".//{*}OtroConcepto").get("DescripcionConcepto") == "Otro <concepto>"
    assert root.findtext("{*}Redondeo") == "0.50"

    pdf = client.get(f"/ubl2.1/document/{body['cune']}/pdf", headers=headers)
    assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF")


def test_custom_overtime_percentage(client, headers):
    data = payload("nomina", consecutive=3)
    data["accrued"]["HRDDFs"] = [{"quantity": 1, "percentage": 90, "payment": 0}]
    _, _, root = post(client, headers, "payroll", data)
    assert root.find(".//{*}HRDDF").get("Porcentaje") == "90.00"


def test_adjustment_replace(client, headers, schemas):
    data = payload("nota-ajuste-reemplazar")
    data["predecessor"]["predecessor_cune"] = CUNE_96
    body, xml, root = post(client, headers, "payroll-adjust-note", data)
    assert body["xml_file_name"].startswith(f"niae0{NIT}")
    assert_schema(schemas, root)
    verify_xades(xml)
    assert root.findtext("{*}TipoNota") == "1"
    replaced = root.find("{*}Reemplazar")
    assert body["cune"] == recompute_cune(replaced, "103")
    assert dict(replaced.find("{*}ReemplazandoPredecesor").attrib) == {
        "NumeroPred": "NE1", "CUNEPred": CUNE_96, "FechaGenPred": "2026-11-30"}
    assert client.get(f"/ubl2.1/document/{body['cune']}/pdf", headers=headers).status_code == 200


def test_adjustment_delete(client, headers, schemas):
    body, xml, root = post(client, headers, "payroll-adjust-note", payload("nota-ajuste-eliminar"))
    assert_schema(schemas, root)
    verify_xades(xml)
    deleted = root.find("{*}Eliminar")
    assert root.findtext("{*}TipoNota") == "2" and deleted.find("{*}Trabajador") is None
    assert body["cune"] == recompute_cune(deleted, "103")
    assert client.get(f"/ubl2.1/document/{body['cune']}/pdf", headers=headers).status_code == 200


def test_set_and_status_use_payroll_environment(client, headers, sent):
    body, _, _ = post(client, headers, "payroll/test-set-1", payload("nomina", consecutive=4))
    assert sent[-1]["operation"] == "SendTestSetAsync" and body["is_valid"] is None

    r = client.put("/ubl2.1/config/payroll-software", headers=headers,
                   json={"id": SOFTWARE_ID, "pin": PIN, "type_environment_id": 1})
    assert r.json()["payroll_software"]["url"] == codes.DIAN_URLS["1"]
    try:
        for path in ("zip/nomina-zip-key", f"document/{body['cune']}"):
            assert client.post(f"/ubl2.1/status/{path}", headers=headers).status_code == 200
            assert sent[-1]["url"] == codes.DIAN_URLS["1"]
        client.post("/ubl2.1/status/zip/otro", headers=headers)
        assert sent[-1]["url"] != codes.DIAN_URLS["1"]  # la factura sigue en su propio ambiente
        body, _, root = post(client, headers, "payroll", payload("nomina", consecutive=5))
        assert root.find("{*}InformacionGeneral").get("Ambiente") == "1"
        assert "catalogo-vpfe.dian" in root.findtext("{*}CodigoQR") and body["cune"] == recompute_cune(root, "102")
    finally:
        client.put("/ubl2.1/config/payroll-software", headers=headers, json={"id": SOFTWARE_ID, "pin": PIN})


def test_file_names_use_hexadecimal_consecutive(client, headers):
    with SessionLocal() as db:
        company = db.scalars(select(models.Company).where(models.Company.identification_number == NIT)).one()
        send = db.scalars(select(models.Send).where(models.Send.company_id == company.id,
                                                    models.Send.type_document_id == 9)).one()
        send.next_consecutive = 300
        db.commit()
    body, _, _ = post(client, headers, "payroll", payload("nomina", consecutive=6))
    assert body["xml_file_name"].endswith("0000012C.xml")


def test_rejected_by_dian(client, headers):
    VALID["value"] = False
    try:
        body, _, _ = post(client, headers, "payroll", payload("nomina", consecutive=7))
    finally:
        VALID["value"] = True
    assert body["is_valid"] is False


# --------------------------------------------------------------------------- validaciones


def _set(data: dict, path: str, value):
    *parents, last = path.split(".")
    for key in parents:
        data = data[int(key) if key.isdigit() else key]
    data[last] = value


@pytest.mark.parametrize("path,value,field", [
    ("accrued.accrued_total", "2700000.00", "accrued.accrued_total"),
    ("deductions.deductions_total", "1.00", "deductions.deductions_total"),
    ("accrued.salario", "1", "accrued.salario"),  # campo desconocido
    ("accrued.HEDs.0.percentage", 1, "accrued.HEDs.0.percentage"),  # código en vez de porcentaje
    ("accrued.salary", "-1", "accrued.salary"),
    ("worker.identification_number", "AB123", "worker.identification_number"),
    ("worker.type_worker_id", 99, "worker.type_worker_id"),
    ("worker.type_document_identification_id", 13, "worker.type_document_identification_id"),  # PPT
    ("period.settlement_end_date", "2026-10-01", "period"),
    ("payment.bank_name", None, "payment"),
    ("prefix", "N-1", "prefix"),
    ("date", "2026-02-31", "body"),
    ("novelty", {"novelty": True}, "novelty"),
])
def test_invalid_payroll(client, headers, path, value, field):
    data = copy.deepcopy(payload("nomina"))
    _set(data, path, value)
    r = client.post("/ubl2.1/payroll", headers=headers, json=data)
    assert r.status_code == 422, r.text
    assert field in r.json()["errors"], r.text


def test_totals_tolerance(client, headers):
    data = payload("nomina", consecutive=8)
    data["accrued"]["accrued_total"] = "2625002.00"
    post(client, headers, "payroll", data)


def test_deductions_cannot_exceed_accrued(client, headers):
    data = payload("nomina")
    data["deductions"].update(debt="5000000.00", deductions_total="5344000.00")
    r = client.post("/ubl2.1/payroll", headers=headers, json=data)
    assert r.status_code == 422 and "negativo" in r.text


def test_adjustment_fields_match_note_type(client, headers):
    incomplete = {k: v for k, v in payload("nota-ajuste-reemplazar").items() if k != "worker"}
    r = client.post("/ubl2.1/payroll-adjust-note", headers=headers, json=incomplete)
    assert r.status_code == 422 and "worker" in r.text
    r = client.post("/ubl2.1/payroll-adjust-note", headers=headers, json=payload("nota-ajuste-reemplazar", type_note=2))
    assert r.status_code == 422 and "Para eliminar" in r.text


def test_attached_document_not_available_and_account_redacted(client, headers):
    body, _, _ = post(client, headers, "payroll", payload("nomina", consecutive=9))
    r = client.post(f"/ubl2.1/attached-document/{body['cune']}", headers=headers)
    assert r.status_code == 422 and "nómina" in r.text
    with SessionLocal() as db:
        logs = [log.payload for log in db.scalars(select(models.Log)) if log.payload["uri"] == "/ubl2.1/payroll"]
    assert logs and all(log["body"]["payment"]["account_number"] == "***" for log in logs)


def test_software_pin_is_not_logged(client, headers):
    for route in ("software", "payroll-software"):
        r = client.put(f"/ubl2.1/config/{route}", headers=headers, json={
            "id": SOFTWARE_ID, "pin": PIN, "url": "https://vpfe-hab.dian.gov.co/WcfDianCustomerServices.svc"})
        assert r.status_code == 200, r.text
        with SessionLocal() as db:
            logs = [log.payload for log in db.scalars(select(models.Log)) if log.payload["uri"].endswith(f"/config/{route}")]
        assert logs and all(log["body"]["pin"] == "***" for log in logs)
        assert logs[-1]["body"]["id"] == SOFTWARE_ID
