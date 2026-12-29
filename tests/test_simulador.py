"""El API contra el simulador local de la DIAN (tools/simulador_dian.py)."""

import base64
import io
import zipfile

import httpx
import pytest
from fastapi.testclient import TestClient

from app.dian import soap
from app.documents.builder import find_value
from app.payroll.codes import DIAN_URLS
from tests.test_payroll import PIN, SOFTWARE_ID, client, headers, payload, sent  # noqa: F401
from tools import simulador_dian

URL = "http://localhost:9000/WcfDianCustomerServices.svc"


@pytest.fixture(scope="module")
def simulator(client, headers):  # noqa: F811
    r = client.put("/ubl2.1/config/payroll-software", headers=headers, json={"id": SOFTWARE_ID, "pin": PIN, "url": URL})
    assert r.json()["payroll_software"]["url"] == URL
    sim = TestClient(simulador_dian.app)

    def forward(url, content, headers, timeout, verify):
        assert url == URL
        r = sim.post("/WcfDianCustomerServices.svc", content=content, headers=headers)
        return httpx.Response(r.status_code, content=r.content)

    previous, soap.httpx.post = soap.httpx.post, forward
    yield sim
    soap.httpx.post = previous


def send(client, headers, route, data):  # noqa: F811
    r = client.post(f"/ubl2.1/{route}", headers=headers, json=data)
    assert r.status_code == 200, r.text
    return r.json()


def test_accept_duplicate_and_adjust(client, headers, simulator):  # noqa: F811
    data = payload("nomina", date="2026-11-30", time="10:00:00")
    body = send(client, headers, "payroll", data)
    assert body["is_valid"] is True and find_value(body["ResponseDian"], "XmlDocumentKey") == body["cune"]
    again = send(client, headers, "payroll", data)
    assert again["is_valid"] is False and "procesado anteriormente" in str(again["ResponseDian"])

    later = send(client, headers, "payroll", {**data, "time": "11:00:00"})  # mismo número con otro CUNE
    assert later["cune"] != body["cune"] and later["is_valid"] is False

    predecessor = {"predecessor_number": "NE1", "predecessor_cune": body["cune"], "predecessor_issue_date": "2026-11-30"}
    for name in ("nota-ajuste-reemplazar", "nota-ajuste-eliminar"):
        note = send(client, headers, "payroll-adjust-note", payload(name, predecessor=predecessor))
        assert note["is_valid"] is True and "Notificación" not in str(note["ResponseDian"])
    note = send(client, headers, "payroll-adjust-note", payload("nota-ajuste-eliminar", consecutive=50))
    assert note["is_valid"] is True and "Notificación" in str(note["ResponseDian"])

    status = client.post(f"/ubl2.1/status/document/{body['cune']}", headers=headers).json()
    assert find_value(status, "IsValid") == "true"


def test_requested_rejection(client, headers, simulator):  # noqa: F811
    body = send(client, headers, "payroll", payload("nomina", consecutive=20, notes=["Simular rechazo"]))
    assert body["is_valid"] is False and find_value(body["ResponseDian"], "StatusCode") == "99"


def test_test_set(client, headers, simulator):  # noqa: F811
    body = send(client, headers, "payroll/un-test-set", payload("nomina", consecutive=30))
    assert body["is_valid"] is None
    zip_key = find_value(body["ResponseDian"], "ZipKey")
    status = client.post(f"/ubl2.1/status/zip/{zip_key}", headers=headers).json()
    assert find_value(status, "IsValid") == "true" and find_value(status, "XmlDocumentKey") == body["cune"]
    unknown = simulator.post("/", content=soap._body("GetStatus", trackId="0" * 96))
    assert unknown.status_code == 200 and "NSU no encontrado" in unknown.text
    unsupported = simulator.post("/", content=soap._body("SendBillAsync", fileName="a", contentFile="b"))
    assert unsupported.status_code == 500 and "no está simulada" in unsupported.text


def test_tampered_document_is_rejected(client, headers, simulator):  # noqa: F811
    body = send(client, headers, "payroll", payload("nomina", consecutive=40))
    original = base64.b64decode(base64.b64decode(body["ZipBase64Bytes"]))
    with zipfile.ZipFile(io.BytesIO(original)) as zf:
        xml = zf.read(body["xml_file_name"])

    def rezip(content: bytes) -> str:
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as zf:
            zf.writestr("x.xml", content)
        return base64.b64encode(buffer.getvalue()).decode()

    for _ in range(2):
        simulador_dian.accepted.clear()
        simulador_dian.numbers.clear()
        assert simulador_dian.validate(rezip(xml))["valid"] is True
    changed = simulador_dian.validate(rezip(xml.replace(b"2281000.00", b"9281000.00")))
    assert changed["valid"] is False and any(m.startswith("Firma") for m in changed["messages"])
    invalid = simulador_dian.validate(rezip(xml.replace(b"<Periodo ", b"<Periodo Otro=\"1\" ")))
    assert any(m.startswith("XSD") for m in invalid["messages"])
    assert simulador_dian.validate("no es zip")["valid"] is False
    assert simulador_dian.validate(rezip(b"<Invoice/>"))["valid"] is False


def test_real_url_is_restored(client, headers, simulator):  # noqa: F811
    r = client.put("/ubl2.1/config/payroll-software", headers=headers, json={"id": SOFTWARE_ID, "pin": PIN})
    assert r.json()["payroll_software"]["url"] == DIAN_URLS["2"]
