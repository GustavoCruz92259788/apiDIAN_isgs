"""Autenticación por token (equivalente al guard "token" con hash=true de Laravel)."""

import hashlib
import secrets
import string

from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import models
from app.database import get_db

bearer = HTTPBearer(auto_error=False)
_ALPHABET = string.ascii_letters + string.digits


def generate_token(length: int = 80) -> str:
    return "".join(secrets.choice(_ALPHABET) for _ in range(length))


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, 600_000)
    return f"pbkdf2_sha256$600000${salt.hex()}${digest.hex()}"


def token_from_request(request: Request, credentials: HTTPAuthorizationCredentials | None) -> str | None:
    if credentials and credentials.scheme.lower() == "bearer":
        return credentials.credentials
    return request.query_params.get("api_token")


def user_for_token(db: Session, token: str | None) -> models.User | None:
    if not token:
        return None
    return db.scalars(select(models.User).where(models.User.api_token == hash_token(token))).first()


def current_user(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer),
    db: Session = Depends(get_db),
) -> models.User:
    user = user_for_token(db, token_from_request(request, credentials))
    if user is None or user.company is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Unauthenticated.")
    return user
