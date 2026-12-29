"""JSON de entrada de la nómina electrónica.

Sigue la estructura de campos de APIDIAN. A diferencia de los demás documentos, aquí un campo desconocido es un
error: en una nómina, un devengado mal escrito que se ignora en silencio termina en un pago mal reportado.
"""

from datetime import date
from decimal import ROUND_HALF_EVEN, Decimal
from typing import Annotated, Literal

from pydantic import (AfterValidator, BaseModel, BeforeValidator, ConfigDict, Field, NaiveDatetime, StringConstraints,
                      model_validator)

from app.payroll.codes import ADJUSTMENT_TYPE_DOCUMENT_ID, NOTE_REPLACE, PAYROLL_TYPE_DOCUMENT_ID
from app.schemas import DateStr, TimeStr, digits

CENTS = Decimal("0.01")


def _round(value: Decimal) -> Decimal:
    return value.quantize(CENTS, rounding=ROUND_HALF_EVEN)  # numeral 1.1.1.1


def _reject_code(value: Decimal) -> Decimal:
    if value < 10:
        raise ValueError("percentage es el porcentaje del recargo (p. ej. 25.00), no el código de la tabla 5.5.5.")
    return value


Money = Annotated[Decimal, Field(ge=0, max_digits=18, allow_inf_nan=False), AfterValidator(_round)]
Quantity = Annotated[Decimal, Field(ge=0, max_digits=9, allow_inf_nan=False), AfterValidator(_round)]
Percent = Annotated[Decimal, Field(ge=0, lt=1000, allow_inf_nan=False), AfterValidator(_round)]
Days = Annotated[int, Field(ge=0)]
Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=60)]
Cune = Annotated[str, StringConstraints(strip_whitespace=True, to_lower=True, pattern=r"^[0-9a-fA-F]{96}$")]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


def _require_any(model: BaseModel, *fields: str) -> None:
    if all(getattr(model, f) is None for f in fields):
        raise ValueError(f"Debe informar al menos uno de: {', '.join(fields)}.")


class DateRange(Strict):
    start_date: date | None = None
    end_date: date | None = None

    @model_validator(mode="after")
    def _range(self):
        if self.start_date and self.end_date and self.end_date < self.start_date:
            raise ValueError("end_date no puede ser anterior a start_date.")
        return self


# --------------------------------------------------------------------------- configuración


class PayrollSoftwareIn(Strict):
    id: Text
    pin: digits(5)
    type_environment_id: Literal[1, 2] = 2
    url: Annotated[str, StringConstraints(pattern=r"^https?://")] | None = None  # por defecto, según el ambiente


# --------------------------------------------------------------------------- devengados


class Overtime(Strict):
    start_time: NaiveDatetime | None = None
    end_time: NaiveDatetime | None = None
    quantity: Quantity
    percentage: Annotated[Percent, AfterValidator(_reject_code)] | None = None  # por defecto, el de la tabla 5.5.5
    payment: Money

    @model_validator(mode="after")
    def _range(self):
        if self.start_time and self.end_time and self.end_time <= self.start_time:
            raise ValueError("end_time debe ser posterior a start_time.")
        return self


class DaysPayment(DateRange):
    quantity: Days
    payment: Money


class DaysOnly(DateRange):
    quantity: Days


class PaidVacation(Strict):
    quantity: Days
    payment: Money


class ServiceBonus(Strict):
    quantity: Days
    payment: Money
    paymentNS: Money | None = None


class Severance(Strict):
    payment: Money
    percentage: Percent
    interest_payment: Money


class WorkDisability(DaysPayment):
    type: Literal[1, 2, 3]  # tabla 5.5.6: 1 común, 2 profesional, 3 laboral


class Bonus(Strict):
    salary_bonus: Money | None = None
    non_salary_bonus: Money | None = None

    @model_validator(mode="after")
    def _any(self):
        _require_any(self, "salary_bonus", "non_salary_bonus")
        return self


class Aid(Strict):
    salary_assistance: Money | None = None
    non_salary_assistance: Money | None = None

    @model_validator(mode="after")
    def _any(self):
        _require_any(self, "salary_assistance", "non_salary_assistance")
        return self


class OtherConcept(Strict):
    description_concept: Text
    salary_concept: Money | None = None
    non_salary_concept: Money | None = None

    @model_validator(mode="after")
    def _any(self):
        _require_any(self, "salary_concept", "non_salary_concept")
        return self


class Compensation(Strict):
    ordinary_compensation: Money
    extraordinary_compensation: Money


class EpctvBonus(Strict):
    paymentS: Money | None = None
    paymentNS: Money | None = None
    salary_food_payment: Money | None = None
    non_salary_food_payment: Money | None = None

    @model_validator(mode="after")
    def _any(self):
        _require_any(self, "paymentS", "paymentNS", "salary_food_payment", "non_salary_food_payment")
        return self


class Commission(Strict):
    commission: Money


class ThirdPartyPayment(Strict):
    third_party_payment: Money


class Advance(Strict):
    advance: Money


class Accrued(Strict):
    worked_days: Annotated[int, Field(ge=0, le=99)]
    salary: Money
    transportation_allowance: Money | None = None
    salary_viatics: Money | None = None
    non_salary_viatics: Money | None = None
    HEDs: list[Overtime] = []
    HENs: list[Overtime] = []
    HRNs: list[Overtime] = []
    HEDDFs: list[Overtime] = []
    HRDDFs: list[Overtime] = []
    HENDFs: list[Overtime] = []
    HRNDFs: list[Overtime] = []
    common_vacation: list[DaysPayment] = []
    paid_vacation: list[PaidVacation] = []
    # El XML admite una sola prima y un solo registro de cesantías por documento.
    service_bonus: Annotated[list[ServiceBonus], Field(max_length=1)] = []
    severance: Annotated[list[Severance], Field(max_length=1)] = []
    work_disabilities: list[WorkDisability] = []
    maternity_leave: list[DaysPayment] = []
    paid_leave: list[DaysPayment] = []
    non_paid_leave: list[DaysOnly] = []
    bonuses: list[Bonus] = []
    aid: list[Aid] = []
    legal_strike: list[DaysOnly] = []
    other_concepts: list[OtherConcept] = []
    compensations: list[Compensation] = []
    epctv_bonuses: list[EpctvBonus] = []
    commissions: list[Commission] = []
    third_party_payments: list[ThirdPartyPayment] = []
    advances: list[Advance] = []
    endowment: Money | None = None
    sustenance_support: Money | None = None
    telecommuting: Money | None = None
    withdrawal_bonus: Money | None = None
    compensation: Money | None = None
    refund: Money | None = None
    accrued_total: Money


# --------------------------------------------------------------------------- deducciones


class LaborUnion(Strict):
    percentage: Percent
    deduction: Money


class Sanction(Strict):
    public_sanction: Money = Decimal("0.00")
    private_sanction: Money = Decimal("0.00")


class Order(Strict):
    description: Text
    deduction: Money


class OtherDeduction(Strict):
    other_deduction: Money


class Deductions(Strict):
    # Salud y pensión son obligatorias en el XML aunque valgan 0.00 (pensionados, aprendices).
    eps_percentage: Percent
    eps_deduction: Money
    pension_percentage: Percent
    pension_deduction: Money
    fondosp_percentage: Percent | None = None
    fondosp_deduction_SP: Money | None = None
    fondosp_sub_percentage: Percent | None = None
    fondosp_deduction_sub: Money | None = None
    labor_union: list[LaborUnion] = []
    sanctions: list[Sanction] = []
    orders: list[Order] = []
    third_party_payments: list[ThirdPartyPayment] = []
    advances: list[Advance] = []
    other_deductions: list[OtherDeduction] = []
    voluntary_pension: Money | None = None
    withholding_at_source: Money | None = None
    afc: Money | None = None
    cooperative: Money | None = None
    tax_liens: Money | None = None
    supplementary_plan: Money | None = None
    education: Money | None = None
    refund: Money | None = None
    debt: Money | None = None
    deductions_total: Money

    @model_validator(mode="after")
    def _solidarity_fund(self):
        for percent, value in (("fondosp_percentage", "fondosp_deduction_SP"),
                               ("fondosp_sub_percentage", "fondosp_deduction_sub")):
            if (getattr(self, percent) is None) != (getattr(self, value) is None):
                raise ValueError(f"{percent} y {value} deben informarse juntos.")
        return self


# --------------------------------------------------------------------------- documento


class Period(Strict):
    admision_date: date
    retirement_date: date | None = None
    settlement_start_date: date
    settlement_end_date: date
    # Días desde el ingreso con año de 360 días; si no se informa, se calcula hasta el retiro o el fin del periodo.
    worked_time: Annotated[int, Field(ge=1)] | None = None

    @model_validator(mode="after")
    def _dates(self):
        if self.settlement_end_date < self.settlement_start_date:
            raise ValueError("settlement_end_date no puede ser anterior a settlement_start_date.")
        if self.admision_date > self.settlement_end_date:
            raise ValueError("admision_date no puede ser posterior a settlement_end_date.")
        if self.retirement_date and self.retirement_date < self.admision_date:
            raise ValueError("retirement_date no puede ser anterior a admision_date.")
        return self


class Worker(Strict):
    type_worker_id: int
    sub_type_worker_id: int = 1
    type_document_identification_id: int
    identification_number: digits(1, 15)
    surname: Name
    second_surname: Annotated[str, StringConstraints(strip_whitespace=True, max_length=60)] = ""
    first_name: Name
    middle_name: Name | None = None
    municipality_id: int
    address: Text
    high_risk_pension: bool = False
    integral_salary: bool = False
    type_contract_id: int
    salary: Money


class Payment(Strict):
    payment_method_id: int
    bank_name: Text | None = None
    account_type: Text | None = None
    account_number: Text | None = None

    @model_validator(mode="after")
    def _bank(self):
        bank = (self.bank_name, self.account_type, self.account_number)
        if any(bank) and not all(bank):
            raise ValueError("bank_name, account_type y account_number deben informarse juntos.")
        return self


class PaymentDate(Strict):
    payment_date: date


class Novelty(Strict):
    novelty: bool
    uuidnov: Cune | None = None

    @model_validator(mode="after")
    def _uuid(self):
        if self.novelty and not self.uuidnov:
            raise ValueError("uuidnov (CUNE del documento con la novedad contractual) es obligatorio si novelty es true.")
        return self


def _as_list(value):
    return [value] if isinstance(value, str) else value


class NumberedDocument(Strict):
    type_document_id: int
    date: DateStr | None = None  # fecha de generación; por defecto, hoy
    time: TimeStr | None = None
    prefix: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9]{0,10}$")] = ""
    consecutive: Annotated[int, Field(ge=1)]
    notes: Annotated[list[Text], BeforeValidator(_as_list)] = []

    @property
    def number(self) -> str:
        return f"{self.prefix}{self.consecutive}"

    @model_validator(mode="after")
    def _issue_date(self):
        if self.date is not None:
            try:
                date.fromisoformat(self.date)
            except ValueError:
                raise ValueError("date no es una fecha válida.") from None
        return self


class PayrollIn(NumberedDocument):
    type_document_id: Literal[PAYROLL_TYPE_DOCUMENT_ID]
    novelty: Novelty | None = None
    period: Period
    worker_code: Text | None = None
    payroll_period_id: int
    worker: Worker
    payment: Payment
    payment_dates: Annotated[list[PaymentDate], Field(min_length=1)]
    accrued: Accrued
    deductions: Deductions
    rounding: Money | None = None


class Predecessor(Strict):
    predecessor_number: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9]{1,50}$")]
    predecessor_cune: Cune
    predecessor_issue_date: date


class PayrollAdjustmentIn(NumberedDocument):
    type_document_id: Literal[ADJUSTMENT_TYPE_DOCUMENT_ID]
    type_note: Literal[1, 2]  # 1 reemplazar, 2 eliminar
    predecessor: Predecessor
    period: Period | None = None
    worker_code: Text | None = None
    payroll_period_id: int | None = None
    worker: Worker | None = None
    payment: Payment | None = None
    payment_dates: list[PaymentDate] = []
    accrued: Accrued | None = None
    deductions: Deductions | None = None
    rounding: Money | None = None

    @model_validator(mode="after")
    def _by_type(self):
        required = ("period", "payroll_period_id", "worker", "payment", "payment_dates", "accrued", "deductions")
        if self.type_note == NOTE_REPLACE:
            missing = [f for f in required if not getattr(self, f)]
            if missing:
                raise ValueError(f"Para reemplazar (type_note=1) son obligatorios: {', '.join(missing)}.")
        else:
            extra = [f for f in (*required, "worker_code", "rounding") if getattr(self, f)]
            if extra:
                raise ValueError(f"Para eliminar (type_note=2) no se informan: {', '.join(extra)}. "
                                 "Si quiere corregir la nómina use type_note=1.")
        return self


