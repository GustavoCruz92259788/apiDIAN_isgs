# Ejemplo: factura y nota crédito del sector salud con sus AttachedDocument

Generados con el API en un mismo flujo (configuración, emisión, firma y contenedor) el 2026-11-13, como lo haría una
misma empresa en producción: por eso los contenedores van numerados `ad…01` (factura) y `ad…02` (nota crédito).

| Archivo | Contenido |
|---|---|
| `factura_salud_request.json` | JSON enviado a `POST /ubl2.1/invoice` |
| `fv09009990010002600000001.xml` | Factura SETP990000201 firmada (`SS-CUFE`, extensión del sector salud, copago y cuota moderadora) |
| `ad09009990010002600000001.xml` / `.zip` | AttachedDocument de la factura y el ZIP para el adquiriente (con el PDF) |
| `SETP990000201.pdf` | Representación gráfica de la factura |
| `nota_credito_salud_request.json` | JSON enviado a `POST /ubl2.1/credit-note` |
| `nc09009990010002600000001.xml` | Nota crédito NC1 firmada (tipo 20, concepto 3 "Rebaja o descuento parcial o total", referencia el CUFE de SETP990000201, extensión del sector salud) |
| `ad09009990010002600000002.xml` / `.zip` | AttachedDocument de la nota crédito y el ZIP para el adquiriente (con el PDF) |
| `NC1.pdf` | Representación gráfica de la nota crédito |

Caso de la nota: la EPS glosa una de las dos consultas de la factura y la IPS acepta la glosa ($50.000).

**Son pruebas, no documentos con validez fiscal:**

- Emisor (IPS DEMOSTRACION SAS, NIT 900999001), adquiriente (EPS DEMOSTRACION SA), código de prestador y contrato son
  ficticios.
- El certificado de firma es autofirmado por una "Entidad Certificadora de PRUEBA", no por una entidad acreditada
  ante la ONAC.
- Los `ApplicationResponse` dentro de los contenedores son **simulados**: los devolvió una DIAN de prueba y llevan la
  nota "RESPUESTA SIMULADA PARA PRUEBAS - NO FUE EMITIDA POR LA DIAN". En operación real ese XML lo firma la DIAN y
  llega en `GetStatus`.
- Ambiente de habilitación (ProfileExecutionID 2).

Verificado para los dos contenedores: el contenedor y el documento embebido validan contra los XSD oficiales de la
caja de herramientas DIAN; las firmas XAdES verifican (también con `signxml`); el documento embebido es idéntico byte a
byte al firmado; el CUFE y el CUDE recalculados coinciden; la nota referencia el CUFE real de la factura.
