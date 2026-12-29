# API DIAN UBL 2.1 en FastAPI

Facturación electrónica para Colombia (DIAN, UBL 2.1). Es una migración a Python/FastAPI + PostgreSQL de
[soenac/api-dian](https://github.com/soenac/api-dian) (Laravel) y de la librería de firma que usa,
[stenfrank/ubl21dian](https://github.com/stenfrank/ubl21dian) v2.0.

El XML sigue el **Anexo Técnico de Factura Electrónica de Venta versión 1.9** (Resolución DIAN 000165 de 2023,
obligatorio desde el 1 de mayo de 2024 y ratificado en la Resolución 227 de 2025), con las tablas de la caja de
herramientas oficial `Caja de herramientas FE_V19_(v2026)`. Ver [Anexo técnico 1.9](#anexo-técnico-19).

Incluye:

- Generación de XML UBL 2.1: factura (01), nota crédito (91) y nota débito (92).
- Cálculo de CUFE (factura, con clave técnica) y CUDE (notas, con PIN del software), SHA-384.
- `SoftwareSecurityCode` = SHA-384(id software + PIN + número del documento).
- Firma XAdES-EPES (política de firma DIAN v2, RSA-SHA256), con la cadena del certificado.
- Empaquetado ZIP, nombres de archivo DIAN (`fv` + NIT + PPP + año + consecutivo) y envío.
- Cliente SOAP 1.2 con WS-Security (BinarySecurityToken X.509): `SendBillAsync`, `SendTestSetAsync`,
  `GetStatus`, `GetStatusZip`.
- Contenedor electrónico `AttachedDocument` (numeral 6.4) firmado, con el documento y el `ApplicationResponse` de la
  DIAN, más el ZIP y el asunto de correo para entregarlo al adquiriente (numeral 9.1).
- Registro de los documentos enviados (tabla `documents`: número, CUFE/CUDE, archivos y `ZipKey` de la DIAN).
- Representación gráfica en PDF con el código QR en todas las páginas (numeral 11.1.7).
- Envío por correo al adquiriente del ZIP con el AttachedDocument y el PDF (numeral 9.1), por SMTP.
- Nómina electrónica: nómina individual y notas de ajuste, con su CUNE, envío síncrono y PDF. Ver
  [Nómina electrónica](#nómina-electrónica).
- Catálogos DIAN (municipios, unidades, impuestos, etc.) en `app/data/catalogs`.

## Estructura

```
app/
  main.py               FastAPI, manejo de errores con formato Laravel, log de peticiones
  config.py             variables de entorno (.env)
  database.py, models.py  SQLAlchemy 2 (PostgreSQL)
  seed.py               crea tablas y carga catálogos:  python -m app.seed
  logs.py               oculta datos sensibles del registro de peticiones:  python -m app.logs
  schemas.py            validación de entrada (equivalente a los FormRequest)
  auth.py               token Bearer (se guarda el sha256 del token)
  dian/
    codes.py            códigos fijos del anexo 1.9 (ProfileID, QR, conceptos de corrección, etc.)
    health.py           tablas y códigos del sector salud (Res. 948 de 2026, Documento Técnico 2)
    certificate.py      lectura .p12
    xades.py            firma XAdES + CUFE/CUDE
    soap.py             sobre SOAP, WS-Security y cliente HTTP
  documents/
    builder.py          arma el documento, firma, comprime y envía
    attached.py         contenedor AttachedDocument
    pdf.py              representación gráfica (PDF)
    logo.py             validación y almacenamiento del logo
  mail.py               envío del ZIP al adquiriente por SMTP
    templates/          plantillas Jinja2 del XML (port de las plantillas Blade)
  payroll/              nómina electrónica: JSON, XML, CUNE, envío y PDF
  routers/              endpoints
tests/                  pruebas de punta a punta con una DIAN simulada
tools/simulador_dian.py  simulador local de la DIAN para nómina (solo desarrollo)
```

## Instalación

Requisitos: Python 3.12 o superior y PostgreSQL.

```bash
python -m venv .venv
```

```bash
.venv/Scripts/pip install -r requirements-dev.txt
```

```bash
cp .env.example .env
```

Edite `DATABASE_URL` en `.env`, cree la base de datos y cargue los catálogos:

```bash
.venv/Scripts/python -m app.seed
```

```bash
.venv/Scripts/uvicorn app.main:app --reload
```

La documentación interactiva queda en `http://localhost:8000/docs`.

Con Docker (PostgreSQL + API):

```bash
docker compose up --build
```

## Pruebas

```bash
.venv/Scripts/python -m pytest -q
```

Las pruebas usan SQLite temporal y un certificado autofirmado. Para correrlas en PostgreSQL, defina `TEST_DATABASE_URL`
con una base vacía y desechable. Simulan la DIAN y verifican:

- el XML de factura, nota crédito (con y sin referencia) y nota débito contra los **XSD oficiales** de la DIAN
  (`tests/xsd`);
- el CUFE/CUDE contra los **ejemplos publicados en el anexo** (numerales 11.1.2, 11.1.4.1 y 11.1.4.3);
- la firma XAdES (manualmente y con `signxml`) y la firma WS-Security del sobre SOAP;
- el SoftwareSecurityCode, el QR, el ZIP, los consecutivos de archivo y el formato de errores;
- el AttachedDocument contra su XSD, su firma, que el documento embebido sea idéntico al firmado (y su firma siga
  siendo verificable) y el rechazo cuando la DIAN no validó el documento;
- el PDF: contenido, pie con CUFE en todas las páginas, PDF dentro del ZIP, valor en letras y formato de moneda;
- el sector salud: extensión `CustomTagGeneral` con los valores y atributos exactos, `PrepaidPayment`, periodo con
  hora, notas de línea, factura sin contrato, notas crédito y débito contra el XSD, y las reglas de las tablas;
- el logo: conversión y reducción, transparencia, rechazo de archivos inválidos, imágenes desproporcionadas en
  píxeles y formatos no soportados, logo presente o ausente en el PDF, y que no quede en el log de peticiones;
- el correo: envío a un servidor SMTP real local (destinatario, asunto, remitente, ZIP adjunto con XML y PDF, `to`/`cc`),
  la secuencia STARTTLS + login con verificación de certificado, el fallo del SMTP (502 y registro), el uso del SMTP
  del `.env` y el límite de 2 MB.

## Flujo de habilitación

1. `POST /ubl2.1/config/{nit}/{dv}` crea la empresa y devuelve `token` (solo se muestra una vez).
2. `PUT /ubl2.1/config/software` → `{"id": "...", "pin": "12345", "url": "..."}`.
3. `PUT /ubl2.1/config/certificate` → `{"certificate": "<.p12 en base64>", "password": "..."}`.
4. `PUT /ubl2.1/config/resolution` → numeración por tipo de documento (1 factura, 4 nota crédito, 5 nota débito).
   Para facturas se exigen `resolution`, `resolution_date`, `technical_key`, `date_from` y `date_to`.
5. Enviar el set de pruebas: `POST /ubl2.1/invoice/{testSetId}` (y `credit-note` / `debit-note`).
6. Consultar: `POST /ubl2.1/status/zip/{trackId}` o `POST /ubl2.1/status/document/{trackId}`.
7. Entregar al adquiriente: `POST /ubl2.1/attached-document/{cufe}` (ver abajo).
8. Producción: `PUT /ubl2.1/config/environment` con `type_environment_id = 1`, y registrar el software
   con la URL `https://vpfe.dian.gov.co/WcfDianCustomerServices.svc`.

### Contenedor para el adquiriente (AttachedDocument)

`POST /ubl2.1/attached-document/{cufe}` recibe el CUFE/CUDE de un documento enviado con este API y:

1. Obtiene el `ApplicationResponse` con el que la DIAN validó el documento: lo consulta con `GetStatus`, o lo toma
   del cuerpo `{"application_response": "<XML en base64>"}` si ya lo tiene. Si la DIAN no lo ha validado responde
   422 con el código y las reglas que fallaron (`errors.dian`, `errors.rules`).
2. Arma el contenedor: emisor y adquiriente tomados del documento firmado, el documento y el `ApplicationResponse`
   en `CDATA`, y `ResultOfVerification` con el código, fecha y hora de la validación.
3. Lo firma (XAdES, misma política) y lo guarda como `ad{NIT}{PPP}{AA}{consecutivo}.xml` en `storage/attached/`.

Responde `AttachedDocumentBase64`, `ZipBase64` (el único ZIP que se envía al correo de recepción del adquiriente),
`email_subject` (`NIT;Nombre;Número;Tipo de documento;Nombre comercial`), `file_name`, `pdf_file_name` y
`validation_code`. El ZIP incluye el PDF de la representación gráfica (con la fecha de validación DIAN); se puede
omitir con `{"include_pdf": false}`.

### Factura electrónica de venta en salud

Implementa los campos de la **Resolución 948 de 2026** del Ministerio de Salud (deroga la 2275 de 2023 y la 1884
de 2024) según su **Documento Técnico 2 v001 (15 de julio de 2026)** y las tablas de referencia de SISPRO. Se activa
agregando el bloque `health` al JSON de la factura o de la nota:

```json
"invoice_period": {"start_date": "2026-11-01", "start_time": "08:00:00",
                   "end_date": "2026-11-12", "end_time": "17:30:00"},
"health": {
  "operation_type": "SS-CUFE",
  "provider_code": "7600100001",
  "payment_modality": "04",
  "coverage": "16",
  "contract_number": "<CUCON de 64 caracteres>",
  "prepaid_payments": [
    {"concept": "01", "amount": "5000.00", "received_date": "2026-11-10"},
    {"concept": "02", "amount": "3000.00"}
  ]
}
```

| Campo | Contenido |
|---|---|
| `operation_type` | Solo facturas. `SS-CUFE`, `SS-CUDE`, `SS-POS`, `SS-SNum` (acreditan los recaudos: `PrepaidAmount` se resta del total) o `SS-Reporte`, `SS-SinAporte` (informativos). Las notas usan `customization_id` 20 / 30 |
| `provider_code` | Código de habilitación REPS (10 dígitos) o código IPSnoREPS del proveedor |
| `payment_modality` | Tabla `modalidadPago`: 01 por caso/paquete/canasta, 02 global prospectivo, 03 capitación, 04 evento |
| `coverage` | Tabla `coberturaPlan` (01–17), p. ej. 16 UPC contributivo, 17 UPC subsidiado, 04 SOAT, 15 particular |
| `contract_number` / `policy_number` | Uno de los dos (el contrato es el CUCON del SIIFA; la póliza, SOAT o plan voluntario) |
| `no_contract_reason` | Tabla `facturaSinContrato` (01–07); obligatorio cuando no hay contrato |
| `prepaid_payments` | Un `cac:PrepaidPayment` por concepto (`conceptoRecaudo`: 01 copago, 02 cuota moderadora, 03 pagos compartidos, 04 anticipo). Su suma debe ser igual a `pre_paid_amount` de los totales |

Además, `invoice_period` es obligatorio, y cada línea admite `notes` (p. ej. el detalle de un CUPS).

El API genera la extensión `CustomTagGeneral` (`Group schemeName="Sector Salud"`, `Collection schemeName="Usuario"`)
como segunda `UBLExtension`, entre la de la DIAN y la firma. Rechaza con 422 las combinaciones que las tablas oficiales
no permiten:
- modalidad o concepto de recaudo no admitido para la cobertura (columnas de la tabla `coberturaPlan`);
- contrato y póliza a la vez, o falta del motivo sin contrato;
- conceptos repetidos y totales que no cuadran con los recaudos;
- notas sin referencia (22 / 32) y `PrepaidPayment` en notas crédito (UBL no lo permite);
- emisor sin NIT.

Los textos de las tablas van tal como los publica SISPRO. **Revise los totales:** con `SS-CUFE`/`SS-CUDE`/`SS-POS`/
`SS-SNum`, `payable_amount` = total con impuestos − `pre_paid_amount`; con `SS-Reporte`/`SS-SinAporte` los recaudos
son informativos y no se restan.

Pendiente en salud:
- **RIPS y CUV:** la FEV en salud además debe transmitirse con el RIPS (JSON, Documento Técnico 1) al mecanismo único
  de validación del Ministerio para obtener el CUV; este API no genera el RIPS ni se conecta a ese mecanismo.
- **`SS-Recaudo`:** la factura al usuario por el pago moderador exige los grupos `Person` y de mandante, que el API
  no genera; por eso se rechaza con 422.
- **Facturas de compras directas y del PIC:** son facturas convencionales, sin `health`, con la nota
  `"CUCON:<código>"` en `notes`.

### Envío por correo al adquiriente

`POST /ubl2.1/attached-document/{cufe}/email` genera el contenedor y el ZIP como el endpoint anterior y lo envía:

- **Destinatario:** el correo de recepción del adquiriente informado en el documento (`Contact/ElectronicMail`).
  Se puede cambiar con `{"to": [...], "cc": [...]}`.
- **Asunto:** el del numeral 9.1 (`NIT;Nombre;Número;Tipo de documento;Nombre comercial`).
- **Adjunto:** un único ZIP con el AttachedDocument y el PDF (`include_pdf: false` lo omite). Si pesa más de 2 MB
  (límite del anexo) responde 422 sin enviar.
- **Servidor:** el SMTP de la empresa (`PUT /ubl2.1/config/email` con `host`, `port`, `security` = `starttls`, `ssl` o
  `none`, `username`, `password`, `from_address`, `from_name`; `DELETE` lo quita) o, si no tiene, el de las variables
  `SMTP_*` del `.env`. Sin ninguno responde 422. Se verifica el certificado TLS del servidor. Si no se configura
  `from_name`, el remitente se muestra con la razón social del emisor.
- Si el SMTP falla responde 502 con el error. Cada intento, enviado o fallido, queda en la tabla `email_logs`.
- Cada envío genera un contenedor nuevo (con su propio consecutivo `ad…`).

### Representación gráfica (PDF)

`GET /ubl2.1/document/{cufe}/pdf` devuelve el PDF (`application/pdf`) de un documento enviado con este API. Se
genera a partir del XML firmado guardado, que es el que tiene validez legal, y los catálogos solo se usan para mostrar
nombres en lugar de códigos.

- Diseño libre según el anexo (numeral 11.1.7); tamaño carta. Incluye emisor, adquiriente, autorización de numeración
  (facturas), forma y medio de pago, referencias y concepto de corrección (notas), detalle, impuestos, totales, valor en
  letras y observaciones.
- En **todas las páginas**: código QR de 3 cm (el anexo pide mínimo 2 cm) con la URL de consulta DIAN y el CUFE/CUDE,
  más el CUFE/CUDE en texto, fecha de firma y datos del software. Desde la segunda página se repite el número del
  documento y el encabezado de la tabla.
- En ambiente de pruebas muestra "AMBIENTE DE PRUEBAS - SIN VALIDEZ FISCAL".
- **Logo:** `PUT /ubl2.1/config/logo` con `{"logo": "<imagen en base64>"}` (PNG, JPEG, GIF o WebP, máximo 2 MB).
  Se valida, se reduce a 800 px de lado como máximo y se guarda como PNG en `storage/logos/{empresa}.png`
  (se conserva la transparencia). En el PDF va arriba a la izquierda, hasta 45 × 20 mm sin deformarse, y aplica al
  endpoint del PDF y al ZIP del contenedor. `DELETE /ubl2.1/config/logo` lo quita.
- Usa las fuentes estándar del PDF (Latin-1: todo el español). Caracteres fuera de ese rango, como emojis, se
  reemplazan por `?`.

Todas las rutas excepto la 1 requieren `Authorization: Bearer <token>`.

Los cuerpos JSON parten de los del proyecto PHP (`customer`, `payment_form`, `allowance_charges`, `tax_totals`,
`legal_monetary_totals` / `requested_monetary_totals`, `invoice_lines` / `credit_note_lines` / `debit_note_lines`,
`billing_reference`), con los cambios del anexo 1.9 descritos abajo. Ver ejemplos en `tests/test_flow.py`.

## Nómina electrónica

Sigue el anexo técnico 1.0 del Documento Soporte de Pago de Nómina Electrónica (Resolución 000013 de 2021, compilado
como anexo T.5.4 de la Resolución 000227 de 2025). El API recibe la nómina **ya liquidada**: no calcula salarios,
aportes ni retenciones. El código está en `app/payroll/` y hay ejemplos de JSON en `ejemplos/nomina/`.

Si la base de datos ya existía, ejecute `python -m app.seed` para crear las tablas y los catálogos nuevos.

1. `PUT /ubl2.1/config/payroll-software` → `{"id": "...", "pin": "12345", "type_environment_id": 2}`. La DIAN habilita
   la nómina aparte de la factura, así que tiene su propio software y ambiente (1 producción, 2 pruebas). Usa el mismo
   certificado de la empresa.
2. Set de pruebas: `POST /ubl2.1/payroll/{testSetId}` y `POST /ubl2.1/payroll-adjust-note/{testSetId}`. El resultado se
   consulta con `POST /ubl2.1/status/zip/{ZipKey}`.
3. Producción: `PUT /ubl2.1/config/payroll-software` con `type_environment_id = 1`, y luego `POST /ubl2.1/payroll`. La
   DIAN valida en la misma llamada: `is_valid` dice si aceptó el documento y `ResponseDian` trae los rechazos.
4. Corregir o anular: `POST /ubl2.1/payroll-adjust-note` con `type_note` 1 (reemplazar, lleva la nómina completa) o 2
   (eliminar, solo la referencia), y en `predecessor` el número, el CUNE y la fecha del documento que se ajusta.
5. PDF: `GET /ubl2.1/document/{cune}/pdf`.

### Simulador local de la DIAN

Para desarrollar sin certificado válido ni habilitación, `tools/simulador_dian.py` responde como el web service de la
DIAN para nómina. Se inicia en otra terminal, junto al API:

```bash
.venv/Scripts/uvicorn tools.simulador_dian:app --port 9000
```

Se activa por empresa con `PUT /ubl2.1/config/payroll-software`, enviando además
`"url": "http://localhost:9000/WcfDianCustomerServices.svc"`. **Para volver a la DIAN, envíe la misma petición sin
`url`.** Comprueba el XSD, la firma y los envíos repetidos, y rechaza lo que lleve la nota `SIMULAR RECHAZO`; no
reproduce las demás reglas de la DIAN. Sus respuestas llevan la marca `[SIMULADOR]`.

### Particularidades del JSON

- **Numeración:** la define el empleador con `prefix` y `consecutive`; no necesita resolución de la DIAN.
- **Campos desconocidos:** se rechazan con 422, para que un concepto mal escrito no se omita en silencio.
- **Totales:** `accrued_total` y `deductions_total` deben coincidir con la suma de los conceptos (tolerancia de 2 pesos).
- **Recargos** (`HEDs`, `HENs`, `HRNs`, `HEDDFs`, `HRDDFs`, `HENDFs`, `HRNDFs`): `percentage` es el porcentaje, no un
  código. Si no se envía, se usa el de la tabla 5.5.5 del anexo. Esa tabla no recoge los recargos dominicales de la Ley
  2466 de 2025: se puede enviar otro porcentaje, pero falta confirmar en habilitación que la DIAN lo acepte.
- **`worked_time`:** es opcional; se calcula desde el ingreso con años de 360 días y meses de 30.
- **Salud y pensión:** son obligatorias, en `0.00` si no aplican (pensionados, aprendices).
- **Documento del trabajador:** solo dígitos (lo exige el XSD), y de los tipos de la tabla 5.2.1, que no incluye el PPT.
- **Segundo apellido:** si el trabajador no tiene, el atributo va vacío.
- **Valores negativos:** la DIAN no los admite, así que las deducciones no pueden superar los devengados.

El hash que el anexo imprime como ejemplo de CUNE (numeral 8.1.1.3) no corresponde a sus propios datos. La fórmula se
comprobó con el vector de prueba de [facho](https://github.com/bit4bit/facho), que parte de los mismos valores.

## Anexo técnico 1.9

### Cambios en el XML respecto al proyecto PHP (anexo de 2019)

| Elemento | Antes | Ahora (anexo 1.9) |
|---|---|---|
| Namespace `sts` | `http://www.dian.gov.co/contratos/facturaelectronica/v1/Structures` | `dian:gov:co:facturaelectronica:Structures-2-1` (el del XSD oficial) |
| `cbc:ProfileID` | `DIAN 2.1` | `DIAN 2.1: Factura Electrónica de Venta` / `…Nota Crédito de…` / `…Nota Débito de…` (FAD03, CAD03, DAD03) |
| `sts:QRCode` | texto fijo `QRCode` | URL de consulta DIAN + CUFE/CUDE, según el ambiente (FAB36, numeral 11.1.7.1) |
| `cbc:TaxLevelCode` | `listName` = régimen, una sola obligación del catálogo viejo | responsabilidades de la tabla 13.2.6.1 separadas por `;` (p. ej. `O-13;O-15`), sin `listName` |
| `PartyTaxScheme/TaxScheme` | tributos de producto | tabla 13.2.6.2: `01` IVA, `04` INC, `ZA` IVA e INC, `ZZ` No aplica |
| `CustomizationID` notas | tipo de operación de la empresa | `20`/`22` en nota crédito, `30`/`32` en nota débito |
| `cac:DiscrepancyResponse` | no se generaba | concepto de corrección con la descripción exacta de las tablas 13.2.4 / 13.2.5 |
| Notas sin referencia | no soportadas | `22` / `32`: sin `BillingReference` y con `cac:InvoicePeriod` obligatorio |
| `TaxSubtotal/TaxableAmount` | se omitía en tributos de valor fijo | siempre se informa; en valor fijo es el número de unidades (FAS05) |
| `cac:PaymentTerms`, `cbc:PaymentID` | se enviaban | se eliminan (no están en el anexo); `PaymentDueDate` obligatorio a crédito |
| `StandardItemIdentification` | `schemeName="EAN13"` fijo | nombre del estándar (tabla 13.3.5); con `999` sin `schemeAgencyID` |
| `AllowanceChargeReasonCode` | solo descuentos | descuentos y recargos a nivel de documento (tabla 13.3.8) |
| Nuevos opcionales | — | `cbc:DueDate`, `cbc:Note` (lista `notes`), `cac:InvoicePeriod` |

### Catálogos actualizados (`python -m app.seed` inserta lo nuevo y actualiza nombres)

- Tipos de operación (13.1.5.1): 09 AIU, 10 Estándar, 11 Mandatos, 12 Transporte, 14 Notarios, 15/16 Compra/Venta
  divisas. Se eliminaron los códigos 01–08 del 2019.
- Responsabilidades fiscales (13.2.6.1): solo `O-13`, `O-15`, `O-23`, `O-47`, `R-99-PN` (antes 111 códigos).
- Tributos (13.2.2): se agregan 08 IC Porcentual, 30 IC Datos, 32 ICL, 33 INPP, 34 IBUA, 35 ICUI, 36 ADV.
- Documentos de identificación: se agregan 10 (nacido vivo), 47 (PEP) y 48 (PPT).
- Descuentos y recargos (13.3.8): 00, 01, 02 y 03.
- Medios de pago: se agregan 71 Bonos y 72 Vales, sale el 8. Unidades: se agregan MG y MHZ.
- Municipios: se agregan 27086 Belén de Bajirá y 27493 Nuevo Belén de Bajirá (tabla actualizada en 2026).
- Nuevo catálogo `party_tax_schemes` (13.2.6.2).

### Cambios en el API (rompen compatibilidad con clientes del PHP)

| Dónde | Antes | Ahora |
|---|---|---|
| Empresa y `customer` | `tax_id` | `party_tax_scheme_id` (1=01 IVA, 2=04 INC, 3=ZA, 4=ZZ). Por defecto: empresa 1, cliente 4 |
| Empresa y `customer` | `type_liability_id` | `type_liability_ids`: lista (1=O-13, 2=O-15, 3=O-23, 4=O-47, 5=R-99-PN). Obligatoria en la empresa; cliente por defecto `[5]` |
| Empresa y `customer` | `type_regime_id` obligatorio | opcional e ignorado (ya no va en el XML) |
| `customer` | `merchant_registration` obligatorio | opcional |
| `tax_totals` | `taxable_amount` opcional en bolsas | obligatorio siempre; un tributo es de valor fijo si trae `per_unit_amount` |
| Notas crédito/débito | — | `discrepancy_response_code` (obligatorio), `customization_id` (20/22, 30/32), `invoice_period` |
| Notas crédito/débito | `billing_reference` obligatorio | obligatorio solo con 20/30; prohibido con 22/32 |
| Factura | — | `due_date` y `notes` opcionales |

Si un cliente envía `tax_id` o `type_liability_id` recibe un 422 que indica el campo nuevo, en lugar de que el valor
se ignore en silencio.

Consumidor final: `identification_number` `222222222222`, `type_document_identification_id` 3 (cédula, código 13)
y `name` "consumidor final"; los valores por defecto del cliente ya son `R-99-PN` y tributo `ZZ`.

## Diferencias con el proyecto PHP

Además de lo del anexo 1.9, cambios intencionales:

- La respuesta incluye además `cufe`, `xml_file_name` y `zip_file_name`.
- `ZipBase64Bytes` se conserva igual que en el PHP: el ZIP viene **codificado dos veces** en base64.
- Las líneas de notas crédito/débito se numeran 1, 2, 3… (el PHP ponía `1` en todas).
- La verificación TLS hacia la DIAN está activa (`DIAN_VERIFY_SSL`); el PHP la desactivaba.
- El log de peticiones (tabla `logs`) oculta los campos `certificate`, `password`, `pin`, `technical_key`, `logo` y
  `account_number`. Para ocultarlos también en registros guardados por una versión anterior: `python -m app.logs`.
- La respuesta de configuración de certificado ya no devuelve la contraseña.
- El consecutivo de nombres de archivo se bloquea con `SELECT ... FOR UPDATE` (PostgreSQL) para envíos concurrentes.

## Pendientes antes de producción

- La nómina electrónica se validó contra los XSD oficiales y con la DIAN simulada; falta el set de pruebas real.
- **Probar en habilitación.** El XML valida contra los XSD oficiales, pero las reglas de negocio de la DIAN
  (schematron XSLT 3 de la caja de herramientas) no se ejecutan en las pruebas: el set de pruebas de habilitación
  es la validación definitiva.
- No se generan las extensiones sectoriales ni los casos especiales del anexo: salud, transporte de carga, control
  cambiario, AIU, mandatos, exportación (`InvoiceTypeCode` 02), contingencia (03/04), retenciones
  (`WithholdingTaxTotal`), anticipos (`PrepaidPayment`), la nota de ajuste a factura aceptada (`CustomizationID` 24),
  ni `ApplicationResponse` propios (eventos RADIAN).
- El envío de correo es sincrónico (la petición espera al SMTP, máximo `SMTP_TIMEOUT_SECONDS`) y no se reintenta
  solo; para volúmenes altos conviene una cola de envíos.
- La contraseña del SMTP de cada empresa se guarda en texto plano, igual que la del certificado.
- Desde el anexo 1.8 los anticipos son informativos: `PayableAmount` no debe descontarlos.
- El XSD oficial de la DIAN enumera tipos de documento en `ProviderID/@schemeID`, pero el anexo exige allí el DV;
  se sigue el anexo (los XML de ejemplo de la DIAN tienen la misma diferencia).
- En una base ya poblada con los catálogos de 2019, `python -m app.seed` informa los ids que ya no existen en el
  catálogo vigente (p. ej. responsabilidades viejas); revise las empresas que los usen.
- `POST /ubl2.1/config/{nit}/{dv}` no requiere autenticación (igual que el original): cualquiera puede crear
  empresas. Protéjalo (red interna, API key de administración) antes de exponerlo.
- La contraseña del certificado se guarda en texto plano en la base de datos, como en el original.
- No hay migraciones (Alembic); las tablas se crean con `python -m app.seed` / al iniciar la app.

## Licencia

Derivado de soenac/api-dian y stenfrank/ubl21dian, ambos publicados bajo LGPL-3.0.
