"""Consulta de estado ante la DIAN (StateController)."""

from fastapi import APIRouter, Depends
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app import models
from app.auth import current_user
from app.database import get_db
from app.dian.soap import DianClient
from app.documents.builder import dian_client, load_certificate
from app.payroll.builder import payroll_client
from app.payroll.codes import PAYROLL_TYPE_DOCUMENT_IDS

router = APIRouter(prefix="/ubl2.1/status", tags=["Estado"])


def _client(db: Session, company: models.Company, track_id: str) -> DianClient:
    """La nómina puede estar en un ambiente distinto al de la factura: se consulta donde se envió el documento."""
    cert = load_certificate(company)
    type_document_id = db.scalars(
        select(models.IssuedDocument.type_document_id)
        .where(models.IssuedDocument.company_id == company.id,
               or_(models.IssuedDocument.uuid == track_id, models.IssuedDocument.zip_key == track_id))
    ).first()
    if type_document_id in PAYROLL_TYPE_DOCUMENT_IDS and company.payroll_software is not None:
        return payroll_client(company, cert)
    return dian_client(company, cert)


@router.post("/zip/{track_id}", summary="Estado de un ZIP enviado (GetStatusZip)")
def status_zip(track_id: str, user: models.User = Depends(current_user), db: Session = Depends(get_db)):
    client = _client(db, user.company, track_id)
    return {"message": "Consulta generada con éxito", "ResponseDian": client.get_status_zip(track_id)}


@router.post("/document/{track_id}", summary="Estado de un documento por CUFE/CUNE/trackId (GetStatus)")
def status_document(track_id: str, user: models.User = Depends(current_user), db: Session = Depends(get_db)):
    client = _client(db, user.company, track_id)
    return {"message": "Consulta generada con éxito", "ResponseDian": client.get_status(track_id)}
