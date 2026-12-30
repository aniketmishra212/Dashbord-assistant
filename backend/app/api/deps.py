"""FastAPI dependencies for authentication, API key scope enforcement, RBAC, and PostgreSQL RLS tenant binding."""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone

import jwt
from fastapi import Depends, Header, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.security import VALID_API_KEY_SCOPES, decode_access_token, has_role, hash_token
from app.db.models import APIKey, Organization, OrganizationMember, User, Workspace
from app.db.session import get_db, set_tenant_context, set_user_context


@dataclass
class AuthContext:
    user: User
    organization: Organization
    workspace: Workspace | None
    role: str
    auth_method: str = "jwt"
    api_key_id: uuid.UUID | None = None
    api_key_scopes: frozenset[str] = field(default_factory=frozenset)


def enforce_api_key_scope(ctx: AuthContext, required_scope: str) -> None:
    """Default-deny API key scope enforcement.

    JWT sessions are governed by RBAC roles; API keys MUST satisfy BOTH
    their owner's RBAC role AND explicitly carry the required scope.
    """
    if ctx.auth_method != "api_key":
        return
    if not required_scope or required_scope not in VALID_API_KEY_SCOPES:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Operation is not permitted with an API key.",
        )
    if not ctx.api_key_scopes or required_scope not in ctx.api_key_scopes:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"API key lacks required scope '{required_scope}'.",
        )


def get_current_user(
    authorization: str | None = Header(default=None),
    x_api_key: str | None = Header(default=None),
    db: Session = Depends(get_db),
) -> tuple[User, dict]:
    if authorization and authorization.lower().startswith("bearer "):
        raw_token = authorization.split(" ", 1)[1].strip()
        try:
            payload = decode_access_token(raw_token)
        except jwt.ExpiredSignatureError:
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Access token expired")
        except jwt.InvalidTokenError:
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid access token")

        try:
            user_id = uuid.UUID(payload["sub"])
        except (ValueError, KeyError):
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid access token subject")
        user = db.get(User, user_id)
        if not user or not user.is_active or user.deleted_at is not None:
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Account unavailable")
        set_user_context(db, user.id)
        return user, {"method": "jwt", "org_id": payload.get("org")}

    if x_api_key:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="API keys cannot access user-session endpoints",
        )

    raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Authentication required")


def get_auth_context(
    request: Request,
    authorization: str | None = Header(default=None),
    x_organization_id: str | None = Header(default=None),
    x_api_key: str | None = Header(default=None),
    db: Session = Depends(get_db),
) -> AuthContext:
    """Authenticate caller, verify organization membership, and bind PostgreSQL RLS context."""
    # Path 1: API key authentication
    if x_api_key and not authorization:
        if not x_organization_id:
            raise HTTPException(status_code=401, detail="X-Organization-Id header required with API key")
        try:
            org_uuid = uuid.UUID(x_organization_id)
        except ValueError:
            raise HTTPException(status_code=400, detail="Invalid X-Organization-Id")
        set_tenant_context(db, org_uuid)
        key_hash = hash_token(x_api_key.strip())
        api_key = db.execute(
            select(APIKey).where(
                APIKey.key_hash == key_hash,
                APIKey.organization_id == org_uuid,
                APIKey.revoked_at.is_(None),
            )
        ).scalar_one_or_none()
        if not api_key:
            raise HTTPException(status_code=401, detail="Invalid API key")
        if api_key.expires_at and api_key.expires_at < datetime.now(timezone.utc):
            raise HTTPException(status_code=401, detail="API key expired")
        user = db.get(User, api_key.user_id)
        org = db.get(Organization, api_key.organization_id)
        if not user or not user.is_active or user.deleted_at is not None or not org:
            raise HTTPException(status_code=401, detail="API key owner unavailable")
        membership = db.execute(
            select(OrganizationMember).where(
                OrganizationMember.organization_id == org.id,
                OrganizationMember.user_id == user.id,
            )
        ).scalar_one_or_none()
        if not membership:
            raise HTTPException(status_code=403, detail="Organization membership revoked")
        raw_scopes = api_key.scopes if isinstance(api_key.scopes, list) else []
        valid_scopes = frozenset(s for s in raw_scopes if isinstance(s, str) and s in VALID_API_KEY_SCOPES)
        api_key.last_used_at = datetime.now(timezone.utc)
        db.commit()
        set_tenant_context(db, org.id)
        set_user_context(db, user.id)
        ws = db.execute(
            select(Workspace).where(Workspace.organization_id == org.id).order_by(Workspace.is_default.desc(), Workspace.created_at.asc())
        ).scalars().first()
        request.state.user_id = str(user.id)
        request.state.organization_id = str(org.id)
        return AuthContext(
            user=user,
            organization=org,
            workspace=ws,
            role=membership.role,
            auth_method="api_key",
            api_key_id=api_key.id,
            api_key_scopes=valid_scopes,
        )

    # Path 2: JWT Bearer authentication
    user, meta = get_current_user(authorization=authorization, x_api_key=None, db=db)

    target_org_id: uuid.UUID | None = None
    if x_organization_id:
        try:
            target_org_id = uuid.UUID(x_organization_id)
        except ValueError:
            raise HTTPException(status_code=400, detail="Invalid X-Organization-Id")
    elif meta.get("org_id"):
        try:
            target_org_id = uuid.UUID(meta["org_id"])
        except ValueError:
            target_org_id = None

    membership_query = select(OrganizationMember).where(OrganizationMember.user_id == user.id)
    if target_org_id:
        membership = db.execute(
            membership_query.where(OrganizationMember.organization_id == target_org_id)
        ).scalar_one_or_none()
        if not membership:
            raise HTTPException(status_code=403, detail="You do not belong to the requested organization")
    else:
        membership = db.execute(membership_query.order_by(OrganizationMember.created_at.asc())).scalars().first()
        if not membership:
            raise HTTPException(status_code=403, detail="No organization membership found for this account")

    org = db.get(Organization, membership.organization_id)
    if not org:
        raise HTTPException(status_code=404, detail="Organization not found")

    set_tenant_context(db, org.id)
    set_user_context(db, user.id)

    ws = db.execute(
        select(Workspace).where(Workspace.organization_id == org.id).order_by(Workspace.is_default.desc(), Workspace.created_at.asc())
    ).scalars().first()

    request.state.user_id = str(user.id)
    request.state.organization_id = str(org.id)
    return AuthContext(user=user, organization=org, workspace=ws, role=membership.role, auth_method="jwt")


def require_role(minimum_role: str):
    """Require minimum RBAC role; rejects API keys by default unless require_scope is used."""
    def _checker(ctx: AuthContext = Depends(get_auth_context)) -> AuthContext:
        if ctx.auth_method == "api_key":
            # Default-deny: endpoints using only require_role() are forbidden to API keys
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="This operation requires a user session and is not permitted via API key.",
            )
        if not has_role(ctx.role, minimum_role):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Requires '{minimum_role}' role or higher (current role: '{ctx.role}')",
            )
        return ctx

    return _checker


def require_scope(required_scope: str, minimum_role: str = "viewer"):
    """Require BOTH minimum RBAC role AND (for API keys) explicit scope membership."""
    def _checker(ctx: AuthContext = Depends(get_auth_context)) -> AuthContext:
        if not has_role(ctx.role, minimum_role):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Requires '{minimum_role}' role or higher (current role: '{ctx.role}')",
            )
        enforce_api_key_scope(ctx, required_scope)
        return ctx

    return _checker
