"""Factura electrónica de venta (FEV) en salud.

Fuentes:
- Ministerio de Salud y Protección Social, Resolución 000948 del 14 de mayo de 2026 (deroga las Resoluciones 2275
  de 2023, 558 y 1884 de 2024), artículos 11 y 12.
- Documento Técnico 2 "Campos de datos del sector salud, adicionales a la generación de la FEV", versión 001 del
  15 de julio de 2026 (https://www.sispro.gov.co/central-financiamiento/Pages/facturacion-electronica.aspx).
- Tablas de referencia SISPRO (web.sispro.gov.co): modalidadPago (actualizada 2025-11-14), coberturaPlan
  (2026-08-25), conceptoRecaudo (2025-05-16) y facturaSinContrato (2026-07-23). Los textos van tal como los publica
  SISPRO (sin tildes).
"""

ADMINISTRATIVE_ACT = "Resolución 948:2026"
RESPONSIBLE_VALUE = "url www.minsalud.gov.co"

# Tipos de operación (cbc:CustomizationID) del Documento Técnico 2, numeral 9.
# Los cuatro primeros activan el "método de cálculo del sector salud": PrepaidAmount se resta del total a pagar.
CREDITING_OPERATIONS = {"SS-CUFE", "SS-CUDE", "SS-POS", "SS-SNum"}
INFORMATIVE_OPERATIONS = {"SS-Reporte", "SS-SinAporte"}
COLLECTION_OPERATION = "SS-Recaudo"  # factura al usuario por el pago moderador: sin extensión de salud
INVOICE_OPERATIONS = CREDITING_OPERATIONS | INFORMATIVE_OPERATIONS | {COLLECTION_OPERATION}
# Para el mecanismo único de validación las notas solo pueden ser 20 (crédito) y 30 (débito).
NOTE_OPERATIONS = {20, 30}

# Tabla modalidadPago (solo las habilitadas; la 05 "Otra modalidad" está deshabilitada)
PAYMENT_MODALITIES = {
    "01": "Pago individual por caso / Conjunto integral de atenciones / Paquete / Canasta",
    "02": "Pago global prospectivo",
    "03": "Pago por capitacion",
    "04": "Pago por evento",
}

# Tabla coberturaPlan: nombre, modalidades permitidas (Extra_II) y conceptos de recaudo permitidos (Extra_III).
# Una lista vacía significa que la tabla no restringe.
COVERAGES = {
    "01": ("Plan de beneficios en salud financiado con UPC", {"01", "02", "03", "04"}, {"01", "02", "04", "05"}),
    "02": ("Presupuesto maximo", {"04"}, {"01", "02", "05"}),
    "03": ("Prima EPS / EOC, no asegurados SOAT", set(), set()),
    "04": ("Cobertura Poliza SOAT", {"01", "04"}, {"05"}),
    "05": ("Cobertura ARL", {"01", "02", "03", "04"}, {"04", "05"}),
    "06": ("Cobertura ADRES", {"01", "04"}, {"05"}),
    "07": ("Cobertura Salud Publica", {"01", "03", "04"}, {"05"}),
    "08": ("Cobertura entidad territorial, recursos de oferta", {"04"}, {"05"}),
    "09": ("Urgencias poblacion migrante", {"04"}, {"05"}),
    "10": ("Plan complementario en salud", {"01", "02", "03", "04"}, {"03", "04", "05"}),
    "11": ("Plan medicina prepagada", {"01", "02", "03", "04"}, {"03", "04", "05"}),
    "12": ("Otras polizas en salud", {"01", "04"}, {"03", "04", "05"}),
    "13": ("Cobertura Regimen Especial o Excepcion", {"01", "02", "03", "04"}, {"01", "02", "04", "05"}),
    "14": ("Cobertura Fondo Nacional de Salud de las Personas Privadas de la Libertad", {"01", "02", "03", "04"},
           {"04", "05"}),
    "15": ("Particular", {"01", "04"}, {"04", "05"}),
    "16": ("Plan de beneficios en salud financiado con UPC Contributivo", {"01", "02", "03", "04"},
           {"01", "02", "04", "05"}),
    "17": ("Plan de beneficios en salud financiado con UPC Subsidiado", {"01", "02", "03", "04"},
           {"01", "02", "04", "05"}),
}

# Tabla conceptoRecaudo usada en cac:PrepaidPayment/cbc:ID/@schemeID ("05 NO APLICA" no se reporta como pago).
COLLECTION_CONCEPTS = {
    "01": "COPAGO",
    "02": "CUOTA MODERADORA",
    "03": "PAGOS COMPARTIDOS EN PLANES VOLUNTARIOS DE SALUD",
    "04": "ANTICIPO",
}
NOT_APPLICABLE_CONCEPT = "05"

# Tabla facturaSinContrato
NO_CONTRACT_REASONS = {
    "01": "ATENCION DE URGENCIAS",
    "02": "ATENCION A CARGO DE ADRES O DE ASEGURADORA SOAT, PLANES VOLUNTARIOS DE SALUD",
    "03": "ATENCION EN SALUD POR FALLOS DE TUTELA/ORDENES JUDICIALES",
    "04": "ATENCION EN SALUD POR PORTABILIDAD O EN LOS CASOS DE ASIGNACION MASIVA DE AFILIADOS - ARTICULO "
          "2.5.3.4.7.9 DEL DECRETO 780/2016",
    "05": "ATENCION EN SALUD EN CASOS EXCEPCIONALES POR COTIZACIONES O AUTORIZACIONES SIN CONTRATO ATENCIONES "
          "ADICIONALES EXCEPCIONALES",
    "06": "GESTION RECUPERACION DE ORGANOS PARA TRASPLANTE EN CUMPLIMIENTO LEY ESTATUTARIA 1751 DE 2015",
    "07": "ATENCION A PACIENTES PARTICULARES",
}

# Nombres (Name) de la extensión, en el orden del Documento Técnico 2 (numeral 6)
FIELD_NAMES = ("CODIGO_PRESTADOR", "MODALIDAD_PAGO", "COBERTURA_PLAN_BENEFICIOS", "NUMERO_CONTRATO",
               "NUMERO_POLIZA", "FACTURA_SIN_CONTRATO")
SCHEME_NAMES = {
    "MODALIDAD_PAGO": "salud_modalidad_pago.gc",
    "COBERTURA_PLAN_BENEFICIOS": "salud_cobertura.gc",
    "FACTURA_SIN_CONTRATO": "salud_facturaSinContrato.gc",
}
