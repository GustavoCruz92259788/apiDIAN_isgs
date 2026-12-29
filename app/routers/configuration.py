"""Configuración de empresa, software, certificado, resolución y ambiente (ConfigurationController)."""

import base64
import binascii
from datetime import date

from fastapi import APIRouter, Depends, Path
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import models
from app.auth import current_user, generate_token, hash_password, hash_token
from app.config import get_settings
from app.database import get_db
from app.dian.certificate import CertificateBundle, CertificateError
from app.documents.builder import Catalog, UnprocessableError
from app.documents.logo import LogoError, delete_logo, save_logo
from app.payroll.codes import DIAN_URLS
from app.payroll.schemas import PayrollSoftwareIn
from app.schemas import (
    CertificateIn,
    ConfigurationIn,
    EnvironmentIn,
    LogoIn,
    MailSettingsIn,
    ResolutionIn,
    SoftwareIn,
)

router = APIRouter(prefix="/ubl2.1/config", tags=["Configuración"])


def _create_company(db: Session, data: ConfigurationIn, nit: str, dv: str | None) -> dict:
    errors: dict[str, list[str]] = {}
    if not nit.isdigit() or not 1 <= len(nit) <= 15:
        errors["nit"] = ["El nit debe tener entre 1 y 15 dígitos."]
    if dv is not None and (not dv.isdigit() or len(dv) != 1):
        errors["dv"] = ["El dv debe ser un dígito."]
    if dv is None:
        errors["dv"] = ["El campo dv es obligatorio."]
    if db.scalars(select(models.Company).where(models.Company.identification_number == nit)).first():
        errors.setdefault("nit", []).append("El nit ya ha sido registrado.")
    if db.scalars(select(models.User).where(models.User.email == data.email)).first():
        errors["email"] = ["El email ya ha sido registrado."]

    cat = Catalog(db, errors)
    ids = {
        "language_id": (models.Language, data.language_id or 79),
        "party_tax_scheme_id": (models.PartyTaxScheme, data.party_tax_scheme_id or 1),
        "type_environment_id": (models.TypeEnvironment, data.type_environment_id or 2),
        "type_operation_id": (models.TypeOperation, data.type_operation_id or 10),
        "type_document_identification_id": (models.TypeDocumentIdentification, data.type_document_identification_id),
        "country_id": (models.Country, data.country_id or 46),
        "type_currency_id": (models.TypeCurrency, data.type_currency_id or 35),
        "type_organization_id": (models.TypeOrganization, data.type_organization_id),
        "type_regime_id": (models.TypeRegime, data.type_regime_id),
        "municipality_id": (models.Municipality, data.municipality_id),
    }
    for field, (model, value) in ids.items():
        cat.get(model, value, field)
    for i, liability_id in enumerate(data.type_liability_ids):
        cat.get(models.TypeLiability, liability_id, f"type_liability_ids.{i}")
    if errors:
        raise UnprocessableError(errors)

    token = generate_token()
    user = models.User(name=data.business_name, email=data.email, password=hash_password(token),
                       api_token=hash_token(token))
    company = models.Company(
        identification_number=nit,
        dv=dv,
        merchant_registration=data.merchant_registration,
        address=data.address,
        phone=data.phone,
        type_liability_ids=list(dict.fromkeys(data.type_liability_ids)),
        **{field: value for field, (_, value) in ids.items()},
    )
    user.company = company
    db.add(user)
    db.commit()
    return {"message": "Empresa creada con éxito", "password": token, "token": token, "company": company.to_dict()}


@router.post("/{nit}/{dv}", summary="Crear empresa (devuelve el token de acceso)")
def store(data: ConfigurationIn, nit: str = Path(...), dv: str = Path(...), db: Session = Depends(get_db)):
    return _create_company(db, data, nit, dv)


@router.put("/software", summary="Configurar software DIAN")
def store_software(data: SoftwareIn, user: models.User = Depends(current_user), db: Session = Depends(get_db)):
    company = user.company
    company.software = models.Software(
        identifier=data.id, pin=data.pin, url=data.url or get_settings().dian_default_url
    )
    db.commit()
    return {"message": "Software creado con éxito", "software": company.software.to_dict()}


@router.put("/payroll-software", summary="Configurar software DIAN de nómina electrónica")
def store_payroll_software(data: PayrollSoftwareIn, user: models.User = Depends(current_user),
                           db: Session = Depends(get_db)):
    software = user.company.payroll_software
    if software is None:
        software = user.company.payroll_software = models.PayrollSoftware()
    software.identifier = data.id
    software.pin = data.pin
    software.type_environment_id = data.type_environment_id
    software.url = data.url or DIAN_URLS[str(data.type_environment_id)]
    db.commit()
    return {"message": "Software de nómina configurado con éxito", "payroll_software": software.to_dict()}


@router.put("/certificate", summary="Cargar certificado digital (.p12 en base64)")
def store_certificate(data: CertificateIn, user: models.User = Depends(current_user), db: Session = Depends(get_db)):
    try:
        binary = base64.b64decode(data.certificate, validate=True)
        if not binary:
            raise ValueError
    except (binascii.Error, ValueError):
        raise UnprocessableError({"certificate": ["The base64 encoding is not valid."]})
    try:
        CertificateBundle.from_bytes(binary, data.password)
    except CertificateError as exc:
        raise UnprocessableError({"certificate": [str(exc)], "password": [str(exc)]},
                                 message="The certificate could not be read.")

    company = user.company
    name = f"{company.identification_number}{company.dv or ''}.p12"
    path = get_settings().storage_path / "certificates" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(binary)

    company.certificate = models.Certificate(name=name, password=data.password)
    db.commit()
    return {"message": "Certificado creado con éxito", "certificado": company.certificate.to_dict()}


@router.put("/resolution", summary="Configurar resolución / numeración")
def store_resolution(data: ResolutionIn, user: models.User = Depends(current_user), db: Session = Depends(get_db)):
    errors: dict[str, list[str]] = {}
    Catalog(db, errors).get(models.TypeDocument, data.type_document_id, "type_document_id")
    if errors:
        raise UnprocessableError(errors)

    company = user.company
    resolution = company.resolution_for(data.type_document_id)
    if resolution is None:
        resolution = models.Resolution(type_document_id=data.type_document_id)
        company.resolutions.append(resolution)
    resolution.prefix = data.prefix
    resolution.resolution = str(data.resolution) if data.resolution is not None else None
    resolution.resolution_date = date.fromisoformat(data.resolution_date) if data.resolution_date else None
    resolution.technical_key = data.technical_key
    resolution.from_ = data.from_
    resolution.to = data.to
    resolution.date_from = date.fromisoformat(data.date_from) if data.date_from else None
    resolution.date_to = date.fromisoformat(data.date_to) if data.date_to else None
    db.commit()
    return {"message": "Resolución creada con éxito", "resolution": resolution.to_dict()}


@router.put("/environment", summary="Cambiar ambiente (1 producción, 2 pruebas)")
def store_environment(data: EnvironmentIn, user: models.User = Depends(current_user), db: Session = Depends(get_db)):
    errors: dict[str, list[str]] = {}
    Catalog(db, errors).get(models.TypeEnvironment, data.type_environment_id, "type_environment_id")
    if errors:
        raise UnprocessableError(errors)
    user.company.type_environment_id = data.type_environment_id
    db.commit()
    db.refresh(user.company)
    return {"message": "Ambiente actualizado con éxito", "company": user.company.to_dict()}


@router.put("/logo", summary="Cargar el logo de la empresa para el PDF (imagen en base64)")
def store_logo(data: LogoIn, user: models.User = Depends(current_user)):
    try:
        binary = base64.b64decode(data.logo, validate=True)
    except (binascii.Error, ValueError):
        raise UnprocessableError({"logo": ["The base64 encoding is not valid."]})
    try:
        width, height = save_logo(user.company.id, binary)
    except LogoError as exc:
        raise UnprocessableError({"logo": [str(exc)]})
    return {"message": "Logo cargado con éxito", "logo": {"width": width, "height": height, "format": "PNG"}}


@router.delete("/logo", summary="Eliminar el logo de la empresa")
def remove_logo(user: models.User = Depends(current_user)):
    removed = delete_logo(user.company.id)
    return {"message": "Logo eliminado con éxito" if removed else "La empresa no tenía logo"}


@router.put("/email", summary="Configurar el servidor SMTP de la empresa para enviar documentos al adquiriente")
def store_mail_settings(data: MailSettingsIn, user: models.User = Depends(current_user), db: Session = Depends(get_db)):
    settings = db.query(models.MailSettings).filter_by(company_id=user.company.id).first()
    if settings is None:
        settings = models.MailSettings(company_id=user.company.id)
        db.add(settings)
    for field, value in data.model_dump().items():
        setattr(settings, field, str(value) if field == "from_address" else value)
    db.commit()
    db.refresh(settings)
    return {"message": "Correo configurado con éxito", "email": settings.to_dict()}


@router.delete("/email", summary="Eliminar el SMTP propio (se usará el del .env, si existe)")
def remove_mail_settings(user: models.User = Depends(current_user), db: Session = Depends(get_db)):
    deleted = db.query(models.MailSettings).filter_by(company_id=user.company.id).delete()
    db.commit()
    return {"message": "Configuración de correo eliminada" if deleted else "La empresa no tenía SMTP propio"}
