"""Accounts and sign-in sessions, built on fastapi-users.

The library handles password hashing, password checks, reset links and session storage.
This module adds hashed session tokens, our password rules and the sign-in provider interface.
"""

import base64
import hashlib
import secrets
import uuid
from datetime import datetime
from typing import Any, Protocol

from fastapi.security import OAuth2PasswordRequestForm
from fastapi_users import BaseUserManager, InvalidPasswordException, UUIDIDMixin, schemas
from fastapi_users.authentication.strategy.db import DatabaseStrategy
from fastapi_users_db_sqlalchemy import SQLAlchemyUserDatabase
from fastapi_users_db_sqlalchemy.access_token import SQLAlchemyAccessTokenDatabase
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession

from app.adapters.mailer import Mailer, bilingual
from app.core.config import Settings
from app.db.models import AccessToken, User

MIN_PASSWORD = 12


class NewUser(schemas.BaseUserCreate):
    pass


class UserManager(UUIDIDMixin, BaseUserManager[User, uuid.UUID]):
    def __init__(self, session: AsyncSession, settings: Settings, mailer: Mailer) -> None:
        super().__init__(SQLAlchemyUserDatabase(session, User))
        self.session = session
        self.settings = settings
        self.mailer = mailer
        self.reset_password_token_secret = settings.secret_key.get_secret_value()
        self.verification_token_secret = settings.secret_key.get_secret_value()

    async def validate_password(self, password: str, user: Any) -> None:
        if len(password) < MIN_PASSWORD:
            raise InvalidPasswordException("password_too_short")
        if user.email.split("@")[0].lower() in password.lower():
            raise InvalidPasswordException("password_contains_email")

    async def on_after_forgot_password(self, user: User, token: str, request=None) -> None:
        # The token follows "#", so browsers never send it to a server or write it to access logs.
        link = f"{self.settings.public_url}/en/reset-password#{token}"
        await self.mailer.send(
            user.email,
            "Reset your password / إعادة تعيين كلمة المرور",
            bilingual(
                "Use this link within one hour to choose a new password:",
                "استخدم هذا الرابط خلال ساعة واحدة لاختيار كلمة مرور جديدة:",
                link,
            ),
        )

    async def on_after_reset_password(self, user: User, request=None) -> None:
        await self.session.execute(delete(AccessToken).where(AccessToken.user_id == user.id))
        await self.session.commit()


def hash_session_token(token: str) -> str:
    digest = hashlib.sha256(token.encode()).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode()


class HashedTokenDatabase(SQLAlchemyAccessTokenDatabase[AccessToken]):
    async def get_by_token(self, token: str, max_age: datetime | None = None) -> AccessToken | None:
        return await super().get_by_token(hash_session_token(token), max_age)


class SessionStrategy(DatabaseStrategy[User, uuid.UUID, AccessToken]):
    """Library sessions, except that a leaked database cannot be used to sign in."""

    def __init__(self, session: AsyncSession, settings: Settings) -> None:
        super().__init__(HashedTokenDatabase(session, AccessToken), settings.session_hours * 3600)

    async def write_token(self, user: User, *, mfa_verified: bool = False) -> str:
        token = secrets.token_urlsafe()
        await self.database.create(
            {
                "token": hash_session_token(token),
                "user_id": user.id,
                "mfa_verified": mfa_verified,
            }
        )
        return token


class SignInProvider(Protocol):
    """How an identity is proven. Company single sign-on can be added here in v2."""

    async def authenticate(self, credentials: dict[str, str]) -> User | None: ...


class PasswordSignIn:
    def __init__(self, manager: UserManager) -> None:
        self.manager = manager

    async def authenticate(self, credentials: dict[str, str]) -> User | None:
        form = OAuth2PasswordRequestForm(
            username=credentials["email"], password=credentials["password"]
        )
        user = await self.manager.authenticate(form)
        return user if user and user.is_active else None
