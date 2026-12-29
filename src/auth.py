"""Solo un administrador autenticado puede usar la facturación."""
import os

import jwt
from fastapi import HTTPException, Request
from fastapi.security.utils import get_authorization_scheme_param


def solo_admin(request: Request):
    secreto = os.getenv("JWT_SECRET_KEY")
    if not secreto:
        raise HTTPException(status_code=503, detail="Autenticación del servicio sin configurar")
    esquema, token = get_authorization_scheme_param(request.headers.get("authorization"))
    if esquema.lower() != "bearer" or not token:
        raise HTTPException(status_code=401, detail="No autenticado")
    try:
        datos = jwt.decode(token, secreto, algorithms=["HS256"], options={"require": ["exp", "sub"]})
    except jwt.PyJWTError:
        raise HTTPException(status_code=401, detail="Token inválido o vencido")
    if datos.get("role") != "ADMINISTRADOR":
        raise HTTPException(status_code=403, detail="No tienes permiso para realizar esta acción")
    return datos
