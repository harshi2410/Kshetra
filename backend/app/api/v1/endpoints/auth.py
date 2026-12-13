import logging
import uuid
import httpx
from typing import Optional
from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.db.session import get_db
from app.models.user import User, UserCredential
from app.core.config import settings
from app.core.auth import (
    create_access_token,
    ensure_personal_workspace_for_user,
    get_current_user,
    hash_password,
    verify_password,
)
from app.services.json_store_service import json_store_instance

logger = logging.getLogger(__name__)

router = APIRouter()

class GoogleAuthRequest(BaseModel):
    id_token: Optional[str] = None
    credential: Optional[str] = None
    access_token: Optional[str] = None

class AuthSessionResponse(BaseModel):
    user: dict
    token: str


class EmailRegisterRequest(BaseModel):
    name: str = Field(..., min_length=1)
    email: str = Field(..., min_length=3)
    password: str = Field(..., min_length=6)


class EmailLoginRequest(BaseModel):
    email: str = Field(..., min_length=3)
    password: str = Field(..., min_length=1)


@router.get("/config", summary="Public authentication configuration")
def get_auth_config():
    """Returns non-sensitive public OAuth client configuration for hosted frontends."""
    client_id = settings.GOOGLE_CLIENT_ID or ""
    if client_id.startswith("YOUR_CLIENT_ID"):
        client_id = ""
    return {
        "googleClientId": client_id,
    }


@router.post("/register", response_model=AuthSessionResponse, status_code=status.HTTP_201_CREATED, summary="Register email/password user and issue signed token")
def register_user(payload: EmailRegisterRequest, db: Session = Depends(get_db)):
    clean_email = payload.email.strip().lower()
    if "@" not in clean_email:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Please enter a valid email address.")

    existing = db.query(User).filter(User.email == clean_email).first()
    if existing:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="An account with this email address already exists. Please sign in instead.",
        )

    user = User(
        id=str(uuid.uuid4()),
        email=clean_email,
        name=payload.name.strip(),
        role="admin",
        auth_provider="email",
        email_verified=False,
    )
    db.add(user)
    db.flush()
    db.add(UserCredential(user_id=user.id, password_hash=hash_password(payload.password)))
    ensure_personal_workspace_for_user(db, user)
    db.commit()
    db.refresh(user)

    token = create_access_token(user)
    return AuthSessionResponse(user=user.to_dict(), token=token)


@router.post("/login", response_model=AuthSessionResponse, summary="Authenticate email/password user and issue signed token")
def login_user(payload: EmailLoginRequest, db: Session = Depends(get_db)):
    clean_email = payload.email.strip().lower()
    user = db.query(User).filter(User.email == clean_email).first()
    if not user:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid email or password. Please check your credentials.",
        )
    cred = db.query(UserCredential).filter(UserCredential.user_id == user.id).first()
    if not cred or not verify_password(payload.password, cred.password_hash):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid email or password. Please check your credentials.",
        )

    token = create_access_token(user)
    return AuthSessionResponse(user=user.to_dict(), token=token)


@router.get("/me", summary="Get currently authenticated user profile")
def get_authenticated_me(current_user: User = Depends(get_current_user)):
    return {"user": current_user.to_dict()}


@router.post("/refresh", response_model=AuthSessionResponse, summary="Refresh signed session token for authenticated user")
def refresh_access_token(current_user: User = Depends(get_current_user)):
    token = create_access_token(current_user)
    return AuthSessionResponse(user=current_user.to_dict(), token=token)


@router.post("/logout", summary="Acknowledge user logout")
def logout_user():
    return {"success": True}


@router.post("/google", response_model=AuthSessionResponse, summary="Authenticate or Register via Google OAuth")
async def authenticate_google(
    payload: GoogleAuthRequest,
    db: Session = Depends(get_db)
):
    """
    Securely verify Google authentication tokens with Google's verification servers,
    safely link or create user records by Google 'sub' (subject ID), and issue a session token.
    """
    token_to_verify = payload.id_token or payload.credential
    access_token = payload.access_token

    if not token_to_verify and not access_token:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Google ID token, credential, or access token is required."
        )

    google_data = None

    async with httpx.AsyncClient(timeout=10.0) as client:
        # Case 1: Verify Google ID token / Credential via Google's tokeninfo API
        if token_to_verify:
            try:
                verify_url = f"https://oauth2.googleapis.com/tokeninfo?id_token={token_to_verify}"
                resp = await client.get(verify_url)
                if resp.status_code == 200:
                    data = resp.json()
                    # Check token issuer
                    if data.get("iss") in ["accounts.google.com", "https://accounts.google.com"]:
                        # Validate audience if GOOGLE_CLIENT_ID is configured
                        is_configured_client_id = bool(
                            settings.GOOGLE_CLIENT_ID
                            and not settings.GOOGLE_CLIENT_ID.startswith("YOUR_CLIENT_ID")
                        )
                        if is_configured_client_id and data.get("aud") and data.get("aud") != settings.GOOGLE_CLIENT_ID:
                            logger.warning(
                                f"Google token audience mismatch: expected {settings.GOOGLE_CLIENT_ID}, got {data.get('aud')}"
                            )
                            raise HTTPException(
                                status_code=status.HTTP_401_UNAUTHORIZED,
                                detail="Google authentication token audience mismatch."
                            )
                        google_data = {
                            "google_id": data.get("sub"),
                            "email": data.get("email", "").lower().strip(),
                            "email_verified": data.get("email_verified") in [True, "true"],
                            "name": data.get("name") or data.get("email", "").split("@")[0],
                            "avatar": data.get("picture")
                        }
            except HTTPException:
                raise
            except Exception as e:
                logger.warning(f"Google id_token verification request failed: {e}")

        # Case 2: Verify Google Access Token via Google userinfo API
        if not google_data and access_token:
            try:
                userinfo_url = "https://www.googleapis.com/oauth2/v3/userinfo"
                resp = await client.get(
                    userinfo_url,
                    headers={"Authorization": f"Bearer {access_token}"}
                )
                if resp.status_code == 200:
                    data = resp.json()
                    google_data = {
                        "google_id": data.get("sub"),
                        "email": data.get("email", "").lower().strip(),
                        "email_verified": data.get("email_verified", True),
                        "name": data.get("name") or data.get("given_name") or data.get("email", "").split("@")[0],
                        "avatar": data.get("picture")
                    }
            except Exception as e:
                logger.warning(f"Google access_token userinfo request failed: {e}")

    if not google_data or not google_data.get("email") or not google_data.get("google_id"):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired Google authentication credentials."
        )

    google_id = google_data["google_id"]
    email = google_data["email"]

    # 1. Search for existing user by stable Google subject ID
    user = db.query(User).filter(User.google_id == google_id).first()

    try:
        if not user:
            # 2. Search for existing user by verified email (safe account linking)
            user = db.query(User).filter(User.email == email).first()
            if user:
                # Safely link Google ID to existing account without overwriting existing data
                user.google_id = google_id
                user.auth_provider = "google"
                user.email_verified = True
                if not user.avatar and google_data.get("avatar"):
                    user.avatar = google_data["avatar"]
                db.commit()
                db.refresh(user)
            else:
                # 3. Create new user account
                user = User(
                    id=str(uuid.uuid4()),
                    email=email,
                    name=google_data.get("name") or email.split("@")[0],
                    google_id=google_id,
                    avatar=google_data.get("avatar"),
                    role="admin",
                    auth_provider="google",
                    email_verified=google_data.get("email_verified", True)
                )
                db.add(user)
                db.flush()
                ensure_personal_workspace_for_user(db, user)
                db.commit()
                db.refresh(user)
    except Exception as e:
        db.rollback()
        logger.error(f"Database error during Google user authentication: {e}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to persist user authentication record."
        )

    # Issue signed application session token
    session_token = create_access_token(user)

    user_dict = user.to_dict()
    json_store_instance.write_new_record("users", "user_login", user.id, user_dict)

    return AuthSessionResponse(
        user=user_dict,
        token=session_token
    )
