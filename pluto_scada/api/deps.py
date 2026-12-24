"""Authentication & Role-Based Access Control (RBAC) FastAPI Dependencies."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Generator

from fastapi import Cookie, Depends, Header, HTTPException, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from pluto_scada.db import engine as db_engine
from pluto_scada.db.models import User
from pluto_scada.security import decode_access_token, password_stamp
from pluto_scada.services.session_service import get_session_id


@dataclass
class AuthContext:
    user_id: int
    username: str
    full_name: str
    role_code: str
    role_name_ar: str
    permissions: set[str]
    # Verified token claims used to revalidate an authorized Runtime operation.
    # Do not retain the bearer token itself.
    session_id: str | None = None
    password_version: int = 0
    expires_at: int = 0


def get_db() -> Generator[Session, None, None]:
    session = db_engine.SessionLocal()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def get_current_user(
    authorization: str | None = Header(default=None),
    x_pluto_token: str | None = Header(default=None),
    pluto_token: str | None = Cookie(default=None),
    session: Session = Depends(get_db),
) -> AuthContext:
    """Authenticate from (in order): X-Pluto-Token header, Bearer header, session cookie.

    الرمز **لا يُقبل من الرابط** عمداً (لا يظهر في سجل السيرفر ولا في history المتصفح).
    عارض المستندات داخل التطبيق يجلب الورقة بنفسه ويُرسل الترويسة ``X-Pluto-Token``،
    ثم يعرضها من blob — ولذلك تعمل كل أوراق الطباعة دون رمز في العنوان.
    """
    raw_token = None
    if x_pluto_token:
        raw_token = x_pluto_token.strip()
    elif authorization and authorization.lower().startswith("bearer "):
        raw_token = authorization.split(" ", 1)[1].strip()
    elif pluto_token:
        raw_token = pluto_token.strip()

    if not raw_token:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="يلزم تسجيل الدخول أولاً")

    payload = decode_access_token(raw_token)
    if not payload:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="جلسة الدخول غير صالحة أو منتهية")

    if str(payload.get("sid") or "") != get_session_id(session):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="انتهت صلاحية الجلسة (تمت استعادة نسخة احتياطية أو إعادة تعيين الجلسات) — سجّل الدخول مجدداً",
        )

    user = session.scalar(select(User).where(User.id == int(payload["uid"]), User.is_active.is_(True)))
    if user is None or user.role is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="الحساب غير نشط")

    # 2.2.0 — إعادة تعيين/تغيير كلمة المرور تُبطل كل رموز الحساب القديمة في اللحظة نفسها
    if int(payload.get("pv", 0)) != password_stamp(user.password_version):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="تغيّرت كلمة المرور — سجّل الدخول من جديد",
        )

    perms = {p.code for p in user.role.permissions}
    return AuthContext(
        user_id=user.id,
        username=user.username,
        full_name=user.full_name,
        role_code=user.role.code,
        role_name_ar=user.role.name_ar,
        permissions=perms,
        session_id=str(payload["sid"]),
        password_version=int(payload.get("pv", 0)),
        expires_at=int(payload["exp"]),
    )


def require_perm(permission_code: str) -> Callable[[AuthContext], AuthContext]:
    def _checker(ctx: AuthContext = Depends(get_current_user)) -> AuthContext:
        if permission_code not in ctx.permissions:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"ليس لديك صلاحية ({permission_code}) لتنفيذ هذا الإجراء (الدور الحالي: {ctx.role_name_ar})",
            )
        return ctx

    return _checker


def require_any_perm(*permission_codes: str) -> Callable[[AuthContext], AuthContext]:
    """Allow the request when the user holds AT LEAST ONE of the listed permissions."""
    allowed = tuple(permission_codes)

    def _checker(ctx: AuthContext = Depends(get_current_user)) -> AuthContext:
        if not any(code in ctx.permissions for code in allowed):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"ليس لديك صلاحية الوصول إلى هذا العنصر (الدور الحالي: {ctx.role_name_ar})",
            )
        return ctx

    return _checker
