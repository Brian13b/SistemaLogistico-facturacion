# Sistema Logístico · Facturación electrónica

Emisión de comprobantes contra los servicios web de **ARCA** (ex AFIP) y seguimiento de su cobro.

Parte de [Sistema Logístico](https://github.com/Brian13b/SistemaLogistico), una plataforma de gestión de flotas basada en microservicios.

## Funcionalidades

- Facturas A, B y C con CAE (WSAA y WSFEv1)
- Vinculación con viaje y cliente; un viaje no se factura dos veces
- Protección ante duplicados y recuperación de emisiones con resultado incierto
- PDF con los datos del emisor y del receptor
- Vencimientos y registro de cobros, reflejados en Finanzas

Todavía no incluye notas de crédito o débito, pagos parciales ni envío por correo.

## Tecnologías

Python · FastAPI · Zeep · SQLAlchemy · PostgreSQL · ReportLab

## Configuración

| Variable | Descripción |
| :--- | :--- |
| `DATABASE_URL` | Conexión a PostgreSQL |
| `JWT_SECRET_KEY` | Clave compartida entre los servicios |
| `AFIP_CUIT` | CUIT del emisor |
| `AFIP_CERT_PATH`, `AFIP_KEY_PATH` | Certificado y clave privada |
| `AFIP_TESTING` | `True` usa homologación, sin validez fiscal |
| `GESTION_SERVICE_URL` | Servicio de gestión, para registrar los cobros |

La razón social, el domicilio, Ingresos Brutos y el inicio de actividades se cargan desde la aplicación, en **Facturación → Datos de mi empresa**.

> El certificado y la clave privada nunca deben subirse al repositorio.

## Ejecución local

El entorno completo se levanta desde [devops](https://github.com/Brian13b/SistemaLogistico-devops). Los cambios de esquema están en `migrations/`.

---

## Autor

**Brian Battauz** · [GitHub](https://github.com/Brian13b)

Un desarrollo de **GB Soluciones Digitales** · Instagram: [@gbsolucionesdigitales](https://www.instagram.com/gbsolucionesdigitales)
