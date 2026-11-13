"""Códigos fijos del Anexo Técnico de Factura Electrónica de Venta versión 1.9 (Resolución 000165 de 2023).

Fuente: caja de herramientas DIAN "Caja de herramientas FE_V19_(v2026)", carpeta "Tablas Referenciadas".
"""

ANNEX_VERSION = "1.9"

# Namespace de las extensiones DIAN (sts). La versión de 2019 usaba
# http://www.dian.gov.co/contratos/facturaelectronica/v1/Structures, que ya no corresponde al XSD oficial.
STS_NAMESPACE = "dian:gov:co:facturaelectronica:Structures-2-1"

# cbc:ProfileID (reglas FAD03, CAD03, DAD03)
PROFILE_ID = {
    "Invoice": "DIAN 2.1: Factura Electrónica de Venta",
    "CreditNote": "DIAN 2.1: Nota Crédito de Factura Electrónica de Venta",
    "DebitNote": "DIAN 2.1: Nota Débito de Factura Electrónica de Venta",
}

# 13.1.5.2 / 13.1.5.3 Tipos de operación (cbc:CustomizationID) de notas
CREDIT_NOTE_OPERATIONS = {
    20: "Nota Crédito que referencia una factura electrónica.",
    22: "Nota Crédito sin referencia a una factura electrónica.",
}
DEBIT_NOTE_OPERATIONS = {
    30: "Nota Débito que referencia una factura electrónica.",
    32: "Nota Débito sin referencia a una factura electrónica.",
}
OPERATIONS_WITH_REFERENCE = {20, 30}

# 13.2.4 / 13.2.5 Concepto de corrección (cac:DiscrepancyResponse). La DIAN rechaza la nota si
# cbc:Description no corresponde exactamente al texto de la tabla (reglas CBF04 / DBF04).
CREDIT_NOTE_CONCEPTS = {
    1: "Devolución parcial de los bienes y/o no aceptación parcial del servicio",
    2: "Anulación de factura electrónica",
    3: "Rebaja o descuento parcial o total",
    4: "Ajuste de precio",
    5: "Descuento comercial por pronto pago",
    6: "Descuento comercial por volumen de ventas",
}
DEBIT_NOTE_CONCEPTS = {
    1: "Intereses",
    2: "Gastos por cobrar",
    3: "Cambio del valor",
    4: "Otros",
}
CREDIT_NOTE_VOID_CONCEPT = 2  # regla CBF03a: no se permite con CustomizationID 22

# 11.1.7.1 URL QRCode (regla FAB36): se completa con el CUFE/CUDE
QR_URL = {
    "1": "https://catalogo-vpfe.dian.gov.co/document/searchqr?documentkey=",
    "2": "https://catalogo-vpfe-hab.dian.gov.co/document/searchqr?documentkey=",
}

# Convención para consumidor final (reglas FAK20, FAK21, FAK26, FAK40, FAK62, FAK63)
FINAL_CONSUMER_ID = "222222222222"
