"""Emisión de nómina electrónica y notas de ajuste (envío directo y set de pruebas)."""

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app import models
from app.auth import current_user
from app.database import get_db
from app.payroll.builder import process_payroll
from app.payroll.schemas import PayrollAdjustmentIn, PayrollIn

router = APIRouter(prefix="/ubl2.1", tags=["Nómina electrónica"])


@router.post("/payroll", summary="Enviar nómina individual (SendNominaSync)")
def payroll(data: PayrollIn, user: models.User = Depends(current_user), db: Session = Depends(get_db)):
    return process_payroll(db, user, data)


@router.post("/payroll/{test_set_id}", summary="Enviar nómina individual al set de pruebas (SendTestSetAsync)")
def payroll_test_set(test_set_id: str, data: PayrollIn, user: models.User = Depends(current_user),
                     db: Session = Depends(get_db)):
    return process_payroll(db, user, data, test_set_id)


@router.post("/payroll-adjust-note", summary="Reemplazar o eliminar una nómina transmitida (SendNominaSync)")
def payroll_adjustment(data: PayrollAdjustmentIn, user: models.User = Depends(current_user),
                       db: Session = Depends(get_db)):
    return process_payroll(db, user, data)


@router.post("/payroll-adjust-note/{test_set_id}", summary="Enviar nota de ajuste de nómina al set de pruebas")
def payroll_adjustment_test_set(test_set_id: str, data: PayrollAdjustmentIn,
                                user: models.User = Depends(current_user), db: Session = Depends(get_db)):
    return process_payroll(db, user, data, test_set_id)
