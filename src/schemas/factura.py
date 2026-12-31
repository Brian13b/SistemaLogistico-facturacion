from typing import Optional, List, Dict, Any, Literal
from datetime import datetime, date
from decimal import Decimal
from pydantic import BaseModel, Field, validator, model_validator

class VatDetailSchema(BaseModel):
    id: int = Field(..., description="ID del tipo de IVA")
    base_imp: Decimal = Field(..., description="Base imponible")
    importe: Decimal = Field(..., description="Importe del IVA")

class TributeDetailSchema(BaseModel):
    id: int = Field(..., description="ID del tipo de tributo")
    desc: str = Field(..., description="Descripción")
    base_imp: Decimal = Field(..., description="Base imponible")
    alic: Decimal = Field(..., description="Alícuota")
    importe: Decimal = Field(..., description="Importe")

class FacturaRequestSchema(BaseModel):
    viaje_id: Optional[int] = None
    cliente_id: Optional[int] = None
    # Opcionales en el esquema para poder recuperar emisiones anteriores; /emitir los exige
    receptor_razon_social: Optional[str] = Field(None, max_length=150)
    receptor_domicilio: Optional[str] = Field(None, max_length=200)
    condicion_venta: Optional[str] = Field(None, max_length=50)
    sales_point: int = Field(..., ge=1)
    voucher_type: int = Field(..., description="1: Factura A, 6: Factura B, 11: Factura C")
    concept: int = Field(1, ge=1, le=3)
    doc_type: int = Field(80)
    doc_number: str = Field(..., min_length=7, max_length=20)
    
    condicion_iva_receptor_id: Optional[int] = Field(None, description="Obligatorio por RG 5616. Consultar FEParamGetCondicionIvaReceptor")
    can_mis_mon_ext: str = Field("N", pattern="^(S|N)$", description="Cancelación Misma Moneda Extranjera")
    description: Optional[str] = Field(None, description="Descripción del ítem o servicio")

    # Importes
    cantidad: float = Field(1.0, description="Cantidad de ítems")
    unidad_medida: str = Field("Unidad", max_length=50, description="Unidad de medida (tn, kg, lts, etc)")
    precio_unitario: float = Field(..., description="Precio unitario neto")
    alicuota_iva: float = Field(21.0, description="Porcentaje de IVA aplicado")
    total_amount: Decimal = Field(..., gt=0)
    net_amount: Decimal = Field(..., ge=0)
    vat_amount: Decimal = Field(0, ge=0)
    non_taxable_amount: Decimal = Field(0, ge=0)
    exempt_amount: Decimal = Field(0, ge=0)
    tributes_amount: Decimal = Field(0, ge=0)
    
    service_start_date: Optional[str] = None
    service_end_date: Optional[str] = None
    payment_due_date: Optional[str] = None
    
    currency: str = Field("PES", max_length=3)
    currency_rate: Decimal = Field(1.0, gt=0)
    
    vat_details: Optional[List[VatDetailSchema]] = None
    tributes_details: Optional[List[TributeDetailSchema]] = None
    
    @validator('service_start_date', 'service_end_date', 'payment_due_date', pre=True)
    def format_date(cls, v):
        if not v: return None
        if isinstance(v, datetime): return v.strftime("%Y%m%d")
        return v.replace("-", "").replace("/", "")

    @model_validator(mode='after')
    def validate_total_consistency(self) -> 'FacturaRequestSchema':
        
        net = self.net_amount or Decimal(0)
        vat = self.vat_amount or Decimal(0)
        non_tax = self.non_taxable_amount or Decimal(0)
        exempt = self.exempt_amount or Decimal(0)
        tributes = self.tributes_amount or Decimal(0)
        
        expected_total = net + vat + non_tax + exempt + tributes
        
        if abs(self.total_amount - expected_total) > Decimal('0.01'):
            raise ValueError(
                f"Total ({self.total_amount}) no coincide con la suma de componentes ({expected_total}). "
                f"Diferencia: {abs(self.total_amount - expected_total)}"
            )
        
        return self
    
class FacturaResponseSchema(BaseModel):
    id: int
    cae: str
    fecha_vto_cae: str
    numero: int
    imp_total: float 
    estado: str
    pdf_generado: bool
    
    class Config:
        from_attributes = True

class FacturaListSchema(BaseModel):
    id: int
    tipo_cbte: int
    punto_vta: int
    numero: int
    fecha_cbte: str
    cae: str
    imp_total: float
    nro_doc: str
    estado: str
    fecha_creacion: datetime
    viaje_id: Optional[int] = None
    cliente_id: Optional[int] = None
    receptor_razon_social: Optional[str] = None
    fecha_vto_pago: Optional[str] = None
    fecha_pago: Optional[str] = None
    medio_cobro: Optional[str] = None
    fecha_acreditacion: Optional[str] = None
    monto_cobrado: Optional[float] = None
    externa: bool = False
    tiene_archivo: bool = False
    
    class Config:
        from_attributes = True

class EmisorSchema(BaseModel):
    razon_social: str = Field(..., min_length=2, max_length=200)
    domicilio: str = Field(..., min_length=3, max_length=250)
    ingresos_brutos: str = Field(..., min_length=1, max_length=50)
    inicio_actividades: str = Field(..., pattern=r"^\d{2}/\d{2}/\d{4}$", description="dd/mm/aaaa")

    class Config:
        from_attributes = True
        str_strip_whitespace = True

class CobroSchema(BaseModel):
    medio: Literal["TRANSFERENCIA", "ECHEQ", "CHEQUE", "EFECTIVO", "OTRO"]
    fecha_pago: date = Field(..., description="Cuándo pagó el cliente")
    fecha_acreditacion: date = Field(..., description="Cuándo está disponible el dinero")
    monto: Decimal = Field(..., gt=0, description="Lo que se recibe (neto de retenciones)")

class ParametroAFIPSchema(BaseModel):
    tipo: str
    codigo: str
    descripcion: Optional[str]
    datos_adicionales: Optional[Dict[str, Any]] = None

class FacturaConsultaSchema(BaseModel):
    tipo_cbte: int = Field(..., description="Tipo de comprobante (1: A, 6: B, etc)")
    punto_vta: int = Field(..., description="Punto de venta")
    numero: int = Field(..., description="Número de comprobante")

class ArchivoSchema(BaseModel):
    archivo_nombre: str = Field(..., min_length=1, max_length=200)
    archivo_base64: str = Field(..., max_length=7_000_000, description="PDF en base64 (hasta 5 MB)")

class FacturaExternaSchema(BaseModel):
    """Datos de un comprobante ya emitido fuera del sistema."""
    viaje_id: int
    cliente_id: Optional[int] = None
    tipo_cbte: Literal[1, 6, 11]
    punto_vta: int = Field(..., ge=1, le=99999)
    numero: int = Field(..., ge=1, le=99999999)
    fecha: date
    total: Decimal = Field(..., gt=0)
    cae: str = Field(..., pattern=r"^\d{14}$")
    fecha_vto_cae: Optional[date] = None
    fecha_vto_pago: Optional[date] = None
    doc_tipo: int = 80
    doc_numero: str = Field(..., pattern=r"^\d{7,11}$")
    condicion_iva_receptor_id: Optional[int] = None
    receptor_razon_social: str = Field(..., min_length=2, max_length=150)
    receptor_domicilio: Optional[str] = Field(None, max_length=200)
    descripcion: Optional[str] = Field(None, max_length=500)
    archivo_nombre: Optional[str] = Field(None, max_length=200)
    archivo_base64: Optional[str] = Field(None, max_length=7_000_000)
