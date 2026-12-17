import logging
from datetime import datetime
from urllib.parse import urlencode

from fastapi import APIRouter, Query, Response, status
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ...config import get_settings
from ...db.models import Organization, User
from ...security import passwords, tokens
from ..deps import CurrentUser, SessionDep
from ..errors import ApiError, Conflict, Unauthorized, WrongPassword
from ..services import google_oauth

router = APIRouter(prefix="/auth", tags=["auth"])
logger = logging.getLogger(__name__)


class SignupRequest(BaseModel):
    email: EmailStr
    password: str = Field(min_length=10, max_length=200)
    display_name: str | None = Field(default=None, max_length=120)
    organization_name: str | None = Field(default=None, max_length=160)


class LoginRequest(BaseModel):
    email: EmailStr
    password: str = Field(max_length=200)


class RefreshRequest(BaseModel):
    refresh_token: str


class UserPayload(BaseModel):
    id: str
    email: str
    display_name: str | None
    avatar_url: str | None = None
    locale: str
    has_password: bool = True


class TokenPayload(BaseModel):
    access_token: str
    refresh_token: str
    token_type: str = "bearer"
    user: UserPayload


class ProfileUpdate(BaseModel):
    display_name: str | None = Field(default=None, max_length=120)
    locale: str | None = Field(default=None, min_length=2, max_length=10)


class PasswordChange(BaseModel):
    # Accounts created through Google have no password yet and set their first one.
    current_password: str | None = Field(default=None, max_length=200)
    new_password: str = Field(min_length=10, max_length=200)


class OrganizationPayload(BaseModel):
    id: str
    name: str
    created_at: datetime


class OrganizationUpdate(BaseModel):
    name: str = Field(min_length=1, max_length=160)


def _user_payload(user: User) -> UserPayload:
    return UserPayload(
        id=user.id,
        email=user.email,
        display_name=user.display_name,
        avatar_url=user.avatar_url,
        locale=user.locale,
        has_password=user.password_hash is not None,
    )


def _tokens_for(user: User) -> TokenPayload:
    return TokenPayload(
        access_token=tokens.create_access_token(user.id),
        refresh_token=tokens.create_refresh_token(user.id),
        user=_user_payload(user),
    )


@router.post("/signup", response_model=TokenPayload, status_code=status.HTTP_201_CREATED)
async def signup(payload: SignupRequest, session: SessionDep) -> TokenPayload:
    existing = await session.execute(select(User).where(User.email == payload.email.lower()))
    if existing.scalars().first() is not None:
        raise Conflict("an account with this email already exists")

    try:
        password_hash = passwords.hash_password(payload.password)
    except passwords.WeakPasswordError as exc:
        raise ApiError(str(exc)) from exc

    user = User(
        email=payload.email.lower(),
        password_hash=password_hash,
        display_name=payload.display_name,
    )
    session.add(user)
    await session.flush()

    session.add(
        Organization(
            name=payload.organization_name or f"{user.email.split('@')[0]} workspace",
            owner_user_id=user.id,
        )
    )
    await session.commit()
    return _tokens_for(user)


@router.post("/login", response_model=TokenPayload)
async def login(payload: LoginRequest, session: SessionDep) -> TokenPayload:
    result = await session.execute(select(User).where(User.email == payload.email.lower()))
    user = result.scalars().first()
    if user is None or user.password_hash is None:
        passwords.verify_dummy(payload.password)
        raise Unauthorized("invalid email or password")
    if not passwords.verify_password(user.password_hash, payload.password):
        raise Unauthorized("invalid email or password")

    if passwords.needs_rehash(user.password_hash):
        user.password_hash = passwords.hash_password(payload.password)
        await session.commit()

    return _tokens_for(user)


@router.post("/refresh", response_model=TokenPayload)
async def refresh(payload: RefreshRequest, session: SessionDep) -> TokenPayload:
    try:
        user_id = tokens.decode_token(payload.refresh_token, "refresh")
    except tokens.InvalidTokenError as exc:
        raise Unauthorized(str(exc)) from exc

    user = await session.get(User, user_id)
    if user is None:
        raise Unauthorized("user no longer exists")
    return _tokens_for(user)


@router.get("/me", response_model=UserPayload)
async def me(user: CurrentUser) -> UserPayload:
    return _user_payload(user)


@router.patch("/me", response_model=UserPayload)
async def update_me(payload: ProfileUpdate, user: CurrentUser, session: SessionDep) -> UserPayload:
    changes = payload.model_dump(exclude_unset=True)
    if "display_name" in changes:
        user.display_name = (changes["display_name"] or "").strip() or None
    if changes.get("locale"):
        user.locale = changes["locale"]
    await session.commit()
    return _user_payload(user)


@router.post("/password", status_code=status.HTTP_204_NO_CONTENT)
async def change_password(
    payload: PasswordChange, user: CurrentUser, session: SessionDep
) -> Response:
    if user.password_hash is not None and not passwords.verify_password(
        user.password_hash, payload.current_password or ""
    ):
        raise WrongPassword("the current password is incorrect")
    try:
        user.password_hash = passwords.hash_password(payload.new_password)
    except passwords.WeakPasswordError as exc:
        raise ApiError(str(exc)) from exc
    await session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


async def _own_organization(session: AsyncSession, user: User) -> Organization:
    organization = await session.scalar(
        select(Organization)
        .where(Organization.owner_user_id == user.id)
        .order_by(Organization.created_at)
        .limit(1)
    )
    if organization is None:
        organization = Organization(
            name=f"{user.email.split('@')[0]} workspace", owner_user_id=user.id
        )
        session.add(organization)
        await session.flush()
    return organization


def _organization_payload(organization: Organization) -> OrganizationPayload:
    return OrganizationPayload(
        id=organization.id, name=organization.name, created_at=organization.created_at
    )


@router.get("/organization", response_model=OrganizationPayload)
async def get_organization(user: CurrentUser, session: SessionDep) -> OrganizationPayload:
    organization = await _own_organization(session, user)
    await session.commit()
    return _organization_payload(organization)


@router.patch("/organization", response_model=OrganizationPayload)
async def update_organization(
    payload: OrganizationUpdate, user: CurrentUser, session: SessionDep
) -> OrganizationPayload:
    organization = await _own_organization(session, user)
    organization.name = payload.name.strip() or organization.name
    await session.commit()
    return _organization_payload(organization)


class ProvidersPayload(BaseModel):
    google: bool


@router.get("/providers", response_model=ProvidersPayload)
async def providers() -> ProvidersPayload:
    return ProvidersPayload(google=get_settings().google_oauth_enabled)


async def _upsert_google_user(session: AsyncSession, profile: google_oauth.GoogleProfile) -> User:
    result = await session.execute(select(User).where(User.google_sub == profile.sub))
    user = result.scalars().first()
    if user is not None:
        return user

    result = await session.execute(select(User).where(User.email == profile.email))
    user = result.scalars().first()
    if user is not None:
        # Linking by email is only safe when Google vouches for the address.
        if not profile.email_verified:
            raise google_oauth.OAuthError("google account email is not verified")
        user.google_sub = profile.sub
        if profile.picture and not user.avatar_url:
            user.avatar_url = profile.picture
        await session.commit()
        return user

    user = User(
        email=profile.email,
        google_sub=profile.sub,
        display_name=profile.name,
        avatar_url=profile.picture,
    )
    session.add(user)
    await session.flush()
    session.add(
        Organization(
            name=f"{profile.email.split('@')[0]} workspace",
            owner_user_id=user.id,
        )
    )
    await session.commit()
    return user


@router.get("/oauth/google")
async def google_login(next: str = Query(default="/")) -> RedirectResponse:
    if not get_settings().google_oauth_enabled:
        raise ApiError("google login is not configured")
    return RedirectResponse(google_oauth.authorization_url(next))


@router.get("/oauth/google/callback")
async def google_callback(
    session: SessionDep,
    code: str | None = Query(default=None),
    state: str | None = Query(default=None),
    error: str | None = Query(default=None),
) -> RedirectResponse:
    settings = get_settings()
    dashboard = settings.dashboard_url.rstrip("/")

    def failure(reason: str) -> RedirectResponse:
        return RedirectResponse(f"{dashboard}/login?{urlencode({'oauth_error': reason})}")

    if error or not code or not state:
        return failure(error or "oauth_cancelled")

    try:
        next_path = google_oauth.verify_state(state)
        profile = await google_oauth.exchange_code(code)
        user = await _upsert_google_user(session, profile)
    except google_oauth.OAuthError as exc:
        logger.warning("google oauth callback failed: %s", exc)
        return failure("oauth_failed")

    issued = _tokens_for(user)

    # Tokens travel in the fragment: it is never sent to a server, so it stays out of
    # access logs and Referer headers.
    fragment = urlencode(
        {
            "access_token": issued.access_token,
            "refresh_token": issued.refresh_token,
            "next": next_path,
        }
    )
    return RedirectResponse(f"{dashboard}/oauth/callback#{fragment}")
