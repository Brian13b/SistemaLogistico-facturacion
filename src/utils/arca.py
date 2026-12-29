"""Conexión con ARCA y reloj fiscal."""
import ssl
from datetime import datetime
from zoneinfo import ZoneInfo

import requests
from requests.adapters import HTTPAdapter

ZONA = ZoneInfo("America/Argentina/Buenos_Aires")


def ahora_argentina() -> datetime:
    """Hora de Argentina sin zona, como la informa ARCA."""
    return datetime.now(ZONA).replace(tzinfo=None)


class _AdaptadorARCA(HTTPAdapter):
    """Verifica el certificado. Los servidores de ARCA usan claves DH que OpenSSL 3 rechaza en nivel 2."""

    def init_poolmanager(self, *args, **kwargs):
        contexto = ssl.create_default_context()
        contexto.set_ciphers("DEFAULT@SECLEVEL=1")
        kwargs["ssl_context"] = contexto
        return super().init_poolmanager(*args, **kwargs)


def sesion_arca() -> requests.Session:
    sesion = requests.Session()
    sesion.mount("https://", _AdaptadorARCA())
    return sesion
