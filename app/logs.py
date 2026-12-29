"""Datos sensibles del registro de peticiones (tabla `logs`).

`python -m app.logs` oculta los que hayan quedado en registros anteriores. Se puede ejecutar las veces que haga falta.
"""

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import models
from app.database import SessionLocal

REDACTED_FIELDS = {"certificate", "password", "pin", "technical_key", "logo", "account_number"}


def redact(value):
    if isinstance(value, dict):
        return {k: ("***" if k in REDACTED_FIELDS else redact(v)) for k, v in value.items()}
    if isinstance(value, list):
        return [redact(v) for v in value]
    return value


def redact_existing(db: Session) -> int:
    """Oculta los datos sensibles de los registros ya guardados y devuelve cuántos cambió."""
    changed = 0
    for log in db.scalars(select(models.Log).execution_options(yield_per=500)):
        clean = redact(log.payload)
        if clean != log.payload:
            log.payload = clean
            changed += 1
    db.commit()
    return changed


def main() -> None:
    with SessionLocal() as db:
        print(f"Registros corregidos: {redact_existing(db)}")


if __name__ == "__main__":
    main()
