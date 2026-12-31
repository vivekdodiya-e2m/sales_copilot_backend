from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.database import get_db
from app.models.orm import User
from app.models.schemas import LoginRequest, LoginResponse, UserProfile
from app.services.auth_service import create_access_token, get_current_user, verify_password

router = APIRouter(prefix="/v1/auth", tags=["auth"])


def _to_profile(user: User) -> UserProfile:
    return UserProfile(
        id=user.id,
        email=user.email,
        fullName=user.full_name,
        title=user.title,
        role=user.role,
        workspaceId=user.workspace_id,
    )


@router.post("/login", response_model=LoginResponse)
def login(payload: LoginRequest, db: Session = Depends(get_db)) -> LoginResponse:
    user = (
        db.query(User)
        .filter(func.lower(User.email) == str(payload.email).strip().lower())
        .first()
    )
    if not user or not user.is_active or not verify_password(payload.password, user.password_hash):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid email or password.",
        )

    token, expires_at = create_access_token(user)
    return LoginResponse(
        accessToken=token,
        expiresAt=expires_at,
        user=_to_profile(user),
    )


@router.get("/me", response_model=UserProfile)
def get_me(current_user: User = Depends(get_current_user)) -> UserProfile:
    return _to_profile(current_user)


@router.post("/logout")
def logout(current_user: User = Depends(get_current_user)) -> dict:
    return {"loggedOut": True, "userId": current_user.id}
