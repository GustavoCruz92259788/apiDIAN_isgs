"""Crea las tablas y carga los catálogos DIAN (archivos TSV heredados de soenac/api-dian).

Uso:  python -m app.seed
"""

import csv
from pathlib import Path

from sqlalchemy import insert, select, text
from sqlalchemy.orm import Session

from app import models
from app.database import Base, SessionLocal, engine

CATALOG_DIR = Path(__file__).parent / "data" / "catalogs"

# tabla -> (modelo, columnas en el orden del archivo)
CATALOGS: dict[str, tuple[type, list[str]]] = {
    "type_organizations": (models.TypeOrganization, ["id", "name", "code"]),
    "countries": (models.Country, ["id", "name", "code"]),
    "departments": (models.Department, ["id", "country_id", "name", "code"]),
    "municipalities": (models.Municipality, ["id", "department_id", "name", "code"]),
    "type_document_identifications": (models.TypeDocumentIdentification, ["id", "name", "code"]),
    "taxes": (models.Tax, ["id", "name", "description", "code"]),
    "type_regimes": (models.TypeRegime, ["id", "name", "code"]),
    "type_liabilities": (models.TypeLiability, ["id", "name", "code"]),
    "party_tax_schemes": (models.PartyTaxScheme, ["id", "name", "code"]),
    "payment_forms": (models.PaymentForm, ["id", "name", "code"]),
    "payment_methods": (models.PaymentMethod, ["id", "name", "code"]),
    "discounts": (models.Discount, ["id", "name", "code"]),
    "type_currencies": (models.TypeCurrency, ["id", "name", "code"]),
    "unit_measures": (models.UnitMeasure, ["id", "name", "code"]),
    "reference_prices": (models.ReferencePrice, ["id", "name", "code"]),
    "type_documents": (models.TypeDocument, ["id", "name", "code", "cufe_algorithm", "prefix"]),
    "type_item_identifications": (models.TypeItemIdentification, ["id", "name", "code", "code_agency"]),
    "type_operations": (models.TypeOperation, ["id", "name", "code"]),
    "type_environments": (models.TypeEnvironment, ["id", "name", "code"]),
    "languages": (models.Language, ["id", "name", "code"]),
    "payroll_periods": (models.PayrollPeriod, ["id", "name", "code"]),
    "type_contracts": (models.TypeContract, ["id", "name", "code"]),
    "type_workers": (models.TypeWorker, ["id", "name", "code"]),
    "sub_type_workers": (models.SubTypeWorker, ["id", "name", "code"]),
}


def read_catalog(table: str, columns: list[str]) -> list[dict]:
    rows = []
    with open(CATALOG_DIR / f"{table}.csv", encoding="utf-8", newline="") as fh:
        for raw in csv.reader(fh, delimiter="\t", quoting=csv.QUOTE_NONE):
            if not raw:
                continue
            row = {}
            for i, col in enumerate(columns):
                value = raw[i].strip() if i < len(raw) else ""
                # Igual que LOAD DATA en MySQL: los vacíos quedan como cadena vacía.
                row[col] = int(value) if col == "id" or col.endswith("_id") else value
            rows.append(row)
    return rows


def seed_catalogs(db: Session) -> dict[str, str]:
    """Inserta los códigos nuevos y actualiza los existentes (por id). No borra filas: si una tabla de la
    base tiene ids que ya no están en el catálogo, se informa para revisarlos manualmente."""
    report = {}
    for table, (model, columns) in CATALOGS.items():
        rows = read_catalog(table, columns)
        existing = {obj.id: obj for obj in db.scalars(select(model))}
        new_rows, updated = [], 0
        for row in rows:
            obj = existing.get(row["id"])
            if obj is None:
                new_rows.append(row)
                continue
            changed = False
            for col, value in row.items():
                if getattr(obj, col) != value:
                    setattr(obj, col, value)
                    changed = True
            updated += changed
        if new_rows:
            db.execute(insert(model), new_rows)
        stale = sorted(set(existing) - {r["id"] for r in rows})
        if new_rows or updated or stale:
            report[table] = f"{len(new_rows)} nuevos, {updated} actualizados" + (
                f", ids fuera del catálogo vigente: {stale[:10]}{'...' if len(stale) > 10 else ''}" if stale else ""
            )
    db.commit()

    # Ajusta las secuencias de PostgreSQL después de insertar ids explícitos.
    if db.bind.dialect.name == "postgresql":
        for table in CATALOGS:
            db.execute(text(f"SELECT setval(pg_get_serial_sequence('{table}', 'id'), COALESCE(MAX(id), 1)) FROM {table}"))
        db.commit()
    return report


def main() -> None:
    Base.metadata.create_all(engine)
    with SessionLocal() as db:
        report = seed_catalogs(db)
    if report:
        for table, summary in report.items():
            print(f"{table}: {summary}")
    else:
        print("Los catálogos ya estaban al día.")


if __name__ == "__main__":
    main()
