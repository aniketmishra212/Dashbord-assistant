"""Authentication, refresh token rotation, organization, RBAC, API key, and audit routes."""

from __future__ import annotations

import re
import uuid
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app.api.deps import AuthContext, get_auth_context, get_current_user, require_role, require_scope
from app.core.config import get_settings
from app.core.rate_limit import check_login_account_lockout, record_login_failure, reset_login_failures
from app.core.security import (
    VALID_API_KEY_SCOPES,
    create_access_token,
    generate_opaque_token,
    hash_password,
    hash_token,
    validate_password_strength,
    verify_password,
)
from app.db.models import (
    APIKey,
    AuditLog,
    Organization,
    OrganizationMember,
    RefreshToken,
    ShareLink,
    User,
    Workspace,
)
from app.db.session import get_db, set_tenant_context
from app.schemas.common import (
    CreateAPIKeyRequest,
    CreateOrgRequest,
    InviteMemberRequest,
    LoginRequest,
    OrgSummary,
    PasswordResetConfirmRequest,
    PasswordResetRequest,
    RefreshRequest,
    RegisterRequest,
    SwitchOrgRequest,
    TokenResponse,
    UpdateMemberRoleRequest,
    UpdateProfileRequest,
    UserResponse,
    VerifyEmailRequest,
)
from app.services.audit import record_audit_event
from app.services.email import email_service

router = APIRouter(prefix="/auth", tags=["auth"])


def _slugify(name: str) -> str:
    base = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:48] or "workspace"
    return f"{base}-{uuid.uuid4().hex[:6]}"


def _build_user_response(db: Session, user: User, active_org_id: uuid.UUID | None = None) -> UserResponse:
    rows = db.execute(
        select(OrganizationMember, Organization)
        .join(Organization, Organization.id == OrganizationMember.organization_id)
        .where(OrganizationMember.user_id == user.id)
        .order_by(OrganizationMember.created_at.asc())
    ).all()

    orgs: list[OrgSummary] = []
    active_role: str | None = None
    resolved_org_id = active_org_id
    for membership, org in rows:
        set_tenant_context(db, org.id)
        ws = db.execute(
            select(Workspace).where(Workspace.organization_id == org.id).order_by(Workspace.is_default.desc())
        ).scalars().first()
        orgs.append(
            OrgSummary(
                id=org.id,
                name=org.name,
                slug=org.slug,
                plan_tier=org.plan_tier,
                role=membership.role,
                workspace_id=ws.id if ws else None,
            )
        )
        if resolved_org_id is None:
            resolved_org_id = org.id
        if org.id == resolved_org_id:
            active_role = membership.role

    if resolved_org_id:
        set_tenant_context(db, resolved_org_id)

    return UserResponse(
        id=user.id,
        email=user.email,
        full_name=user.full_name,
        email_verified=user.email_verified,
        is_active=user.is_active,
        created_at=user.created_at,
        active_organization_id=resolved_org_id,
        active_role=active_role,
        organizations=orgs,
    )


def _issue_session_tokens(
    db: Session,
    user: User,
    org_id: uuid.UUID,
    role: str,
    request: Request,
    family_id: uuid.UUID | None = None,
) -> tuple[str, datetime, str, RefreshToken]:
    settings = get_settings()
    access_token, exp = create_access_token(
        subject_user_id=str(user.id),
        email=user.email,
        org_id=str(org_id),
        role=role,
    )
    raw_refresh = generate_opaque_token(40)
    rf = RefreshToken(
        user_id=user.id,
        organization_id=org_id,
        family_id=family_id or uuid.uuid4(),
        token_hash=hash_token(raw_refresh),
        expires_at=datetime.now(timezone.utc) + timedelta(days=settings.refresh_token_expire_days),
        ip_address=(request.client.host if request.client else None),
        user_agent=(request.headers.get("user-agent") or "")[:300],
    )
    db.add(rf)
    db.flush()
    return access_token, exp, raw_refresh, rf


@router.post("/register", response_model=TokenResponse, status_code=status.HTTP_201_CREATED)
def register(payload: RegisterRequest, request: Request, db: Session = Depends(get_db)):
    settings = get_settings()
    email = payload.email.lower().strip()
    pw_errors = validate_password_strength(payload.password)
    if pw_errors:
        raise HTTPException(status_code=400, detail=" ".join(pw_errors))

    existing = db.execute(select(User).where(func.lower(User.email) == email)).scalar_one_or_none()
    if existing:
        raise HTTPException(status_code=409, detail="An account with this email already exists")

    verify_token = generate_opaque_token(32)
    user = User(
        email=email,
        password_hash=hash_password(payload.password),
        full_name=payload.full_name.strip(),
        email_verified=False,
        email_verification_token_hash=hash_token(verify_token),
        last_login_at=datetime.now(timezone.utc),
    )
    db.add(user)
    db.flush()

    org_name = (payload.organization_name or f"{payload.full_name.strip().split()[0]}'s Workspace").strip()
    org = Organization(
        name=org_name,
        slug=_slugify(org_name),
        plan_tier="free",
        resource_limits={
            "max_upload_mb": settings.max_upload_mb,
            "max_rows": settings.max_rows,
            "max_concurrent_jobs": settings.max_concurrent_jobs_per_org,
        },
        created_by=user.id,
    )
    db.add(org)
    db.flush()

    member = OrganizationMember(organization_id=org.id, user_id=user.id, role="owner", invited_by=user.id)
    db.add(member)

    set_tenant_context(db, org.id)
    workspace = Workspace(
        organization_id=org.id,
        name="Default Workspace",
        description="Primary analytics workspace",
        is_default=True,
        created_by=user.id,
    )
    db.add(workspace)
    db.flush()

    access_token, exp, raw_refresh, _ = _issue_session_tokens(db, user, org.id, "owner", request)
    record_audit_event(
        db,
        action="auth.register",
        resource_type="user",
        resource_id=user.id,
        organization_id=org.id,
        user_id=user.id,
        request=request,
    )
    db.commit()

    email_service.send_verification_email(user.email, user.full_name, verify_token)
    user_resp = _build_user_response(db, user, active_org_id=org.id)
    return TokenResponse(
        access_token=access_token,
        refresh_token=raw_refresh,
        expires_at=exp,
        user=user_resp,
        dev_verification_token=verify_token if settings.app_env != "production" else None,
    )


@router.post("/login", response_model=TokenResponse)
def login(payload: LoginRequest, request: Request, db: Session = Depends(get_db)):
    email = payload.email.lower().strip()
    blocked, retry_after = check_login_account_lockout(email)
    if blocked:
        raise HTTPException(
            status_code=429,
            detail="Too many failed login attempts for this account. Please try again later.",
            headers={"Retry-After": str(retry_after)},
        )

    user = db.execute(select(User).where(func.lower(User.email) == email)).scalar_one_or_none()
    if not user or not user.is_active or user.deleted_at is not None or not verify_password(payload.password, user.password_hash):
        record_login_failure(email)
        record_audit_event(
            db,
            action="auth.login_failed",
            resource_type="user",
            resource_id=email,
            request=request,
            metadata={"reason": "invalid_credentials"},
        )
        db.commit()
        raise HTTPException(status_code=401, detail="Invalid email or password")

    reset_login_failures(email)
    membership = db.execute(
        select(OrganizationMember).where(OrganizationMember.user_id == user.id).order_by(OrganizationMember.created_at.asc())
    ).scalars().first()
    if not membership:
        raise HTTPException(status_code=403, detail="Account has no active organization membership")

    set_tenant_context(db, membership.organization_id)
    user.last_login_at = datetime.now(timezone.utc)
    access_token, exp, raw_refresh, _ = _issue_session_tokens(db, user, membership.organization_id, membership.role, request)
    record_audit_event(
        db,
        action="auth.login",
        resource_type="user",
        resource_id=user.id,
        organization_id=membership.organization_id,
        user_id=user.id,
        request=request,
    )
    db.commit()

    return TokenResponse(
        access_token=access_token,
        refresh_token=raw_refresh,
        expires_at=exp,
        user=_build_user_response(db, user, active_org_id=membership.organization_id),
    )


@router.post("/refresh", response_model=TokenResponse)
def refresh_tokens(payload: RefreshRequest, request: Request, db: Session = Depends(get_db)):
    token_hash = hash_token(payload.refresh_token)
    existing = db.execute(select(RefreshToken).where(RefreshToken.token_hash == token_hash)).scalar_one_or_none()
    if not existing:
        raise HTTPException(status_code=401, detail="Invalid refresh token")

    now = datetime.now(timezone.utc)
    if existing.revoked_at is not None:
        db.execute(
            update(RefreshToken)
            .where(RefreshToken.family_id == existing.family_id, RefreshToken.revoked_at.is_(None))
            .values(revoked_at=now)
        )
        record_audit_event(
            db,
            action="auth.refresh_replay_detected",
            resource_type="refresh_token",
            resource_id=existing.family_id,
            user_id=existing.user_id,
            request=request,
        )
        db.commit()
        raise HTTPException(status_code=401, detail="Session invalidated due to token reuse")

    if existing.expires_at < now:
        existing.revoked_at = now
        db.commit()
        raise HTTPException(status_code=401, detail="Refresh token expired")

    user = db.get(User, existing.user_id)
    if not user or not user.is_active or user.deleted_at is not None:
        raise HTTPException(status_code=401, detail="Account unavailable")

    membership = None
    if existing.organization_id:
        membership = db.execute(
            select(OrganizationMember).where(
                OrganizationMember.user_id == user.id,
                OrganizationMember.organization_id == existing.organization_id,
            )
        ).scalar_one_or_none()
    if not membership:
        membership = db.execute(
            select(OrganizationMember).where(OrganizationMember.user_id == user.id).order_by(OrganizationMember.created_at.asc())
        ).scalars().first()
    if not membership:
        raise HTTPException(status_code=403, detail="No active organization")

    set_tenant_context(db, membership.organization_id)
    access_token, exp, new_raw, new_rf = _issue_session_tokens(
        db, user, membership.organization_id, membership.role, request, family_id=existing.family_id
    )
    existing.revoked_at = now
    existing.replaced_by_id = new_rf.id
    db.commit()

    return TokenResponse(
        access_token=access_token,
        refresh_token=new_raw,
        expires_at=exp,
        user=_build_user_response(db, user, active_org_id=membership.organization_id),
    )


@router.post("/logout")
def logout(payload: RefreshRequest, request: Request, db: Session = Depends(get_db)):
    token_hash = hash_token(payload.refresh_token)
    existing = db.execute(select(RefreshToken).where(RefreshToken.token_hash == token_hash)).scalar_one_or_none()
    if existing and existing.revoked_at is None:
        db.execute(
            update(RefreshToken)
            .where(RefreshToken.family_id == existing.family_id, RefreshToken.revoked_at.is_(None))
            .values(revoked_at=datetime.now(timezone.utc))
        )
        record_audit_event(
            db,
            action="auth.logout",
            resource_type="user",
            resource_id=existing.user_id,
            user_id=existing.user_id,
            request=request,
        )
        db.commit()
    return {"message": "Signed out successfully"}


@router.post("/verify-email")
def verify_email(payload: VerifyEmailRequest, request: Request, db: Session = Depends(get_db)):
    tok_hash = hash_token(payload.token)
    user = db.execute(select(User).where(User.email_verification_token_hash == tok_hash)).scalar_one_or_none()
    if not user:
        raise HTTPException(status_code=400, detail="Invalid or already-used verification token")
    user.email_verified = True
    user.email_verification_token_hash = None
    record_audit_event(db, action="auth.email_verified", resource_type="user", resource_id=user.id, user_id=user.id, request=request)
    db.commit()
    return {"message": "Email verified successfully"}


@router.post("/password-reset/request")
def request_password_reset(payload: PasswordResetRequest, request: Request, db: Session = Depends(get_db)):
    settings = get_settings()
    email = payload.email.lower().strip()
    user = db.execute(select(User).where(func.lower(User.email) == email)).scalar_one_or_none()
    dev_token = None
    if user and user.is_active and user.deleted_at is None:
        raw_token = generate_opaque_token(32)
        user.password_reset_token_hash = hash_token(raw_token)
        user.password_reset_expires_at = datetime.now(timezone.utc) + timedelta(hours=1)
        record_audit_event(db, action="auth.password_reset_requested", resource_type="user", resource_id=user.id, user_id=user.id, request=request)
        db.commit()
        email_service.send_password_reset_email(user.email, user.full_name, raw_token)
        if settings.app_env != "production":
            dev_token = raw_token
    # Always return generic message to prevent email enumeration
    resp: dict = {"message": "If an account exists for that email, a password reset link has been sent."}
    if dev_token:
        resp["dev_reset_token"] = dev_token
    return resp


@router.post("/password-reset/confirm")
def confirm_password_reset(payload: PasswordResetConfirmRequest, request: Request, db: Session = Depends(get_db)):
    pw_errors = validate_password_strength(payload.new_password)
    if pw_errors:
        raise HTTPException(status_code=400, detail=" ".join(pw_errors))

    tok_hash = hash_token(payload.token)
    user = db.execute(select(User).where(User.password_reset_token_hash == tok_hash)).scalar_one_or_none()
    if not user or not user.password_reset_expires_at or user.password_reset_expires_at < datetime.now(timezone.utc):
        raise HTTPException(status_code=400, detail="Invalid or expired password reset token")

    user.password_hash = hash_password(payload.new_password)
    user.password_reset_token_hash = None
    user.password_reset_expires_at = None
    # Revoke all active refresh tokens on password reset
    db.execute(
        update(RefreshToken)
        .where(RefreshToken.user_id == user.id, RefreshToken.revoked_at.is_(None))
        .values(revoked_at=datetime.now(timezone.utc))
    )
    record_audit_event(db, action="auth.password_reset_completed", resource_type="user", resource_id=user.id, user_id=user.id, request=request)
    db.commit()
    return {"message": "Password updated. Please sign in with your new password."}


@router.get("/me", response_model=UserResponse)
def get_me(ctx: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db)):
    return _build_user_response(db, ctx.user, active_org_id=ctx.organization.id)


@router.patch("/me", response_model=UserResponse)
def update_me(payload: UpdateProfileRequest, request: Request, ctx: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db)):
    ctx.user.full_name = payload.full_name.strip()
    record_audit_event(
        db,
        action="user.profile_updated",
        resource_type="user",
        resource_id=ctx.user.id,
        organization_id=ctx.organization.id,
        user_id=ctx.user.id,
        request=request,
    )
    db.commit()
    return _build_user_response(db, ctx.user, active_org_id=ctx.organization.id)


@router.delete("/me")
def delete_account(request: Request, ctx: AuthContext = Depends(require_role("viewer")), db: Session = Depends(get_db)):
    now = datetime.now(timezone.utc)
    ctx.user.is_active = False
    ctx.user.deleted_at = now
    ctx.user.email = f"deleted_{ctx.user.id.hex[:12]}@deleted.local"
    db.execute(
        update(RefreshToken)
        .where(RefreshToken.user_id == ctx.user.id, RefreshToken.revoked_at.is_(None))
        .values(revoked_at=now)
    )
    # Revoke active API keys and share links created by this user across their org memberships
    member_orgs = db.execute(
        select(OrganizationMember.organization_id).where(OrganizationMember.user_id == ctx.user.id)
    ).scalars().all()
    for oid in member_orgs:
        set_tenant_context(db, oid)
        db.execute(update(APIKey).where(APIKey.user_id == ctx.user.id, APIKey.revoked_at.is_(None)).values(revoked_at=now))
        db.execute(update(ShareLink).where(ShareLink.created_by == ctx.user.id, ShareLink.revoked_at.is_(None)).values(revoked_at=now))
    set_tenant_context(db, ctx.organization.id)
    record_audit_event(
        db,
        action="user.account_deleted",
        resource_type="user",
        resource_id=ctx.user.id,
        organization_id=ctx.organization.id,
        user_id=ctx.user.id,
        request=request,
    )
    db.commit()
    return {"message": "Account deactivated and active sessions, API keys, and share links revoked"}


@router.post("/switch-org", response_model=TokenResponse)
def switch_organization(payload: SwitchOrgRequest, request: Request, user_meta=Depends(get_current_user), db: Session = Depends(get_db)):
    user, _ = user_meta
    membership = db.execute(
        select(OrganizationMember).where(
            OrganizationMember.user_id == user.id,
            OrganizationMember.organization_id == payload.organization_id,
        )
    ).scalar_one_or_none()
    if not membership:
        raise HTTPException(status_code=403, detail="Not a member of that organization")
    set_tenant_context(db, membership.organization_id)
    access_token, exp, raw_refresh, _ = _issue_session_tokens(db, user, membership.organization_id, membership.role, request)
    db.commit()
    return TokenResponse(
        access_token=access_token,
        refresh_token=raw_refresh,
        expires_at=exp,
        user=_build_user_response(db, user, active_org_id=membership.organization_id),
    )


@router.post("/organizations", response_model=OrgSummary, status_code=201)
def create_organization(payload: CreateOrgRequest, request: Request, ctx: AuthContext = Depends(require_scope("write:org", "viewer")), db: Session = Depends(get_db)):
    settings = get_settings()
    org = Organization(
        name=payload.name.strip(),
        slug=_slugify(payload.name),
        plan_tier="free",
        resource_limits={
            "max_upload_mb": settings.max_upload_mb,
            "max_rows": settings.max_rows,
            "max_concurrent_jobs": settings.max_concurrent_jobs_per_org,
        },
        created_by=ctx.user.id,
    )
    db.add(org)
    db.flush()
    db.add(OrganizationMember(organization_id=org.id, user_id=ctx.user.id, role="owner", invited_by=ctx.user.id))
    set_tenant_context(db, org.id)
    ws = Workspace(organization_id=org.id, name="Default Workspace", is_default=True, created_by=ctx.user.id)
    db.add(ws)
    record_audit_event(
        db, action="org.created", resource_type="organization", resource_id=org.id, organization_id=org.id, user_id=ctx.user.id, request=request
    )
    db.commit()
    return OrgSummary(id=org.id, name=org.name, slug=org.slug, plan_tier=org.plan_tier, role="owner", workspace_id=ws.id)


@router.get("/organizations/members")
def list_members(ctx: AuthContext = Depends(require_scope("read:org", "viewer")), db: Session = Depends(get_db)):
    rows = db.execute(
        select(OrganizationMember, User)
        .join(User, User.id == OrganizationMember.user_id)
        .where(OrganizationMember.organization_id == ctx.organization.id)
        .order_by(OrganizationMember.created_at.asc())
    ).all()
    return [
        {
            "id": str(m.id),
            "user_id": str(u.id),
            "email": u.email,
            "full_name": u.full_name,
            "role": m.role,
            "created_at": m.created_at.isoformat(),
        }
        for m, u in rows
    ]


@router.post("/organizations/members", status_code=201)
def add_member(
    payload: InviteMemberRequest,
    request: Request,
    ctx: AuthContext = Depends(require_scope("write:org", "admin")),
    db: Session = Depends(get_db),
):
    target_user = db.execute(select(User).where(func.lower(User.email) == payload.email.lower().strip())).scalar_one_or_none()
    if not target_user or not target_user.is_active:
        raise HTTPException(status_code=400, detail="Unable to add member with the provided email address.")
    existing = db.execute(
        select(OrganizationMember).where(
            OrganizationMember.organization_id == ctx.organization.id,
            OrganizationMember.user_id == target_user.id,
        )
    ).scalar_one_or_none()
    if existing:
        raise HTTPException(status_code=409, detail="User is already a member of this organization")
    member = OrganizationMember(
        organization_id=ctx.organization.id,
        user_id=target_user.id,
        role=payload.role,
        invited_by=ctx.user.id,
    )
    db.add(member)
    record_audit_event(
        db,
        action="org.member_added",
        resource_type="organization_member",
        resource_id=target_user.id,
        organization_id=ctx.organization.id,
        user_id=ctx.user.id,
        request=request,
        metadata={"role": payload.role, "member_email": target_user.email},
    )
    db.commit()
    return {"id": str(member.id), "user_id": str(target_user.id), "email": target_user.email, "role": member.role}


@router.patch("/organizations/members/{member_id}")
def update_member_role(
    member_id: uuid.UUID,
    payload: UpdateMemberRoleRequest,
    request: Request,
    ctx: AuthContext = Depends(require_scope("write:org", "admin")),
    db: Session = Depends(get_db),
):
    member = db.execute(
        select(OrganizationMember).where(
            OrganizationMember.id == member_id,
            OrganizationMember.organization_id == ctx.organization.id,
        )
    ).scalar_one_or_none()
    if not member:
        raise HTTPException(status_code=404, detail="Member not found")
    if member.role == "owner":
        raise HTTPException(status_code=400, detail="Cannot change owner role")
    member.role = payload.role
    record_audit_event(
        db,
        action="org.member_role_updated",
        resource_type="organization_member",
        resource_id=member.id,
        organization_id=ctx.organization.id,
        user_id=ctx.user.id,
        request=request,
        metadata={"new_role": payload.role},
    )
    db.commit()
    return {"id": str(member.id), "role": member.role}


@router.delete("/organizations/members/{member_id}")
def remove_member(
    member_id: uuid.UUID,
    request: Request,
    ctx: AuthContext = Depends(require_scope("write:org", "admin")),
    db: Session = Depends(get_db),
):
    member = db.execute(
        select(OrganizationMember).where(
            OrganizationMember.id == member_id,
            OrganizationMember.organization_id == ctx.organization.id,
        )
    ).scalar_one_or_none()
    if not member:
        raise HTTPException(status_code=404, detail="Member not found")
    if member.role == "owner":
        raise HTTPException(status_code=400, detail="Cannot remove organization owner")
    # Revoke any API keys created by the removed member in this organization
    db.execute(
        update(APIKey)
        .where(APIKey.organization_id == ctx.organization.id, APIKey.user_id == member.user_id, APIKey.revoked_at.is_(None))
        .values(revoked_at=datetime.now(timezone.utc))
    )
    record_audit_event(
        db,
        action="org.member_removed",
        resource_type="organization_member",
        resource_id=member.user_id,
        organization_id=ctx.organization.id,
        user_id=ctx.user.id,
        request=request,
    )
    db.delete(member)
    db.commit()
    return {"message": "Member removed"}


@router.get("/api-keys")
def list_api_keys(ctx: AuthContext = Depends(require_role("admin")), db: Session = Depends(get_db)):
    keys = db.execute(
        select(APIKey).where(APIKey.organization_id == ctx.organization.id).order_by(APIKey.created_at.desc())
    ).scalars().all()
    return [
        {
            "id": str(k.id),
            "name": k.name,
            "key_prefix": k.key_prefix,
            "scopes": k.scopes,
            "last_used_at": k.last_used_at.isoformat() if k.last_used_at else None,
            "expires_at": k.expires_at.isoformat() if k.expires_at else None,
            "revoked_at": k.revoked_at.isoformat() if k.revoked_at else None,
            "created_at": k.created_at.isoformat(),
        }
        for k in keys
    ]


@router.post("/api-keys", status_code=201)
def create_api_key(
    payload: CreateAPIKeyRequest,
    request: Request,
    ctx: AuthContext = Depends(require_role("admin")),
    db: Session = Depends(get_db),
):
    invalid_scopes = [s for s in payload.scopes if s not in VALID_API_KEY_SCOPES]
    if invalid_scopes or not payload.scopes:
        raise HTTPException(
            status_code=400,
            detail=f"Invalid or empty API key scope(s): {invalid_scopes}. Allowed: {sorted(VALID_API_KEY_SCOPES)}",
        )
    raw_key = f"dv_{generate_opaque_token(28)}"
    expires_at = datetime.now(timezone.utc) + timedelta(days=payload.expires_days) if payload.expires_days else None
    key = APIKey(
        organization_id=ctx.organization.id,
        user_id=ctx.user.id,
        name=payload.name.strip(),
        key_prefix=raw_key[:10],
        key_hash=hash_token(raw_key),
        scopes=sorted(set(payload.scopes)),
        expires_at=expires_at,
    )
    db.add(key)
    record_audit_event(
        db,
        action="api_key.created",
        resource_type="api_key",
        resource_id=key.name,
        organization_id=ctx.organization.id,
        user_id=ctx.user.id,
        request=request,
        metadata={"scopes": key.scopes},
    )
    db.commit()
    return {
        "id": str(key.id),
        "name": key.name,
        "key_prefix": key.key_prefix,
        "scopes": key.scopes,
        "api_key": raw_key,
        "expires_at": expires_at.isoformat() if expires_at else None,
    }


@router.delete("/api-keys/{key_id}")
def revoke_api_key(
    key_id: uuid.UUID,
    request: Request,
    ctx: AuthContext = Depends(require_role("admin")),
    db: Session = Depends(get_db),
):
    key = db.execute(select(APIKey).where(APIKey.id == key_id, APIKey.organization_id == ctx.organization.id)).scalar_one_or_none()
    if not key:
        raise HTTPException(status_code=404, detail="API key not found")
    key.revoked_at = datetime.now(timezone.utc)
    record_audit_event(
        db, action="api_key.revoked", resource_type="api_key", resource_id=key.id, organization_id=ctx.organization.id, user_id=ctx.user.id, request=request
    )
    db.commit()
    return {"message": "API key revoked"}


@router.get("/audit-logs")
def list_audit_logs(
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    ctx: AuthContext = Depends(require_scope("read:audit_logs", "admin")),
    db: Session = Depends(get_db),
):
    rows = db.execute(
        select(AuditLog)
        .where(AuditLog.organization_id == ctx.organization.id)
        .order_by(AuditLog.created_at.desc())
        .offset(offset)
        .limit(limit)
    ).scalars().all()
    return [
        {
            "id": str(r.id),
            "action": r.action,
            "resource_type": r.resource_type,
            "resource_id": r.resource_id,
            "user_id": str(r.user_id) if r.user_id else None,
            "ip_address": r.ip_address,
            "metadata": r.metadata_json,
            "created_at": r.created_at.isoformat(),
        }
        for r in rows
    ]
