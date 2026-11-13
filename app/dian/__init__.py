"""Port a Python de la librería PHP stenfrank/ubl21dian v2.0 (firma XAdES, CUFE/CUDE y SOAP DIAN)."""

from datetime import timedelta, timezone

# Colombia no tiene horario de verano: UTC-05:00 fijo (evita depender de tzdata en Windows).
COLOMBIA_TZ = timezone(timedelta(hours=-5), "America/Bogota")
