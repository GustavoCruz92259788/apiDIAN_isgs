"""Envío por correo del ZIP con el AttachedDocument al adquiriente (Anexo técnico 1.9, numeral 9.1).

Reglas del anexo: asunto "NIT;Nombre;Número;Tipo de documento;Nombre comercial", un único archivo ZIP adjunto y
máximo 2 MB por envío. El cuerpo del correo no está reglamentado.
"""

import base64
import smtplib
import ssl
from dataclasses import dataclass
from email.message import EmailMessage
from email.utils import formataddr, make_msgid

from sqlalchemy.orm import Session

from app import models
from app.config import get_settings
from app.documents.attached import create_attached_document
from app.documents.builder import UnprocessableError

MAX_ATTACHMENT_BYTES = 2 * 1024 * 1024  # numeral 9.1: peso máximo por envío
SECURITY_MODES = ("starttls", "ssl", "none")


class MailError(Exception):
    pass


@dataclass(frozen=True)
class SmtpConfig:
    host: str
    port: int
    username: str | None
    password: str | None
    security: str
    from_address: str
    from_name: str | None
    timeout: int = 30


def resolve_config(company: models.Company, db: Session) -> SmtpConfig:
    """SMTP propio de la empresa o, si no tiene, el configurado en las variables SMTP_* del .env."""
    settings = get_settings()
    own = db.query(models.MailSettings).filter_by(company_id=company.id).first()
    if own is not None:
        return SmtpConfig(own.host, own.port, own.username, own.password, own.security, own.from_address,
                          own.from_name, settings.smtp_timeout_seconds)
    if settings.smtp_host and settings.smtp_from_address:
        return SmtpConfig(settings.smtp_host, settings.smtp_port, settings.smtp_username, settings.smtp_password,
                          settings.smtp_security, settings.smtp_from_address, settings.smtp_from_name,
                          settings.smtp_timeout_seconds)
    raise UnprocessableError({"email": ["No hay servidor de correo configurado: use PUT /ubl2.1/config/email o las "
                                        "variables SMTP_* del .env."]})


def send_message(config: SmtpConfig, message: EmailMessage) -> None:
    context = ssl.create_default_context()  # verifica el certificado del servidor
    try:
        if config.security == "ssl":
            server = smtplib.SMTP_SSL(config.host, config.port, timeout=config.timeout, context=context)
        else:
            server = smtplib.SMTP(config.host, config.port, timeout=config.timeout)
        with server:
            server.ehlo()
            if config.security == "starttls":
                server.starttls(context=context)
                server.ehlo()
            if config.username:
                server.login(config.username, config.password or "")
            server.send_message(message)
    except (smtplib.SMTPException, OSError) as exc:
        raise MailError(f"{type(exc).__name__}: {exc}") from exc


def _body(result: dict, document: models.IssuedDocument, has_pdf: bool) -> str:
    contents = "el documento electrónico (AttachedDocument) con la validación de la DIAN"
    if has_pdf:
        contents += " y su representación gráfica en PDF"
    return (
        f"Señores {result['receiver_name']}:\n\n"
        f"Adjuntamos {document.type_document.name} No. {document.number} emitida por {result['sender_name']}, "
        f"NIT {result['sender_id']}.\n\n"
        f"El archivo {result['zip_file_name']} contiene {contents}.\n\n"
        f"CUFE/CUDE: {document.uuid}\n\n"
        "Este mensaje fue generado automáticamente por el sistema de facturación electrónica.\n"
    )


def send_document_email(
    db: Session,
    user: models.User,
    document: models.IssuedDocument,
    to: list[str] | None = None,
    cc: list[str] | None = None,
    application_response_b64: str | None = None,
    include_pdf: bool = True,
) -> dict:
    company = user.company
    config = resolve_config(company, db)  # antes de generar nada, para fallar rápido si no hay SMTP

    result = create_attached_document(db, user, document, application_response_b64, include_pdf)
    recipients = list(dict.fromkeys(to or ([result["receiver_email"]] if result["receiver_email"] else [])))
    if not recipients:
        raise UnprocessableError({"to": ["El documento no tiene correo del adquiriente; indique los destinatarios."]})

    zip_bytes = base64.b64decode(result["ZipBase64"])
    if len(zip_bytes) > MAX_ATTACHMENT_BYTES:
        raise UnprocessableError({"attachment": [
            f"El ZIP pesa {len(zip_bytes) / 1024 / 1024:.2f} MB y el anexo permite máximo 2 MB por envío "
            "(pruebe con include_pdf=false)."]})

    message = EmailMessage()
    message["Subject"] = result["email_subject"]
    message["From"] = formataddr((config.from_name or result["sender_name"], config.from_address))
    message["To"] = ", ".join(recipients)
    if cc:
        message["Cc"] = ", ".join(cc)
    message["Message-ID"] = make_msgid(domain=config.from_address.split("@")[-1])
    message.set_content(_body(result, document, bool(result["pdf_file_name"])))
    message.add_attachment(zip_bytes, maintype="application", subtype="zip", filename=result["zip_file_name"])

    log = models.EmailLog(company_id=company.id, document_id=document.id, recipients=recipients + list(cc or []),
                          subject=result["email_subject"], attachment_name=result["zip_file_name"], status="sent")
    try:
        send_message(config, message)
    except MailError as exc:
        log.status, log.error = "failed", str(exc)[:1000]
        db.add(log)
        db.commit()
        raise
    db.add(log)
    db.commit()
    return {
        "message": f"Correo enviado a {', '.join(recipients)}",
        "to": recipients,
        "cc": list(cc or []),
        "subject": result["email_subject"],
        "zip_file_name": result["zip_file_name"],
        "pdf_file_name": result["pdf_file_name"],
        "file_name": result["file_name"],
        "cufe": document.uuid,
    }
