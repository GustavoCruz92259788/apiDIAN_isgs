import json
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy.exc import SQLAlchemyError

from app import models
from app.auth import user_for_token
from app.config import get_settings
from app.database import Base, SessionLocal, engine
from app.dian.certificate import CertificateError
from app.dian.soap import DianClientError
from app.dian.xades import SignError
from app.documents.builder import UnprocessableError
from app.mail import MailError
from app.routers import configuration, documents, payroll, status

logger = logging.getLogger("apidian")
REDACTED_FIELDS = {"certificate", "password", "pin", "technical_key", "logo", "account_number"}


@asynccontextmanager
async def lifespan(_: FastAPI):
    Base.metadata.create_all(engine)
    yield


app = FastAPI(
    title=get_settings().app_name,
    description="Facturación electrónica DIAN UBL 2.1 (port en FastAPI de soenac/api-dian).",
    version="1.0.0",
    lifespan=lifespan,
)
app.include_router(configuration.router)
app.include_router(documents.router)
app.include_router(payroll.router)
app.include_router(status.router)


# --------------------------------------------------------------------------- errores (formato Laravel)


@app.exception_handler(UnprocessableError)
async def unprocessable_handler(_: Request, exc: UnprocessableError):
    return JSONResponse(status_code=422, content={"message": exc.message, "errors": exc.errors})


@app.exception_handler(RequestValidationError)
async def validation_handler(_: Request, exc: RequestValidationError):
    errors: dict[str, list[str]] = {}
    for err in exc.errors():
        loc = [str(p) for p in err["loc"] if p not in ("body", "path", "query")]
        # Los errores de model_validator llegan sin el nombre del campo final.
        key = ".".join(loc) or "body"
        message = err["msg"].removeprefix("Value error, ")
        errors.setdefault(key, []).append(message)
    return JSONResponse(status_code=422, content={"message": "The given data was invalid.", "errors": errors})


@app.exception_handler(CertificateError)
async def certificate_handler(_: Request, exc: CertificateError):
    return JSONResponse(status_code=422, content={"message": str(exc), "errors": {"certificate": [str(exc)]}})


@app.exception_handler(SignError)
async def sign_handler(_: Request, exc: SignError):
    return JSONResponse(status_code=422, content={"message": f"Error al firmar el documento: {exc}"})


@app.exception_handler(MailError)
async def mail_handler(_: Request, exc: MailError):
    return JSONResponse(status_code=502, content={"message": "No fue posible enviar el correo", "payload": str(exc)})


@app.exception_handler(DianClientError)
async def dian_handler(_: Request, exc: DianClientError):
    return JSONResponse(status_code=502, content={"message": "Error en la respuesta de la DIAN", "payload": str(exc)})


# --------------------------------------------------------------------------- log de peticiones (ApiLog)


def _redact(value):
    if isinstance(value, dict):
        return {k: ("***" if k in REDACTED_FIELDS else _redact(v)) for k, v in value.items()}
    if isinstance(value, list):
        return [_redact(v) for v in value]
    return value


@app.middleware("http")
async def api_log(request: Request, call_next):
    if request.url.path.startswith("/ubl2.1"):
        raw = await request.body()
        try:
            body = json.loads(raw) if raw else {}
        except ValueError:
            body = {}
        try:
            with SessionLocal() as db:
                auth = request.headers.get("authorization", "")
                token = auth[7:] if auth.lower().startswith("bearer ") else request.query_params.get("api_token")
                user = user_for_token(db, token)
                db.add(models.Log(
                    user_id=user.id if user else None,
                    payload=jsonable_encoder({"body": _redact(body), "uri": str(request.url.path)}),
                ))
                db.commit()
        except SQLAlchemyError:
            logger.exception("No fue posible registrar la petición en logs")
    return await call_next(request)


@app.get("/", include_in_schema=False)
def root():
    return {"name": get_settings().app_name, "docs": "/docs"}
