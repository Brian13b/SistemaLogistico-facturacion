import requests
from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy.orm import Session
from typing import List, Optional
import json
from datetime import datetime
from fastapi.responses import FileResponse, Response
import base64
import binascii
from decimal import Decimal
from src.utils.pdf_generator import FacturaPDF 

from src.database.database import get_db
from src.database.models import Factura, Emision, Emisor, FacturaExterna
from src.auth import solo_admin
from src.core.errors import ComprobanteRechazado, ResultadoIncierto
from sqlalchemy.exc import IntegrityError
import threading
from src.schemas.factura import (
    FacturaRequestSchema,
    FacturaResponseSchema,
    FacturaListSchema,
    FacturaConsultaSchema,
    CobroSchema,
    EmisorSchema,
    ParametroAFIPSchema,
    ArchivoSchema,
    FacturaExternaSchema
)
from src.core.client import AfipClient
from src.core.models import InvoiceRequest, VatDetail, TributeDetail
from src.config import Config
from src.utils.logger import setup_logger

logger = setup_logger(__name__)

router = APIRouter(prefix="/api/facturas", tags=["facturas"], dependencies=[Depends(solo_admin)])

def get_afip_client():
    """Obtiene una instancia del cliente AFIP"""
    afip_config = Config.AFIP_CONFIG
    return AfipClient(
        cuit=afip_config["cuit"],
        cert_path=afip_config["cert_path"],
        key_path=afip_config["key_path"],
        testing=afip_config["testing"]
    )


# Un solo comprobante a la vez: dos pedidos simultáneos pedirían el mismo número
_candado = threading.Lock()
VIGENTES = ("PENDIENTE", "INCIERTA", "APROBADA")


def _a_solicitud(f: FacturaRequestSchema) -> InvoiceRequest:
    vat = [VatDetail(Id=v.id, BaseImp=v.base_imp, Importe=v.importe) for v in f.vat_details] if f.vat_details else None
    trib = [TributeDetail(Id=x.id, Desc=x.desc, BaseImp=x.base_imp, Alic=x.alic, Importe=x.importe) for x in f.tributes_details] if f.tributes_details else None
    return InvoiceRequest(
        sales_point=f.sales_point, voucher_type=f.voucher_type, concept=f.concept, doc_type=f.doc_type,
        doc_number=f.doc_number, total_amount=f.total_amount, net_amount=f.net_amount, vat_amount=f.vat_amount,
        non_taxable_amount=f.non_taxable_amount, exempt_amount=f.exempt_amount, tributes_amount=f.tributes_amount,
        service_start_date=f.service_start_date, service_end_date=f.service_end_date,
        payment_due_date=f.payment_due_date, currency=f.currency, currency_rate=f.currency_rate,
        vat_details=vat, tributes_details=trib,
        condicion_iva_receptor_id=f.condicion_iva_receptor_id, can_mis_mon_ext=f.can_mis_mon_ext)


def _registrar_factura(db: Session, emision: Emision) -> Factura:
    """Crea la factura a partir de una emisión ya autorizada por ARCA."""
    f = FacturaRequestSchema.model_validate_json(emision.solicitud)
    iva = json.dumps([{"id": v.id, "base_imp": float(v.base_imp), "importe": float(v.importe)} for v in f.vat_details]) if f.vat_details else None
    trib = json.dumps([{"id": x.id, "desc": x.desc, "base_imp": float(x.base_imp), "alic": float(x.alic), "importe": float(x.importe)} for x in f.tributes_details]) if f.tributes_details else None
    factura = Factura(
        tipo_cbte=f.voucher_type, punto_vta=f.sales_point, numero=emision.numero, fecha_cbte=emision.fecha_cbte,
        concepto=f.concept, tipo_doc=f.doc_type, nro_doc=f.doc_number, cantidad=f.cantidad,
        unidad_medida=f.unidad_medida, precio_unitario=f.precio_unitario, alicuota_iva=f.alicuota_iva,
        imp_total=f.total_amount, imp_neto=f.net_amount, imp_iva=f.vat_amount, imp_trib=f.tributes_amount,
        imp_op_ex=f.exempt_amount, imp_tot_conc=f.non_taxable_amount, cae=emision.cae,
        fecha_vto_cae=emision.fecha_vto_cae, estado="A", observaciones=emision.observaciones,
        viaje_id=f.viaje_id, cliente_id=f.cliente_id,
        receptor_razon_social=f.receptor_razon_social, receptor_domicilio=f.receptor_domicilio,
        condicion_venta=f.condicion_venta,
        # Las fechas de servicio solo existen para conceptos 2 y 3; ARCA usa la de emisión si faltan
        fecha_serv_desde=(f.service_start_date or emision.fecha_cbte) if f.concept in (2, 3) else None,
        fecha_serv_hasta=(f.service_end_date or emision.fecha_cbte) if f.concept in (2, 3) else None,
        fecha_vto_pago=(f.payment_due_date or emision.fecha_cbte) if f.concept in (2, 3) else f.payment_due_date,
        detalles_iva=iva, detalles_tributos=trib, moneda=f.currency,
        moneda_cotiz=f.currency_rate, condicion_iva_receptor_id=f.condicion_iva_receptor_id,
        can_mis_mon_ext=f.can_mis_mon_ext, descripcion=f.description, pdf_generado=False)
    db.add(factura)
    db.flush()
    emision.estado, emision.factura_id = "REGISTRADA", factura.id
    db.commit()
    db.refresh(factura)
    return factura


@router.post("/emitir", response_model=FacturaResponseSchema, status_code=status.HTTP_201_CREATED)
def emitir_factura(factura_data: FacturaRequestSchema, db: Session = Depends(get_db), afip_client: AfipClient = Depends(get_afip_client)):
    viaje = factura_data.viaje_id
    clave = f"viaje:{viaje}" if viaje else None

    # 99 = consumidor final sin identificar; en el resto el comprobante debe nombrar al receptor
    if factura_data.doc_type != 99 and not (
            (factura_data.receptor_razon_social or "").strip() and (factura_data.receptor_domicilio or "").strip()):
        raise HTTPException(status_code=422, detail="Faltan la razón social y el domicilio del cliente")

    with _candado:
        if viaje and db.query(Factura).filter(Factura.viaje_id == viaje, Factura.estado == "A").first():
            raise HTTPException(status_code=409, detail=f"El viaje {viaje} ya está facturado")
        sin_resolver = db.query(Emision).filter(Emision.estado.in_(("INCIERTA", "APROBADA")))
        if sin_resolver.first():
            raise HTTPException(status_code=409, detail="Hay una emisión sin resolver. Recuperala (GET /api/facturas/emisiones/pendientes) antes de emitir otra.")

        emision = Emision(clave=clave, estado="PENDIENTE", solicitud=factura_data.model_dump_json())
        db.add(emision)
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            raise HTTPException(status_code=409, detail=f"Ya hay una emisión en curso para el viaje {viaje}")

        try:
            respuesta = afip_client.create_invoice(_a_solicitud(factura_data))
        except ResultadoIncierto as e:
            emision.estado, emision.numero = "INCIERTA", e.numero
            db.commit()
            logger.error(f"Emisión {emision.id} incierta: {e}")
            raise HTTPException(status_code=504, detail=f"ARCA no respondió. El comprobante puede haberse emitido: recuperá la emisión {emision.id} antes de reintentar.")
        except Exception as e:
            # Rechazo de ARCA o fallo antes de enviar: no existe comprobante, se puede reintentar
            emision.estado, emision.clave, emision.observaciones = "RECHAZADA", None, str(e)[:1000]
            db.commit()
            logger.error(f"Emisión {emision.id} no autorizada: {e}")
            codigo = 400 if isinstance(e, ComprobanteRechazado) else 502
            raise HTTPException(status_code=codigo, detail=f"No se emitió la factura: {e}")

        # Primero se asegura el CAE; después se registra la factura
        emision.estado, emision.numero, emision.cae = "APROBADA", respuesta.voucher_number, respuesta.cae
        emision.fecha_vto_cae, emision.fecha_cbte = respuesta.cae_expiration, respuesta.voucher_date
        emision.observaciones = json.dumps(respuesta.observations) if respuesta.observations else None
        logger.info(f"CAE {respuesta.cae} otorgado (emisión {emision.id}, comprobante {respuesta.voucher_number})")
        db.commit()

        try:
            return _registrar_factura(db, emision)
        except Exception as e:
            db.rollback()
            logger.error(f"CAE {respuesta.cae} otorgado pero no registrado: {e}")
            raise HTTPException(status_code=500, detail=f"ARCA autorizó el comprobante (CAE {respuesta.cae}) pero no se pudo registrar. Recuperá la emisión {emision.id}; no vuelvas a emitir.")


@router.get("/emisor", response_model=Optional[EmisorSchema])
def obtener_emisor(db: Session = Depends(get_db)):
    return db.get(Emisor, 1)


@router.put("/emisor", response_model=EmisorSchema)
def guardar_emisor(datos: EmisorSchema, db: Session = Depends(get_db)):
    try:
        datetime.strptime(datos.inicio_actividades, "%d/%m/%Y")
    except ValueError:
        raise HTTPException(status_code=422, detail="La fecha de inicio de actividades no existe")
    emisor = db.get(Emisor, 1) or Emisor(id=1)
    for campo, valor in datos.model_dump().items():
        setattr(emisor, campo, valor)
    db.add(emisor)
    db.commit()
    db.refresh(emisor)
    return emisor


@router.get("/viajes-facturados", response_model=List[int])
def viajes_facturados(db: Session = Depends(get_db)):
    """Viajes que no se pueden volver a facturar: con factura vigente o con una emisión en curso."""
    ids = {v for (v,) in db.query(Factura.viaje_id).filter(Factura.viaje_id.isnot(None), Factura.estado == "A")}
    for (clave,) in db.query(Emision.clave).filter(Emision.estado.in_(VIGENTES), Emision.clave.like("viaje:%")):
        ids.add(int(clave.split(":", 1)[1]))
    return sorted(ids)


def _leer_pdf(contenido_base64: str) -> bytes:
    try:
        contenido = base64.b64decode(contenido_base64, validate=True)
    except binascii.Error:
        raise HTTPException(status_code=422, detail="El archivo no llegó completo")
    if not contenido.startswith(b"%PDF"):
        raise HTTPException(status_code=422, detail="El archivo tiene que ser un PDF")
    return contenido


def _marcar_externas(db: Session, facturas: list) -> list:
    """Completa los campos externa y tiene_archivo de cada factura."""
    filas = db.query(FacturaExterna.factura_id, FacturaExterna.archivo_nombre).filter(
        FacturaExterna.factura_id.in_([f.id for f in facturas])).all()
    externas = dict(filas)
    for f in facturas:
        f.externa = f.id in externas
        f.tiene_archivo = bool(externas.get(f.id))
    return facturas


@router.post("/externa", response_model=FacturaListSchema, status_code=status.HTTP_201_CREATED)
def cargar_factura_externa(datos: FacturaExternaSchema, db: Session = Depends(get_db)):
    """Registra una factura emitida por fuera y marca el viaje como facturado. No habla con ARCA."""
    if datos.fecha > datetime.now().date():
        raise HTTPException(status_code=422, detail="La fecha de la factura no puede ser futura")
    contenido = _leer_pdf(datos.archivo_base64) if datos.archivo_base64 else None
    # La factura C no discrimina IVA; en A y B se asume la alícuota general
    neto = datos.total if datos.tipo_cbte == 11 else (datos.total / Decimal("1.21")).quantize(Decimal("0.01"))
    fecha = datos.fecha.strftime("%Y%m%d")

    with _candado:
        if datos.viaje_id in viajes_facturados(db):
            raise HTTPException(status_code=409, detail="Ese viaje ya está facturado")
        if db.query(Factura).filter(Factura.tipo_cbte == datos.tipo_cbte, Factura.punto_vta == datos.punto_vta, Factura.numero == datos.numero).first():
            raise HTTPException(status_code=409, detail="Ya hay una factura con ese tipo y número")
        if db.query(Factura).filter(Factura.cae == datos.cae).first():
            raise HTTPException(status_code=409, detail="Ya hay una factura con ese CAE")

        factura = Factura(
            tipo_cbte=datos.tipo_cbte, punto_vta=datos.punto_vta, numero=datos.numero, fecha_cbte=fecha,
            concepto=2, tipo_doc=datos.doc_tipo, nro_doc=datos.doc_numero,
            condicion_iva_receptor_id=datos.condicion_iva_receptor_id,
            cantidad=1, unidad_medida="Viaje", precio_unitario=float(neto),
            alicuota_iva=0 if datos.tipo_cbte == 11 else 21,
            imp_total=datos.total, imp_neto=neto, imp_iva=datos.total - neto,
            cae=datos.cae, fecha_vto_cae=datos.fecha_vto_cae.strftime("%Y%m%d") if datos.fecha_vto_cae else "",
            estado="A", descripcion=datos.descripcion, viaje_id=datos.viaje_id, cliente_id=datos.cliente_id,
            receptor_razon_social=datos.receptor_razon_social, receptor_domicilio=datos.receptor_domicilio,
            fecha_vto_pago=(datos.fecha_vto_pago or datos.fecha).strftime("%Y%m%d"))
        db.add(factura)
        db.flush()
        db.add(FacturaExterna(factura_id=factura.id, archivo=contenido,
                              archivo_nombre=(datos.archivo_nombre or "factura.pdf") if contenido else None))
        db.commit()
    db.refresh(factura)
    return _marcar_externas(db, [factura])[0]


@router.put("/{factura_id}/archivo", response_model=FacturaListSchema)
def adjuntar_archivo(factura_id: int, datos: ArchivoSchema, db: Session = Depends(get_db)):
    factura = _factura_o_404(db, factura_id)
    externa = db.get(FacturaExterna, factura_id)
    if not externa:
        raise HTTPException(status_code=409, detail="Solo se puede adjuntar archivo a facturas cargadas a mano")
    externa.archivo, externa.archivo_nombre = _leer_pdf(datos.archivo_base64), datos.archivo_nombre
    db.commit()
    return _marcar_externas(db, [factura])[0]


@router.delete("/externa/{factura_id}", status_code=status.HTTP_204_NO_CONTENT)
def borrar_factura_externa(factura_id: int, db: Session = Depends(get_db)):
    """Deshace una carga manual equivocada. Las emitidas por el sistema no se borran."""
    factura = _factura_o_404(db, factura_id)
    externa = db.get(FacturaExterna, factura_id)
    if not externa:
        raise HTTPException(status_code=409, detail="Esta factura la emitió el sistema: no se puede borrar")
    if factura.fecha_pago:
        raise HTTPException(status_code=409, detail="Primero anulá el cobro")
    db.delete(externa)
    db.flush()
    db.delete(factura)
    db.commit()


@router.get("/emisiones/pendientes")
def emisiones_pendientes(db: Session = Depends(get_db)):
    filas = db.query(Emision).filter(Emision.estado.in_(VIGENTES)).order_by(Emision.id).all()
    return [{"id": e.id, "estado": e.estado, "numero": e.numero, "cae": e.cae, "clave": e.clave, "fecha": e.fecha_creacion} for e in filas]


@router.post("/emisiones/{emision_id}/recuperar")
def recuperar_emision(emision_id: int, db: Session = Depends(get_db), afip_client: AfipClient = Depends(get_afip_client)):
    """Completa o descarta una emisión que quedó a medias, consultando a ARCA si hace falta."""
    with _candado:
        emision = db.get(Emision, emision_id)
        if not emision or emision.estado not in VIGENTES:
            raise HTTPException(status_code=404, detail="No hay una emisión pendiente con ese ID")

        if emision.estado != "APROBADA":
            f = FacturaRequestSchema.model_validate_json(emision.solicitud)
            try:
                numero = emision.numero or afip_client.get_last_invoice_number(f.sales_point, f.voucher_type)
                ultimo = afip_client.get_last_invoice_number(f.sales_point, f.voucher_type)
                hallado = afip_client.check_invoice(f.sales_point, f.voucher_type, numero) if numero and numero <= ultimo else None
            except Exception as e:
                raise HTTPException(status_code=502, detail=f"No se pudo consultar a ARCA: {e}")

            coincide = hallado is not None and int(hallado.DocNro) == int(f.doc_number) and abs(float(hallado.ImpTotal) - float(f.total_amount)) < 0.01
            registrada = coincide and db.query(Factura).filter(Factura.cae == hallado.CodAutorizacion).first()
            if not coincide or registrada:
                emision.estado, emision.clave = "RECHAZADA", None
                db.commit()
                return {"estado": "RECHAZADA", "detalle": "ARCA no tiene ese comprobante. Se puede volver a emitir."}
            emision.numero, emision.cae = numero, hallado.CodAutorizacion
            emision.fecha_vto_cae, emision.fecha_cbte = hallado.FchVto, hallado.CbteFch
            emision.estado = "APROBADA"
            db.commit()

        factura = _registrar_factura(db, emision)
        return {"estado": "REGISTRADA", "factura_id": factura.id, "cae": factura.cae}


@router.get("/", response_model=List[FacturaListSchema])
async def listar_facturas(skip: int = 0, limit: int = 50, viaje_id: Optional[int] = None, db: Session = Depends(get_db)):
    try:
        query = db.query(Factura)
        
        if viaje_id:
            query = query.filter(Factura.viaje_id == viaje_id)
        
        facturas = query.order_by(Factura.fecha_creacion.desc()).offset(skip).limit(limit).all()
        return _marcar_externas(db, facturas)
        
    except Exception as e:
        logger.error(f"Error al listar facturas: {str(e)}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Error al listar facturas: {str(e)}"
        )


@router.get("/{factura_id}", response_model=FacturaResponseSchema)
async def obtener_factura(factura_id: int, db: Session = Depends(get_db)):
    try:
        factura = db.query(Factura).filter(Factura.id == factura_id).first()
        
        if not factura:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Factura no encontrada"
            )
        
        return factura
        
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error al obtener factura: {str(e)}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Error al obtener factura: {str(e)}"
        )


@router.post("/consultar", response_model=dict)
async def consultar_factura_afip(consulta: FacturaConsultaSchema, afip_client: AfipClient = Depends(get_afip_client)):
    try:
        result = afip_client.check_invoice(
            consulta.punto_vta,
            consulta.tipo_cbte,
            consulta.numero
        )
        
        return {
            "success": True,
            "data": {
                "tipo_cbte": result.CbteTipo,
                "punto_vta": result.PtoVta,
                "numero": result.CbteDesde,
                "fecha_cbte": result.CbteFch,
                "cae": result.CodAutorizacion,
                "fecha_vto_cae": result.FchVto,
                "resultado": result.Resultado,
                "imp_total": result.ImpTotal,
                "imp_neto": result.ImpNeto,
                "imp_iva": result.ImpIVA,
            }
        }
        
    except Exception as e:
        logger.error(f"Error al consultar factura en AFIP: {str(e)}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Error al consultar factura: {str(e)}"
        )


@router.get("/parametros/tipos-comprobante", response_model=List[ParametroAFIPSchema])
async def obtener_tipos_comprobante(afip_client: AfipClient = Depends(get_afip_client)):
    try:
        tipos = afip_client.get_invoice_types()
        return [
            ParametroAFIPSchema(
                tipo="tipo_comprobante",
                codigo=str(tipo.Id),
                descripcion=tipo.Desc,
                datos_adicionales={"fecha_desde": str(tipo.FchDesde) if hasattr(tipo, 'FchDesde') else None}
            )
            for tipo in tipos
        ]
        
    except Exception as e:
        logger.error(f"Error al obtener tipos de comprobante: {str(e)}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Error al obtener tipos de comprobante: {str(e)}"
        )


@router.get("/parametros/puntos-venta", response_model=List[ParametroAFIPSchema])
async def obtener_puntos_venta(afip_client: AfipClient = Depends(get_afip_client)):
    try:
        puntos = afip_client.wsfe.get_sales_points()
        return [
            ParametroAFIPSchema(
                tipo="punto_venta",
                codigo=str(punto.Nro),
                descripcion=f"Punto de venta {punto.Nro}",
                datos_adicionales={
                    "bloqueado": punto.Bloqueado if hasattr(punto, 'Bloqueado') else False
                }
            )
            for punto in puntos
        ]
        
    except Exception as e:
        logger.error(f"Error al obtener puntos de venta: {str(e)}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Error al obtener puntos de venta: {str(e)}"
        )


@router.get("/parametros/tipos-documento", response_model=List[ParametroAFIPSchema])
async def obtener_tipos_documento(afip_client: AfipClient = Depends(get_afip_client)):
    try:
        tipos = afip_client.get_document_types()
        return [
            ParametroAFIPSchema(
                tipo="tipo_documento",
                codigo=str(tipo.Id),
                descripcion=tipo.Desc,
                datos_adicionales={"fecha_desde": str(tipo.FchDesde) if hasattr(tipo, 'FchDesde') else None}
            )
            for tipo in tipos
        ]
        
    except Exception as e:
        logger.error(f"Error al obtener tipos de documento: {str(e)}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Error al obtener tipos de documento: {str(e)}"
        )


@router.get("/parametros/tipos-iva", response_model=List[ParametroAFIPSchema])
async def obtener_tipos_iva(afip_client: AfipClient = Depends(get_afip_client)):
    try:
        tipos = afip_client.get_vat_types()
        return [
            ParametroAFIPSchema(
                tipo="tipo_iva",
                codigo=str(tipo.Id),
                descripcion=tipo.Desc,
                datos_adicionales={
                    "alicuota": float(tipo.Alic) if hasattr(tipo, 'Alic') else None,
                    "fecha_desde": str(tipo.FchDesde) if hasattr(tipo, 'FchDesde') else None
                }
            )
            for tipo in tipos
        ]
        
    except Exception as e:
        logger.error(f"Error al obtener tipos de IVA: {str(e)}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Error al obtener tipos de IVA: {str(e)}"
        )


@router.get("/parametros/tipos-concepto", response_model=List[ParametroAFIPSchema])
async def obtener_tipos_concepto(afip_client: AfipClient = Depends(get_afip_client)):
    try:
        tipos = afip_client.get_concept_types()
        return [
            ParametroAFIPSchema(
                tipo="tipo_concepto",
                codigo=str(tipo.Id),
                descripcion=tipo.Desc,
                datos_adicionales={"fecha_desde": str(tipo.FchDesde) if hasattr(tipo, 'FchDesde') else None}
            )
            for tipo in tipos
        ]
        
    except Exception as e:
        logger.error(f"Error al obtener tipos de concepto: {str(e)}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Error al obtener tipos de concepto: {str(e)}"
        )


@router.get("/estado/servidores", response_model=dict)
async def estado_servidores(afip_client: AfipClient = Depends(get_afip_client)):
    try:
        estado = afip_client.wsfe.check_server_status()
        return {
            "success": True,
            "wsfe": {
                "app_server": estado.get('app_server', 'Desconocido'),
                "db_server": estado.get('db_server', 'Desconocido'),
                "auth_server": estado.get('auth_server', 'Desconocido')
            },
            "modo": "homologación" if afip_client.testing else "producción"
        }
        
    except Exception as e:
        logger.error(f"Error al verificar estado de servidores: {str(e)}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Error al verificar estado: {str(e)}"
        )

@router.get("/parametros/cotizacion/{moneda_id}", response_model=dict)
async def obtener_cotizacion(moneda_id: str, afip_client: AfipClient = Depends(get_afip_client)):
    try:
        # Accedemos directamente al servicio WSFE del cliente
        client = afip_client.wsfe._get_client()
        auth = afip_client.wsfe._get_auth()
        
        result = client.service.FEParamGetCotizacion(Auth=auth, MonId=moneda_id)
        
        if hasattr(result, 'Errors') and result.Errors:
            raise Exception(f"Error AFIP: {result.Errors}")
            
        return {
            "moneda": result.ResultGet.MonId,
            "importe": result.ResultGet.MonCotiz,
            "fecha": str(result.ResultGet.FchCotiz)
        }
    except Exception as e:
        logger.error(f"Error al obtener cotización: {str(e)}")
        raise HTTPException(status_code=500, detail=str(e))

@router.get("/ultimo-comprobante/{punto_venta}/{tipo_cbte}", response_model=dict)
async def obtener_ultimo_comprobante(punto_venta: int, tipo_cbte: int, afip_client: AfipClient = Depends(get_afip_client)):
    try:
        ultimo = afip_client.get_last_invoice_number(punto_venta, tipo_cbte)
        return {
            "punto_venta": punto_venta,
            "tipo_comprobante": tipo_cbte,
            "ultimo_numero": ultimo
        }
    except Exception as e:
        logger.error(f"Error consultando último comprobante: {e}")
        raise HTTPException(status_code=500, detail=str(e))

@router.get("/parametros/condiciones-iva-receptor", response_model=List[ParametroAFIPSchema])
async def obtener_condiciones_iva_receptor(afip_client: AfipClient = Depends(get_afip_client)):
    try:
        condiciones = afip_client.wsfe.get_condicion_iva_receptor()
        
        return [
            ParametroAFIPSchema(
                tipo="condicion_iva_receptor",
                codigo=str(cond.Id),
                descripcion=cond.Desc,
                datos_adicionales={"clase_cmp": cond.Cmp_Clase}
            )
            for cond in condiciones.ResultGet.CondicionIvaReceptor
        ]
    except Exception as e:
        logger.error(f"Error obteniendo condiciones IVA: {e}")
        raise HTTPException(status_code=500, detail=str(e))

def _sincronizar_ingreso(metodo: str, factura_id: int, request: Request, datos: dict = None):
    """El cobro figura en Finanzas, que vive en gestión. Si gestión no responde, el cobro no se guarda."""
    if not Config.GESTION_SERVICE_URL:
        raise HTTPException(status_code=503, detail="Falta configurar GESTION_SERVICE_URL en facturación")
    try:
        respuesta = requests.request(
            metodo, f"{Config.GESTION_SERVICE_URL.rstrip('/')}/api/ingresos/factura/{factura_id}", json=datos,
            headers={"Authorization": request.headers.get("authorization", "")}, timeout=60)
        respuesta.raise_for_status()
    except requests.RequestException as e:
        logger.error(f"No se pudo actualizar Finanzas para la factura {factura_id}: {e}")
        raise HTTPException(status_code=502, detail="No se pudo actualizar Finanzas. El cobro no se guardó: probá de nuevo.")


def _factura_o_404(db: Session, factura_id: int) -> Factura:
    factura = db.get(Factura, factura_id)
    if not factura:
        raise HTTPException(status_code=404, detail="Factura no encontrada")
    return factura


@router.put("/{factura_id}/cobro", response_model=FacturaListSchema)
def registrar_cobro(factura_id: int, cobro: CobroSchema, request: Request, db: Session = Depends(get_db)):
    """Registra cómo y cuándo pagó el cliente. No toca nada en ARCA."""
    factura = _factura_o_404(db, factura_id)
    _marcar_externas(db, [factura])
    if cobro.fecha_pago > datetime.now().date():
        raise HTTPException(status_code=422, detail="La fecha de pago no puede ser futura")
    if cobro.fecha_acreditacion < cobro.fecha_pago:
        raise HTTPException(status_code=422, detail="La acreditación no puede ser anterior al pago")

    numero = f"{factura.punto_vta:04d}-{factura.numero:08d}"
    _sincronizar_ingreso("PUT", factura.id, request, {
        "monto": float(cobro.monto),
        "fecha": cobro.fecha_acreditacion.isoformat(),
        "descripcion": f"Factura {numero} - {factura.receptor_razon_social or factura.nro_doc} ({cobro.medio.lower()})",
        "cliente_cuit": factura.nro_doc,
        "viaje_id": factura.viaje_id,
    })
    factura.medio_cobro, factura.monto_cobrado = cobro.medio, cobro.monto
    factura.fecha_pago = cobro.fecha_pago.strftime("%Y%m%d")
    factura.fecha_acreditacion = cobro.fecha_acreditacion.strftime("%Y%m%d")
    db.commit()
    db.refresh(factura)
    return factura


@router.delete("/{factura_id}/cobro", response_model=FacturaListSchema)
def anular_cobro(factura_id: int, request: Request, db: Session = Depends(get_db)):
    """Deshace el cobro (cargado por error o cheque rechazado) y saca el ingreso."""
    factura = _factura_o_404(db, factura_id)
    _sincronizar_ingreso("DELETE", factura.id, request)
    _marcar_externas(db, [factura])
    factura.fecha_pago = factura.medio_cobro = factura.fecha_acreditacion = factura.monto_cobrado = None
    db.commit()
    db.refresh(factura)
    return factura


@router.get("/{factura_id}/pdf")
async def descargar_pdf(factura_id: int, db: Session = Depends(get_db)):
    try:
        factura = db.query(Factura).filter(Factura.id == factura_id).first()
        if not factura:
            raise HTTPException(status_code=404, detail="Factura no encontrada")

        externa = db.get(FacturaExterna, factura_id)
        if externa:
            if not externa.archivo:
                raise HTTPException(status_code=404, detail="Esta factura se cargó sin archivo")
            return Response(externa.archivo, media_type="application/pdf", headers={
                "Content-Disposition": f'attachment; filename="Factura_{factura.punto_vta}-{factura.numero}.pdf"'})

        emisor = db.get(Emisor, 1)
        if not emisor or not Config.AFIP_CONFIG['cuit']:
            # Mejor no generar el comprobante que imprimir datos inventados
            raise HTTPException(status_code=503, detail="Faltan datos para el PDF: cargá los de tu empresa en Facturación y configurá AFIP_CUIT")

        pdf_config = {
            'pdf_output_dir': '/tmp',
            'razon_social': emisor.razon_social,
            'cuit': Config.AFIP_CONFIG['cuit'],
            'domicilio': emisor.domicilio,
            'ingresos_brutos': emisor.ingresos_brutos,
            'inicio_actividades': emisor.inicio_actividades,
        }
        
        # Generar PDF
        pdf_gen = FacturaPDF(pdf_config)
        
        factura_dict = {c.name: getattr(factura, c.name) for c in factura.__table__.columns}
        
        path = pdf_gen.generar_pdf(factura_dict)
        
        return FileResponse(
            path, 
            media_type='application/pdf', 
            filename=f"Factura_{factura.punto_vta}-{factura.numero}.pdf"
        )
        
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error generando PDF: {e}")
        raise HTTPException(status_code=500, detail=f"Error generando PDF: {str(e)}")