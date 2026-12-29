"""Emisión de factura, nota crédito y nota débito (envío normal y set de pruebas)."""

from fastapi import APIRouter, Depends, HTTPException, Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import models
from app.auth import current_user
from app.database import get_db
from app.documents.attached import create_attached_document
from app.documents.builder import CREDIT_NOTE, DEBIT_NOTE, INVOICE, process_document
from app.documents.logo import load_logo
from app.documents.pdf import catalog_names, render_pdf
from app.mail import send_document_email
from app.payroll.codes import PAYROLL_TYPE_DOCUMENT_IDS
from app.payroll.pdf import payroll_names, render_payroll_pdf
from app.schemas import AttachedDocumentIn, CreditNoteIn, DebitNoteIn, InvoiceIn, SendEmailIn

router = APIRouter(prefix="/ubl2.1", tags=["Documentos"])


@router.post("/invoice", summary="Enviar factura (SendBillAsync)")
def invoice(data: InvoiceIn, user: models.User = Depends(current_user), db: Session = Depends(get_db)):
    return process_document(db, user, data, INVOICE)


@router.post("/invoice/{test_set_id}", summary="Enviar factura al set de pruebas (SendTestSetAsync)")
def invoice_test_set(test_set_id: str, data: InvoiceIn, user: models.User = Depends(current_user),
                     db: Session = Depends(get_db)):
    return process_document(db, user, data, INVOICE, test_set_id)


@router.post("/credit-note", summary="Enviar nota crédito (SendBillAsync)")
def credit_note(data: CreditNoteIn, user: models.User = Depends(current_user), db: Session = Depends(get_db)):
    return process_document(db, user, data, CREDIT_NOTE)


@router.post("/credit-note/{test_set_id}", summary="Enviar nota crédito al set de pruebas")
def credit_note_test_set(test_set_id: str, data: CreditNoteIn, user: models.User = Depends(current_user),
                         db: Session = Depends(get_db)):
    return process_document(db, user, data, CREDIT_NOTE, test_set_id)


@router.post("/debit-note", summary="Enviar nota débito (SendBillAsync)")
def debit_note(data: DebitNoteIn, user: models.User = Depends(current_user), db: Session = Depends(get_db)):
    return process_document(db, user, data, DEBIT_NOTE)


@router.post("/debit-note/{test_set_id}", summary="Enviar nota débito al set de pruebas")
def debit_note_test_set(test_set_id: str, data: DebitNoteIn, user: models.User = Depends(current_user),
                        db: Session = Depends(get_db)):
    return process_document(db, user, data, DEBIT_NOTE, test_set_id)


@router.post(
    "/attached-document/{uuid}",
    summary="Generar el contenedor AttachedDocument de un documento validado por la DIAN",
    description="Busca el documento por su CUFE/CUDE, obtiene el ApplicationResponse (GetStatus, o el enviado en el "
    "cuerpo) y devuelve el AttachedDocument firmado y el ZIP para entregar al adquiriente.",
)
def attached_document(uuid: str, data: AttachedDocumentIn | None = None, user: models.User = Depends(current_user),
                      db: Session = Depends(get_db)):
    data = data or AttachedDocumentIn()
    return create_attached_document(db, user, _issued_document(db, user, uuid), data.application_response,
                                    data.include_pdf)


@router.get(
    "/document/{uuid}/pdf",
    summary="Representación gráfica (PDF) de un documento enviado",
    response_class=Response,
    responses={200: {"content": {"application/pdf": {}}}},
)
def document_pdf(uuid: str, user: models.User = Depends(current_user), db: Session = Depends(get_db)):
    document = _issued_document(db, user, uuid)
    try:
        xml = document.xml_path.read_bytes()
    except OSError:
        raise HTTPException(status_code=404, detail=f"No se encontró el XML firmado {document.xml_file_name}.")
    logo = load_logo(user.company.id)
    if document.type_document_id in PAYROLL_TYPE_DOCUMENT_IDS:
        pdf = render_payroll_pdf(xml, payroll_names(db, xml), logo)
    else:
        pdf = render_pdf(xml, catalog_names(db), logo=logo)
    return Response(pdf, media_type="application/pdf",
                    headers={"Content-Disposition": f'inline; filename="{document.number}.pdf"'})


def _issued_document(db: Session, user: models.User, uuid: str) -> models.IssuedDocument:
    document = db.scalars(
        select(models.IssuedDocument)
        .where(models.IssuedDocument.company_id == user.company.id, models.IssuedDocument.uuid == uuid)
        .order_by(models.IssuedDocument.id.desc())
    ).first()
    if document is None:
        raise HTTPException(status_code=404, detail="No existe un documento de la empresa con ese CUFE/CUDE/CUNE.")
    return document


@router.post(
    "/attached-document/{uuid}/email",
    summary="Enviar al adquiriente el ZIP con el AttachedDocument (y el PDF) por correo",
    description="Genera el contenedor como /attached-document/{uuid} y lo envía con el asunto y las reglas del "
    "numeral 9.1 del anexo. Por defecto el destinatario es el correo del adquiriente informado en el documento.",
)
def send_attached_document(uuid: str, data: SendEmailIn | None = None, user: models.User = Depends(current_user),
                           db: Session = Depends(get_db)):
    data = data or SendEmailIn()
    return send_document_email(db, user, _issued_document(db, user, uuid), [str(t) for t in data.to or []] or None,
                               [str(c) for c in data.cc], data.application_response, data.include_pdf)
