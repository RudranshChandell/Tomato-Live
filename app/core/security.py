"""JWT authentication, bcrypt password hashing, and role-based authorization."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any
from uuid import UUID

from fastapi import Depends, Query, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from jose import JWTError, jwt
from passlib.context import CryptContext

from app.core.config import settings
from app.core.errors import AppError

pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")
bearer_scheme = HTTPBearer(auto_error=False)


@dataclass(frozen=True, slots=True)
class AuthenticatedUser:
    """Authenticated principal extracted from a verified HS256 JWT."""

    id: UUID
    role: str
    email: str | None = None


def hash_password(password: str) -> str:
    """Hash a plaintext password using bcrypt."""
    return pwd_context.hash(password)


def verify_password(plain_password: str, password_hash: str) -> bool:
    """Verify a plaintext password against a stored bcrypt hash."""
    return pwd_context.verify(plain_password, password_hash)


def create_access_token(
    subject: str | UUID,
    role: str,
    email: str | None = None,
    expires_minutes: int | None = None,
) -> str:
    """Mint a signed HS256 JWT carrying user identity and role claims."""
    now = datetime.now(timezone.utc)
    ttl = expires_minutes if expires_minutes is not None else settings.JWT_EXPIRE_MINUTES
    payload: dict[str, Any] = {
        "sub": str(subject),
        "role": role,
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(minutes=ttl)).timestamp()),
    }
    if email is not None:
        payload["email"] = email
    return jwt.encode(payload, settings.JWT_SECRET, algorithm=settings.JWT_ALGORITHM)


def decode_access_token(token: str) -> AuthenticatedUser:
    """Decode and validate an HS256 JWT, returning the authenticated principal."""
    try:
        payload = jwt.decode(
            token,
            settings.JWT_SECRET,
            algorithms=[settings.JWT_ALGORITHM],
        )
    except JWTError as exc:
        raise AppError(
            status_code=401,
            code="UNAUTHORIZED",
            message="Invalid or expired authentication token",
        ) from exc

    sub = payload.get("sub")
    role = payload.get("role")
    if not sub or not role:
        raise AppError(
            status_code=401,
            code="UNAUTHORIZED",
            message="Authentication token is missing required claims",
        )

    try:
        user_id = UUID(str(sub))
    except ValueError as exc:
        raise AppError(
            status_code=401,
            code="UNAUTHORIZED",
            message="Authentication token subject is not a valid UUID",
        ) from exc

    return AuthenticatedUser(
        id=user_id,
        role=str(role),
        email=payload.get("email"),
    )


async def get_current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
) -> AuthenticatedUser:
    """Extract and verify the Bearer JWT from the Authorization header."""
    if credentials is None or credentials.scheme.lower() != "bearer" or not credentials.credentials:
        raise AppError(
            status_code=401,
            code="UNAUTHORIZED",
            message="Missing or invalid Bearer authentication token",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return decode_access_token(credentials.credentials)


async def get_current_user_sse(
    request: Request,
    token: str | None = Query(default=None, description="Optional JWT for EventSource clients"),
) -> AuthenticatedUser:
    """Authenticate SSE streams via Authorization header or `?token=` query param."""
    auth_header = request.headers.get("Authorization")
    if auth_header:
        parts = auth_header.split(" ", 1)
        if len(parts) != 2 or parts[0].lower() != "bearer" or not parts[1].strip():
            raise AppError(
                status_code=401,
                code="UNAUTHORIZED",
                message="Malformed Authorization header",
                headers={"WWW-Authenticate": "Bearer"},
            )
        return decode_access_token(parts[1].strip())

    if token:
        return decode_access_token(token)

    raise AppError(
        status_code=401,
        code="UNAUTHORIZED",
        message="Missing authentication token (provide Bearer header or ?token=)",
        headers={"WWW-Authenticate": "Bearer"},
    )


def require_roles(*allowed_roles: str) -> Callable[..., AuthenticatedUser]:
    """Dependency factory enforcing role-based access control."""
    allowed = frozenset(allowed_roles)

    async def _role_checker(
        current_user: AuthenticatedUser = Depends(get_current_user),
    ) -> AuthenticatedUser:
        if current_user.role not in allowed:
            raise AppError(
                status_code=403,
                code="FORBIDDEN",
                message=f"Role '{current_user.role}' is not permitted to access this resource",
                details={"required_roles": sorted(allowed)},
            )
        return current_user

    return _role_checker
