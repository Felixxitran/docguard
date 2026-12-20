from typing import Iterator
from uuid import UUID

import jwt
from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel
from sqlalchemy.orm import Session

from .db import tenant_session
from .security import decode_token

bearer = HTTPBearer(auto_error=False)


class Principal(BaseModel):
    user_id: UUID
    tenant_id: UUID
    role: str


def get_principal(creds: HTTPAuthorizationCredentials | None = Depends(bearer)) -> Principal:
    unauthorized = HTTPException(
        status.HTTP_401_UNAUTHORIZED, "Invalid or missing token",
        headers={"WWW-Authenticate": "Bearer"},
    )
    if creds is None:
        raise unauthorized
    try:
        claims = decode_token(creds.credentials)
        return Principal(user_id=claims["sub"], tenant_id=claims["tid"], role=claims["role"])
    except (jwt.PyJWTError, ValueError):
        raise unauthorized


def get_db(principal: Principal = Depends(get_principal)) -> Iterator[Session]:
    """Session déjà verrouillée sur le client du jeton."""
    with tenant_session(principal.tenant_id) as session:
        yield session


def require_roles(*roles: str):
    def checker(principal: Principal = Depends(get_principal)) -> Principal:
        if principal.role not in roles:
            raise HTTPException(status.HTTP_403_FORBIDDEN, "Insufficient permissions")
        return principal
    return checker
