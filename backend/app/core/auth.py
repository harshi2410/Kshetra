"""
Authentication and Fail-Closed Workspace Authorization for Kshetra API & AI Agent.

Security Rules:
1. Signed Bearer-token authentication (`get_current_user`) fails closed with HTTP 401
   for missing, invalid, expired, or unverifiable tokens.
2. Development-only signing fallback is strictly disabled in production (`RENDER`,
   `RAILWAY_ENVIRONMENT`, `APP_ENV=production`, `ENV=production`).
3. Admin roles do NOT grant global access across projects. Project access requires a
   verified workspace relationship (`projects.workspace_id`) and verified user membership
   (`workspace_members`) in the database.
4. Because the existing schema (`projects`, `users`) has no `workspaces`, `workspace_members`,
   or `projects.workspace_id` relationship yet, workspace authorization fails closed
   and denies access to all NULL-workspace / seeded projects by default.
"""

import base64
import hashlib
import hmac
import json
import logging
import os
import secrets
import time
from typing import Any, Dict, List, Optional, Set
from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session

from app.core.config import settings
from app.db.session import get_db
from app.models.project import Project
from app.models.user import User
from app.models.workspace import Workspace, WorkspaceMember
from app.agent.state import TrustedAuthContext

logger = logging.getLogger(__name__)

bearer_scheme = HTTPBearer(auto_error=False)

_DEV_EPHEMERAL_FALLBACK: Optional[str] = None

WORKSPACE_SCHEMA_GAP_MESSAGE = (
    "Access denied: workspace-level authorization cannot be verified because the current "
    "Kshetra database schema has no workspaces table, no workspace_members table, and no "
    "projects.workspace_id foreign key. Projects with NULL ownership or unverified workspace "
    "relationships (including seeded projects) are denied by default."
)


class AuthorizationError(PermissionError):
    """Raised when an authenticated caller lacks verified workspace authorization."""


def _is_production_env() -> bool:
    return bool(
        os.getenv("RENDER")
        or os.getenv("RAILWAY_ENVIRONMENT")
        or (settings.APP_ENV or "").strip().lower() == "production"
        or os.getenv("ENV", "").strip().lower() == "production"
    )


def _get_signing_secret() -> bytes:
    global _DEV_EPHEMERAL_FALLBACK
    configured = (settings.AUTH_SECRET_KEY or "").strip()
    if configured:
        return configured.encode("utf-8")

    if _is_production_env():
        raise RuntimeError(
            "AUTH_SECRET_KEY must be configured in production environments."
        )

    if _DEV_EPHEMERAL_FALLBACK is None:
        seed = f"kshetra-dev-local-{settings.PROJECT_NAME}-{settings.POSTGRES_DB}"
        _DEV_EPHEMERAL_FALLBACK = hashlib.sha256(seed.encode("utf-8")).hexdigest()
        logger.warning(
            "DEV ONLY: AUTH_SECRET_KEY is not set; using local development signing key. "
            "Disabled automatically when APP_ENV=production / RENDER / RAILWAY_ENVIRONMENT."
        )
    return _DEV_EPHEMERAL_FALLBACK.encode("utf-8")


def _b64url_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64url_decode(val: str) -> bytes:
    padding = "=" * (-len(val) % 4)
    return base64.urlsafe_b64decode((val + padding).encode("ascii"))


def hash_password(password: str, salt: Optional[str] = None) -> str:
    """Hash a plaintext password using PBKDF2-HMAC-SHA256 with a random 16-byte salt."""
    salt_hex = salt or secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac(
        "sha256",
        password.encode("utf-8"),
        salt_hex.encode("utf-8"),
        120_000,
    )
    return f"pbkdf2_sha256${salt_hex}${dk.hex()}"


def verify_password(password: str, stored_hash: str) -> bool:
    """Constant-time verification of a password against a stored PBKDF2 hash."""
    try:
        scheme, salt_hex, expected_hex = stored_hash.split("$", 2)
        if scheme != "pbkdf2_sha256":
            return False
        computed = hash_password(password, salt=salt_hex)
        return hmac.compare_digest(computed, stored_hash)
    except Exception:
        return False


def create_access_token(user: User, ttl_seconds: Optional[int] = None) -> str:
    """Create a signed HMAC-SHA256 Bearer token for an authenticated User."""
    now = int(time.time())
    ttl = int(ttl_seconds or settings.AUTH_TOKEN_TTL_SECONDS)
    header = _b64url_encode(
        json.dumps({"alg": "HS256", "typ": "KSHETRA"}, separators=(",", ":")).encode("utf-8")
    )
    payload = _b64url_encode(
        json.dumps(
            {
                "sub": user.id,
                "email": user.email,
                "role": user.role or "viewer",
                "iat": now,
                "exp": now + ttl,
            },
            separators=(",", ":"),
        ).encode("utf-8")
    )
    signing_input = f"{header}.{payload}".encode("ascii")
    sig = hmac.new(_get_signing_secret(), signing_input, hashlib.sha256).digest()
    return f"{header}.{payload}.{_b64url_encode(sig)}"


def verify_access_token(token: str) -> Dict[str, Any]:
    """Verify signature and expiration of a Kshetra access token."""
    if not token or token.count(".") != 2:
        raise ValueError("Malformed authentication token.")

    header_b64, payload_b64, sig_b64 = token.split(".", 2)
    signing_input = f"{header_b64}.{payload_b64}".encode("ascii")
    expected_sig = hmac.new(_get_signing_secret(), signing_input, hashlib.sha256).digest()
    try:
        provided_sig = _b64url_decode(sig_b64)
    except Exception as exc:
        raise ValueError("Invalid token encoding.") from exc

    if not hmac.compare_digest(expected_sig, provided_sig):
        raise ValueError("Invalid token signature.")

    try:
        payload = json.loads(_b64url_decode(payload_b64).decode("utf-8"))
    except Exception as exc:
        raise ValueError("Invalid token payload.") from exc

    exp = payload.get("exp")
    if not isinstance(exp, (int, float)) or time.time() >= exp:
        raise ValueError("Authentication token has expired.")

    if not payload.get("sub"):
        raise ValueError("Token missing subject identifier.")

    return payload


def get_current_user(
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(bearer_scheme),
    db: Session = Depends(get_db),
) -> User:
    """
    FastAPI dependency that resolves the authenticated User from Authorization: Bearer <token>.
    Fails closed with HTTP 401 when missing, invalid, expired, or unknown.
    """
    if not credentials or credentials.scheme.lower() != "bearer" or not credentials.credentials:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required. Please sign in to access Kshetra AI.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    try:
        claims = verify_access_token(credentials.credentials.strip())
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=f"Invalid or expired session: {exc}",
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc

    user = db.query(User).filter(User.id == claims["sub"]).first()
    if not user:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authenticated user account no longer exists.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return user


def get_optional_current_user(
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(bearer_scheme),
    db: Session = Depends(get_db),
) -> Optional[User]:
    """Resolve authenticated User when Bearer credentials are provided; otherwise return None."""
    if not credentials or credentials.scheme.lower() != "bearer" or not credentials.credentials:
        return None
    try:
        claims = verify_access_token(credentials.credentials.strip())
    except ValueError:
        return None
    return db.query(User).filter(User.id == claims["sub"]).first()


def build_trusted_auth_context(user: User) -> TrustedAuthContext:
    """
    Construct server-trusted auth context strictly from the verified database User.
    Note: User.role is informational only until workspace_members exists; it never
    grants global access across projects.
    """
    role = (user.role or "viewer").strip().lower()
    return TrustedAuthContext(
        user_id=user.id,
        email=user.email,
        role=role,
        permissions=[],
    )


WORKSPACE_ROLE_PERMISSIONS: Dict[str, Set[str]] = {
    "owner": {
        "projects:read",
        "projects:create",
        "drafts:manage",
        "land_plans:manage",
        "layouts:generate",
        "layouts:approve",
    },
    "admin": {
        "projects:read",
        "projects:create",
        "drafts:manage",
        "land_plans:manage",
        "layouts:generate",
        "layouts:approve",
    },
    "manager": {
        "projects:read",
        "projects:create",
        "drafts:manage",
        "land_plans:manage",
        "layouts:generate",
        "layouts:approve",
    },
    "planner": {
        "projects:read",
        "projects:create",
        "drafts:manage",
        "land_plans:manage",
        "layouts:generate",
    },
    "viewer": {"projects:read"},
}


def get_member_permissions(member: WorkspaceMember) -> Set[str]:
    """Compute effective permissions for a verified WorkspaceMember row."""
    role_key = (member.role or "viewer").strip().lower()
    perms = set(WORKSPACE_ROLE_PERMISSIONS.get(role_key, {"projects:read"}))
    if member.permissions_json:
        try:
            extra = json.loads(member.permissions_json)
            if isinstance(extra, list):
                perms.update(str(p).strip() for p in extra if str(p).strip())
        except Exception:
            pass
    return perms


def ensure_personal_workspace_for_user(db: Session, user: User) -> Optional[Workspace]:
    """
    Create a personal workspace with 'owner' membership for newly registered non-viewer users.
    Never grants access to existing NULL-workspace or seeded projects.
    """
    existing = db.query(WorkspaceMember).filter(WorkspaceMember.user_id == user.id).first()
    if existing:
        return db.query(Workspace).filter(Workspace.id == existing.workspace_id).first()

    role_norm = (user.role or "viewer").strip().lower()
    ws_role = "owner" if role_norm in {"owner", "admin", "manager", "planner"} else "viewer"
    label = (user.name or (user.email.split("@")[0] if user.email else "User")).strip()
    ws = Workspace(
        name=f"{label}'s Workspace",
        owner_user_id=user.id,
    )
    db.add(ws)
    db.flush()
    db.add(
        WorkspaceMember(
            workspace_id=ws.id,
            user_id=user.id,
            role=ws_role,
        )
    )
    return ws


def verify_workspace_permission(
    db: Session,
    auth_context: Optional[TrustedAuthContext],
    workspace_id: str,
    required_permission: str = "projects:create",
) -> WorkspaceMember:
    """Verify user has active membership and required permission in `workspace_id`."""
    if auth_context is None or not auth_context.user_id:
        raise AuthorizationError("Access denied: missing authenticated context.")

    user = db.query(User).filter(User.id == auth_context.user_id).first()
    if not user:
        raise AuthorizationError("Access denied: authenticated user not found in database.")

    if not workspace_id or not str(workspace_id).strip():
        raise AuthorizationError("Access denied: missing workspace identifier.")

    member = (
        db.query(WorkspaceMember)
        .filter(
            WorkspaceMember.workspace_id == workspace_id,
            WorkspaceMember.user_id == auth_context.user_id,
        )
        .first()
    )
    if not member:
        raise AuthorizationError(
            "Access denied: user does not hold verified membership in the target workspace."
        )

    perms = get_member_permissions(member)
    if required_permission not in perms and "*" not in perms:
        raise AuthorizationError(
            f"Access denied: workspace role '{member.role}' lacks '{required_permission}' permission."
        )
    return member


def resolve_workspace_for_project_creation(
    db: Session,
    auth_context: Optional[TrustedAuthContext],
    requested_workspace_id: Optional[str] = None,
) -> str:
    """
    Resolve and authorize a workspace_id for project draft / creation from verified
    database `workspace_members` records. Never trusts LLM-supplied workspace IDs.
    """
    if auth_context is None or not auth_context.user_id:
        raise AuthorizationError("Access denied: missing authenticated context.")

    user = db.query(User).filter(User.id == auth_context.user_id).first()
    if not user:
        raise AuthorizationError("Access denied: authenticated user not found in database.")

    if requested_workspace_id and str(requested_workspace_id).strip():
        member = verify_workspace_permission(
            db,
            auth_context,
            str(requested_workspace_id).strip(),
            required_permission="projects:create",
        )
        return member.workspace_id

    memberships = (
        db.query(WorkspaceMember)
        .filter(WorkspaceMember.user_id == auth_context.user_id)
        .order_by(WorkspaceMember.created_at.asc())
        .all()
    )
    if not memberships:
        raise AuthorizationError(
            "Access denied: user has no verified membership in any workspaces. "
            "Project creation requires an authorized workspace membership."
        )

    for m in memberships:
        perms = get_member_permissions(m)
        if "projects:create" in perms or "*" in perms:
            return m.workspace_id

    raise AuthorizationError(
        "Access denied: your workspace role does not have 'projects:create' permission."
    )


def get_authorized_project_ids(
    db: Session,
    auth_context: Optional[TrustedAuthContext],
    project_id: Optional[str] = None,
) -> List[str]:
    """
    Determine which projects `auth_context.user_id` is authorized to access via verified
    workspace membership (`workspaces` + `workspace_members` + non-null `projects.workspace_id`).

    Fail-Closed Behavior:
    - Does NOT assume User.role == 'admin' has global access.
    - Does NOT allow NULL-workspace / seeded projects by default.
    - Requires at least one verified `WorkspaceMember` record for `auth_context.user_id`.
    """
    if auth_context is None or not auth_context.user_id:
        raise AuthorizationError("Access denied: missing authenticated context.")

    user = db.query(User).filter(User.id == auth_context.user_id).first()
    if not user:
        raise AuthorizationError("Access denied: authenticated user not found in database.")

    has_workspace_fk = hasattr(Project, "workspace_id")
    if not has_workspace_fk:
        raise AuthorizationError(WORKSPACE_SCHEMA_GAP_MESSAGE)

    memberships = (
        db.query(WorkspaceMember)
        .filter(WorkspaceMember.user_id == auth_context.user_id)
        .all()
    )
    if not memberships:
        raise AuthorizationError(WORKSPACE_SCHEMA_GAP_MESSAGE)

    allowed_ws_ids = {
        m.workspace_id
        for m in memberships
        if "projects:read" in get_member_permissions(m) or "*" in get_member_permissions(m)
    }
    if not allowed_ws_ids:
        raise AuthorizationError("Access denied: no readable workspaces for this user.")

    if project_id:
        proj = db.query(Project).filter(Project.id == project_id).first()
        if not proj or not getattr(proj, "workspace_id", None):
            raise AuthorizationError(WORKSPACE_SCHEMA_GAP_MESSAGE)
        if proj.workspace_id not in allowed_ws_ids:
            raise AuthorizationError("Access denied: project belongs to an unauthorized workspace.")
        return [proj.id]

    rows = (
        db.query(Project.id)
        .filter(
            Project.workspace_id.isnot(None),
            Project.workspace_id.in_(list(allowed_ws_ids)),
        )
        .all()
    )
    return [r[0] for r in rows]
