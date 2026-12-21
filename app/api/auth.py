"""Authentication endpoints: register, login, and current user inspection."""

from uuid import uuid4

from fastapi import APIRouter, Depends, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.errors import AppError
from app.core.security import (
    AuthenticatedUser,
    create_access_token,
    get_current_user,
    hash_password,
    verify_password,
)
from app.models.entities import Restaurant, Rider, User, UserRole
from app.schemas.auth import AuthResponse, LoginRequest, RegisterRequest, UserPublic

router = APIRouter(prefix="/api/auth", tags=["auth"])


@router.post("/register", response_model=AuthResponse, status_code=status.HTTP_201_CREATED)
async def register(
    payload: RegisterRequest,
    db: AsyncSession = Depends(get_db),
) -> AuthResponse:
    """Register a user and create role-specific profile rows (restaurant or rider)."""
    email = payload.email.lower().strip()
    existing = (await db.execute(select(User.id).where(User.email == email))).scalar_one_or_none()
    if existing is not None:
        raise AppError(
            status_code=409,
            code="CONFLICT",
            message="An account with this email already exists",
            details={"email": email},
        )

    user_id = uuid4()
    user = User(
        id=user_id,
        email=email,
        password_hash=hash_password(payload.password),
        role=payload.role,
    )
    db.add(user)

    if payload.role == UserRole.RESTAURANT:
        db.add(
            Restaurant(
                id=user_id,
                owner_user_id=user_id,
                name=payload.name or f"Restaurant {email.split('@')[0]}",
                lat=payload.lat if payload.lat is not None else 12.9716,
                lng=payload.lng if payload.lng is not None else 77.5946,
            )
        )
    elif payload.role == UserRole.RIDER:
        db.add(
            Rider(
                id=user_id,
                user_id=user_id,
                capacity=payload.capacity,
                active_order_count=0,
                is_online=False,
                last_lat=payload.lat,
                last_lng=payload.lng,
            )
        )

    try:
        await db.commit()
        await db.refresh(user)
    except IntegrityError as exc:
        await db.rollback()
        raise AppError(
            status_code=409,
            code="CONFLICT",
            message="An account with this email already exists",
            details={"email": email},
        ) from exc

    token = create_access_token(subject=user.id, role=user.role.value, email=user.email)
    return AuthResponse(
        access_token=token,
        user=UserPublic(
            id=user.id,
            email=user.email,
            role=user.role,
            created_at=user.created_at,
        ),
    )


@router.post("/login", response_model=AuthResponse)
async def login(
    payload: LoginRequest,
    db: AsyncSession = Depends(get_db),
) -> AuthResponse:
    """Authenticate an existing user with email and password and issue a JWT."""
    email = payload.email.lower().strip()
    user = (await db.execute(select(User).where(User.email == email))).scalar_one_or_none()
    if user is None or not verify_password(payload.password, user.password_hash):
        raise AppError(
            status_code=401,
            code="UNAUTHORIZED",
            message="Invalid email or password",
        )

    token = create_access_token(subject=user.id, role=user.role.value, email=user.email)
    return AuthResponse(
        access_token=token,
        user=UserPublic(
            id=user.id,
            email=user.email,
            role=user.role,
            created_at=user.created_at,
        ),
    )


@router.get("/me", response_model=UserPublic)
async def get_me(
    current_user: AuthenticatedUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> UserPublic:
    """Return the authenticated user's profile."""
    user = await db.get(User, current_user.id)
    if user is None:
        raise AppError(status_code=404, code="NOT_FOUND", message="User not found")
    return UserPublic(
        id=user.id,
        email=user.email,
        role=user.role,
        created_at=user.created_at,
    )
