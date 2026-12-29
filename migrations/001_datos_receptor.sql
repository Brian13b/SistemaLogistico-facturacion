-- Ejecutar en la base de facturación ANTES de desplegar. Solo agrega; se puede correr más de una vez.
ALTER TABLE facturas ADD COLUMN IF NOT EXISTS cliente_id INTEGER;
ALTER TABLE facturas ADD COLUMN IF NOT EXISTS receptor_razon_social VARCHAR(150);
ALTER TABLE facturas ADD COLUMN IF NOT EXISTS receptor_domicilio VARCHAR(200);
ALTER TABLE facturas ADD COLUMN IF NOT EXISTS condicion_venta VARCHAR(50);
ALTER TABLE facturas ADD COLUMN IF NOT EXISTS fecha_serv_desde VARCHAR(8);
ALTER TABLE facturas ADD COLUMN IF NOT EXISTS fecha_serv_hasta VARCHAR(8);
ALTER TABLE facturas ADD COLUMN IF NOT EXISTS fecha_vto_pago VARCHAR(8);
ALTER TABLE facturas ADD COLUMN IF NOT EXISTS fecha_pago VARCHAR(8);
ALTER TABLE facturas ADD COLUMN IF NOT EXISTS medio_cobro VARCHAR(20);
ALTER TABLE facturas ADD COLUMN IF NOT EXISTS fecha_acreditacion VARCHAR(8);
ALTER TABLE facturas ADD COLUMN IF NOT EXISTS monto_cobrado NUMERIC(15, 2);
CREATE INDEX IF NOT EXISTS ix_facturas_cliente_id ON facturas (cliente_id);

-- Datos del emisor que se imprimen en el PDF (una sola fila)
CREATE TABLE IF NOT EXISTS emisor (
    id INTEGER PRIMARY KEY,
    razon_social VARCHAR(200) NOT NULL,
    domicilio VARCHAR(250) NOT NULL,
    ingresos_brutos VARCHAR(50) NOT NULL,
    inicio_actividades VARCHAR(10) NOT NULL
);
