"""Consulta de estado ante la DIAN (StateController)."""

from fastapi import APIRouter, Depends

from app import models
from app.auth import current_user
from app.documents.builder import dian_client, load_certificate

router = APIRouter(prefix="/ubl2.1/status", tags=["Estado"])


@router.post("/zip/{track_id}", summary="Estado de un ZIP enviado (GetStatusZip)")
def status_zip(track_id: str, user: models.User = Depends(current_user)):
    client = dian_client(user.company, load_certificate(user.company))
    return {"message": "Consulta generada con éxito", "ResponseDian": client.get_status_zip(track_id)}


@router.post("/document/{track_id}", summary="Estado de un documento por CUFE/trackId (GetStatus)")
def status_document(track_id: str, user: models.User = Depends(current_user)):
    client = dian_client(user.company, load_certificate(user.company))
    return {"message": "Consulta generada con éxito", "ResponseDian": client.get_status(track_id)}
