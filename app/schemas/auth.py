"""Authentication request and response schemas."""

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, EmailStr, Field

from app.models.entities import UserRole


class RegisterRequest(BaseModel):
    """Payload for registering a new user account."""

    email: EmailStr
    password: str = Field(min_length=6, max_length=128)
    role: UserRole = UserRole.CUSTOMER
    name: str | None = Field(default=None, max_length=255)
    lat: float | None = Field(default=None, ge=-90.0, le=90.0)
    lng: float | None = Field(default=None, ge=-180.0, le=180.0)
    capacity: int = Field(default=2, ge=1, le=10)


class LoginRequest(BaseModel):
    """Payload for email/password authentication."""

    email: EmailStr
    password: str = Field(min_length=1, max_length=128)


class UserPublic(BaseModel):
    """Public user representation returned by auth endpoints."""

    id: UUID
    email: str
    role: UserRole
    created_at: datetime


class AuthResponse(BaseModel):
    """JWT authentication response returned on register/login."""

    access_token: str
    token_type: str = "bearer"
    user: UserPublic
