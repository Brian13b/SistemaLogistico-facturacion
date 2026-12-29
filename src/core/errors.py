class ComprobanteRechazado(Exception):
    """ARCA respondió y no autorizó: no existe comprobante."""


class ResultadoIncierto(Exception):
    """Se envió la solicitud y no hubo respuesta: el comprobante puede existir."""

    def __init__(self, numero: int, causa: Exception):
        super().__init__(f"Sin respuesta de ARCA para el comprobante {numero}: {causa}")
        self.numero = numero
