"""Authentication, Users, Five RBAC Roles, Shifts, Operators & Audit Log Endpoints."""

from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

_BIDI_RE = re.compile(r"[\u200b-\u200f\u202a-\u202e\u2060-\u2069\u061c\ufeff]")
_DIGIT_TRANS = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "01234567890123456789")


def _clean_cred(val: str) -> str:
    return _BIDI_RE.sub("", val or "").translate(_DIGIT_TRANS).strip()

from pluto_scada.timeutil import local_now
from pluto_scada.api.deps import AuthContext, get_current_user, get_db, require_perm
from pluto_scada.services import privilege_guard as guard
from pluto_scada.db.models import AuditLog, Operator, Permission, Role, Shift, User
from pluto_scada.plc.siemens_s7_manager import s7
from pluto_scada.runtime.scada_runtime import runtime_instance
from pluto_scada.services.code_generator import next_serial_code
from pluto_scada.security import (
    create_access_token,
    generate_strong_password,
    hash_password,
    password_needs_rehash,
    password_policy_error,
    password_stamp,
    verify_password,
)
from pluto_scada.services.audit_service import log_audit

from pluto_scada.services.session_service import get_session_id

router = APIRouter(prefix="/api", tags=["Auth & Users"])

# --------------------------------------------------------------------------- #
# Brute-force guard (in-process, per username *and* per client address).
# A control-room PC has no excuse for 5 failed logins inside a quarter of an hour,
# and the plant cannot afford a dictionary attack against `admin`.
# --------------------------------------------------------------------------- #
import threading as _threading
import time as _time

_MAX_FAILS_PER_USER = 5
_MAX_FAILS_PER_IP = 50
_LOCKOUT_SECONDS = 15 * 60
_FAILS: dict[str, list[float]] = {}
_FAILS_LOCK = _threading.Lock()


def _now_ts() -> float:
    return _time.monotonic()


def _prune(bucket: list[float]) -> list[float]:
    cutoff = _now_ts() - _LOCKOUT_SECONDS
    return [ts for ts in bucket if ts > cutoff]


def _lock_remaining(keys: list[str]) -> int:
    """Seconds the caller must wait, 0 when allowed."""
    with _FAILS_LOCK:
        for key, limit in keys:
            hits = _prune(_FAILS.get(key, []))
            _FAILS[key] = hits
            if len(hits) >= limit:
                return max(1, int(_LOCKOUT_SECONDS - (_now_ts() - hits[0])))
    return 0


def _register_failure(key: str, limit: int) -> None:
    with _FAILS_LOCK:
        bucket = _prune(_FAILS.get(key, []))
        bucket.append(_now_ts())
        _FAILS[key] = bucket[-limit - 1 :]


def _user_lock_seconds(username: str) -> int:
    """2.9.4 — كم ثانية يتبقى لفتح قفل الدخول لهذا الحساب (0 = غير مقفول).

    القفل كان يعيش في ذاكرة الخادم وحدها، فلا يراه مدير النظام ولا يستطيع فتحه؛ فيُعيد
    تعيين الكلمة والموظف ما زال مقفولاً ١٥ دقيقة ويظن أن «الدخول مش شغال».
    """
    return _lock_remaining([(f"u:{(username or '').lower()}", _MAX_FAILS_PER_USER)])


def _unlock_user(username: str) -> int:
    """يفتح قفل الحساب ويُرجع عدد المحاولات التي كانت مسجّلة."""
    key = f"u:{(username or '').lower()}"
    with _FAILS_LOCK:
        n = len(_prune(_FAILS.get(key, [])))
        _FAILS.pop(key, None)
    return n


def _clear_failures(keys: list[tuple[str, int]]) -> None:
    with _FAILS_LOCK:
        for key, _limit in keys:
            _FAILS.pop(key, None)


def _set_password(user: User, plain_password: str, *, must_change: bool = False, actor: str = "") -> None:
    """Store the password as a one-way hash only — there is no recoverable copy anywhere.

    2.2.0: the former escrow column is gone. An administrator can *reset* a password
    (returning a one-time value that is shown exactly once) but can never *read* one.
    """
    user.password_hash = hash_password(plain_password)
    user.password_changed_at = local_now()
    # نسخة جديدة => كل رمز قديم للحساب يصبح غير صالح في اللحظة نفسها
    user.password_version = int(getattr(user, "password_version", 0) or 0) + 1
    user.must_change_password = must_change
    if must_change:
        user.password_reset_at = local_now()
        user.password_reset_by = actor or None


_USERNAME_RE = re.compile(r"[a-z0-9][a-z0-9._-]{2,49}")


def _enforce_policy(password: str, *, username: str, full_name: str) -> None:
    reason = password_policy_error(password, username=username, full_name=full_name)
    if reason:
        raise HTTPException(status_code=400, detail=reason)


class LoginRequest(BaseModel):
    username: str
    password: str


class CreateUserRequest(BaseModel):
    username: str = Field(..., min_length=3, max_length=50)
    full_name: str = Field(..., min_length=2, max_length=120)
    password: str = Field(..., min_length=6)
    role_code: str
    phone: Optional[str] = None
    is_active: bool = True


class UpdateUserRequest(BaseModel):
    full_name: Optional[str] = None
    role_code: Optional[str] = None
    phone: Optional[str] = None
    is_active: Optional[bool] = None


class AdminCredentialsRequest(BaseModel):
    # اختياري: رمز الدخول الموقّع للمدير (مرتبط بمعرّف الجلسة وإصدار كلمة المرور وانتهاء الصلاحية)
    # يكفي وحده لإتمام العملية دون إعادة كتابة كلمة المرور. إن أُرسلت قيمة تُتحقَّق كالمعتاد.
    admin_current_password: Optional[str] = Field(default=None, max_length=200)
    new_username: str = Field(..., min_length=3, max_length=50)
    new_password: str = Field(..., min_length=12)
    confirm_password: str = Field(..., min_length=12)


class OperatorRequest(BaseModel):
    # الكود يصدره النظام تلقائياً (OP-0001) — لا يُكتب يدوياً
    code: Optional[str] = None
    name: str
    phone: Optional[str] = None
    shift_id: Optional[int] = None


@router.post("/auth/login")
def login(req: LoginRequest, response: Response, request: Request, session: Session = Depends(get_db)):
    uname = _clean_cred(req.username)
    pwd = _clean_cred(req.password)
    client_ip = (request.client.host if request.client else "") or "unknown"
    guard_keys = [(f"u:{uname.lower()}", _MAX_FAILS_PER_USER), (f"ip:{client_ip}", _MAX_FAILS_PER_IP)]
    wait_s = _lock_remaining(guard_keys)
    if wait_s:
        response.headers["Retry-After"] = str(wait_s)
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=(
                f"تم قفل الدخول مؤقتاً بعد {_MAX_FAILS_PER_USER} محاولات فاشلة — "
                f"أعد المحاولة بعد {max(1, wait_s // 60)} دقيقة"
            ),
        )
    user = session.scalar(select(User).where(func.lower(User.username) == uname.lower()))
    pwd_ok = False
    if user is not None and user.is_active and pwd:
        # 2.2.0: مطابقة تامة. لا «تخمين» لحالة الحرف الأول — كل تنويع يضاعف فرص الكسر بلا داعٍ.
        pwd_ok = verify_password(pwd, user.password_hash)
        if pwd_ok and password_needs_rehash(user.password_hash):
            # ترقية صامتة للخوارزمية عند أول دخول ناجح (نفس كلمة المرور، hash أقوى)
            user.password_hash = hash_password(pwd)
    if user is None or not user.is_active or not pwd_ok:
        for key, limit in guard_keys:
            _register_failure(key, limit)
        remaining = max(0, _MAX_FAILS_PER_USER - len(_prune(_FAILS.get(guard_keys[0][0], []))))
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=(
                "اسم المستخدم أو كلمة المرور غير صحيحة"
                + (f" — يتبقى {remaining} محاولة قبل قفل الحساب مؤقتاً" if remaining <= 2 else "")
            ),
        )

    # نجاح دخول من هذا العنوان يمسح عدّاد الـIP: خطأ موظف واحد لا يجوز أن يقفل الجميع
    _clear_failures(guard_keys)
    user.last_login_at = local_now()
    tok = create_access_token(
        user.id,
        user.username,
        user.role.code,
        session_id=get_session_id(session),
        password_stamp_value=password_stamp(user.password_version),
    )
    perms = sorted(p.code for p in user.role.permissions)

    if user.role.code == "operator":
        runtime_instance.active_operator_name = user.full_name

    log_audit(
        session,
        username=user.username,
        user_role=user.role.code,
        action="USER_LOGIN",
        entity_type="User",
        entity_id=user.username,
    )
    return {
        "access_token": tok,
        "token_type": "bearer",
        "user": {
            "id": user.id,
            "username": user.username,
            "full_name": user.full_name,
            "role_code": user.role.code,
            "role_name_ar": user.role.name_ar,
            "permissions": perms,
        },
    }


@router.post("/auth/logout")
async def logout(response: Response, ctx: AuthContext = Depends(get_current_user)):
    """End the operator's in-memory line grant and clear any legacy cookie."""
    async with s7.lock:
        if s7.line_lease is not None and s7.line_lease.operator == ctx.username:
            s7.revoke_line('operator signed out')
            s7.invalidate_line()
    response.delete_cookie("pluto_token", path="/")
    return {"ok": True, "message_ar": "تم تسجيل الخروج"}


@router.get("/auth/me")
def me(ctx: AuthContext = Depends(get_current_user)):
    return {
        "id": ctx.user_id,
        "username": ctx.username,
        "full_name": ctx.full_name,
        "role_code": ctx.role_code,
        "role_name_ar": ctx.role_name_ar,
        "permissions": sorted(ctx.permissions),
    }


@router.get("/roles")
def list_roles(_ctx: AuthContext = Depends(require_perm("user.manage")), session: Session = Depends(get_db)):
    roles = session.scalars(select(Role).order_by(Role.id)).all()
    all_perms = session.scalars(select(Permission).order_by(Permission.id)).all()
    return {
        "roles": [
            {
                "id": r.id,
                "code": r.code,
                "name_ar": r.name_ar,
                "name_en": r.name_en,
                "description": r.description,
                "permissions": [p.code for p in r.permissions],
            }
            for r in roles
        ],
        "permissions": [{"code": p.code, "name_ar": p.name_ar, "name_en": p.name_en} for p in all_perms],
    }


@router.get("/users")
def list_users(_ctx: AuthContext = Depends(require_perm("user.manage")), session: Session = Depends(get_db)):
    users = session.scalars(select(User).order_by(User.id)).all()
    return [
        {
            "id": u.id,
            "username": u.username,
            "full_name": u.full_name,
            "role_code": u.role.code if u.role else "",
            "role_name_ar": u.role.name_ar if u.role else "",
            "phone": u.phone,
            "is_active": u.is_active,
            "hash_algorithm": "scrypt" if str(u.password_hash).startswith("scrypt$") else "pbkdf2 (ترقية تلقائية عند الدخول)",
            "password_changed_at": u.password_changed_at.strftime("%Y-%m-%d %H:%M:%S")
            if u.password_changed_at
            else None,
            "password_reset_at": u.password_reset_at.strftime("%Y-%m-%d %H:%M:%S")
            if u.password_reset_at
            else None,
            "password_reset_by": u.password_reset_by,
            "last_login_at": u.last_login_at.strftime("%Y-%m-%d %H:%M:%S") if u.last_login_at else None,
            # 2.9.4 — هل الحساب مقفول الآن؟ ولماذا لا يدخل صاحبه
            "login_lock_seconds": _user_lock_seconds(u.username),
        }
        for u in users
    ]


@router.post("/users")
def create_user(
    req: CreateUserRequest,
    ctx: AuthContext = Depends(require_perm("user.manage")),
    session: Session = Depends(get_db),
):
    uname = req.username.strip().lower()
    if session.scalar(select(User.id).where(User.username == uname)):
        raise HTTPException(status_code=400, detail="اسم المستخدم مسجل مسبقاً")
    role = session.scalar(select(Role).where(Role.code == req.role_code))
    if role is None:
        raise HTTPException(status_code=400, detail="الدور الوظيفي غير موجود")

    # 2.6.1 (#18) — سقف الصلاحيات: لا إنشاء حساب بدور أعلى من دورك
    guard.ensure_may_assign_role(session, ctx, role)

    _enforce_policy(req.password, username=uname, full_name=req.full_name)
    u = User(
        username=uname,
        full_name=req.full_name.strip(),
        password_hash=hash_password(req.password),
        password_changed_at=local_now(),
        must_change_password=False,
        role_id=role.id,
        phone=req.phone,
        is_active=req.is_active,
    )
    session.add(u)
    session.flush()
    _unlock_user(u.username)  # اسم جديد لا يرث قفل محاولات قديم
    log_audit(
        session,
        username=ctx.username,
        user_role=ctx.role_code,
        action="CREATE_USER",
        entity_type="User",
        entity_id=u.username,
        new_value={"role": role.code, "full_name": u.full_name},
    )
    return {
        "ok": True,
        "id": u.id,
        "username": u.username,
        "message_ar": "تم إنشاء الحساب ويمكن استخدام بيانات الدخول التي عيّنها المدير.",
    }


@router.put("/users/{user_id}")
def update_user(
    user_id: int,
    req: UpdateUserRequest,
    ctx: AuthContext = Depends(require_perm("user.manage")),
    session: Session = Depends(get_db),
):
    u = session.get(User, user_id)
    if u is None:
        raise HTTPException(status_code=404, detail="المستخدم غير موجود")

    # 2.6.1 (#18) — لا تعديل على حساب أعلى منك (وإلا صار تغيير الدور/الكلمة باباً للتصعيد)
    guard.ensure_may_manage_user(session, ctx, u, "تعديل")

    old_snapshot = {
        "username": u.username,
        "role": u.role.code if u.role else "",
        "is_active": u.is_active,
        "full_name": u.full_name,
    }

    if req.full_name is not None:
        u.full_name = req.full_name.strip()
    if req.phone is not None:
        u.phone = req.phone
    if req.is_active is not None:
        if u.username == "admin" and not req.is_active:
            raise HTTPException(status_code=400, detail="لا يمكن تعطيل حساب مدير النظام الرئيسي")
        u.is_active = req.is_active
    if req.role_code is not None:
        role = session.scalar(select(Role).where(Role.code == req.role_code))
        if role is None:
            raise HTTPException(status_code=400, detail="الدور غير موجود")
        # 2.6.1 (#18): لا تغيير لدورك بنفسك، ولا منح دور أعلى من دورك
        guard.ensure_not_self_role_change(ctx, u, role)
        guard.ensure_may_assign_role(session, ctx, role)
        u.role_id = role.id


    log_audit(
        session,
        username=ctx.username,
        user_role=ctx.role_code,
        action="UPDATE_USER",
        entity_type="User",
        entity_id=u.username,
        old_value=old_snapshot,
        new_value={
            "username": u.username,
            "role_id": u.role_id,
            "is_active": u.is_active,
            "full_name": u.full_name,
        },
    )
    return {"ok": True}


@router.post("/users/{user_id}/credentials")
def change_user_credentials(
    user_id: int,
    req: AdminCredentialsRequest,
    ctx: AuthContext = Depends(require_perm("user.manage")),
    session: Session = Depends(get_db),
):
    """Change a user's login name and password in one audited admin-only operation."""
    if ctx.role_code != "admin":
        raise HTTPException(status_code=403, detail="تغيير بيانات الدخول متاح لمدير النظام فقط")

    actor = session.get(User, ctx.user_id)
    target = session.get(User, user_id)
    if actor is None or not actor.is_active or actor.role is None or actor.role.code != "admin":
        raise HTTPException(status_code=403, detail="يلزم حساب مدير نظام نشط")
    # كلمة مرور المدير الحالية للتأكيد — اختيارية: المدير المسجَّل دخوله بجلسة صالحة
    # لا يُطلب منه إعادة كتابتها. من أرسل قيمة خاطئة يُرفض كما كان، وغير المدير يُرفض
    # أعلاه (role_code != "admin") قبل الوصول إلى هذا الفحص أصلاً.
    provided_admin_pwd = _clean_cred(req.admin_current_password or "")
    password_reverified = bool(provided_admin_pwd)
    if password_reverified and not verify_password(provided_admin_pwd, actor.password_hash):
        raise HTTPException(status_code=400, detail="كلمة مرور المدير الحالية غير صحيحة")
    if target is None:
        raise HTTPException(status_code=404, detail="المستخدم غير موجود")
    guard.ensure_may_manage_user(session, ctx, target, "تغيير بيانات الدخول")

    old_username = target.username
    new_username = _clean_cred(req.new_username).lower()
    if not _USERNAME_RE.fullmatch(new_username):
        raise HTTPException(status_code=400, detail="اسم الدخول: 3 خانات فأكثر، حروف إنجليزية صغيرة وأرقام ونقطة/شرطة فقط")
    duplicate = session.scalar(select(User.id).where(func.lower(User.username) == new_username, User.id != target.id))
    if duplicate:
        raise HTTPException(status_code=400, detail=f"اسم الدخول «{new_username}» مسجّل مسبقاً")

    if req.new_password != req.confirm_password:
        raise HTTPException(status_code=400, detail="تأكيد كلمة المرور غير مطابق")
    if req.new_password != req.new_password.strip():
        raise HTTPException(status_code=400, detail="لا تضع مسافة في بداية كلمة المرور أو نهايتها")
    new_password = _BIDI_RE.sub("", req.new_password).translate(_DIGIT_TRANS)
    _enforce_policy(new_password, username=new_username, full_name=target.full_name)

    target.username = new_username
    _set_password(target, new_password, must_change=False, actor=ctx.username)
    _unlock_user(old_username)
    _unlock_user(new_username)
    log_audit(
        session,
        username=ctx.username,
        user_role=ctx.role_code,
        action="ADMIN_CHANGE_USER_CREDENTIALS",
        entity_type="User",
        entity_id=new_username,
        old_value={"username": old_username},
        new_value={"username": new_username, "sessions_revoked": True, "password_reverified": password_reverified},
    )
    session.commit()
    return {"ok": True, "username": new_username, "sessions_revoked": True}


@router.post("/users/{user_id}/unlock-login")
def unlock_user_login(
    user_id: int,
    ctx: AuthContext = Depends(require_perm("user.manage")),
    session: Session = Depends(get_db),
):
    """2.9.4 — يفتح قفل «٥ محاولات فاشلة» بلا تغيير كلمة المرور.

    كان القفل ١٥ دقيقة في ذاكرة الخادم وحدها: لا يراه المدير ولا يفتحه، فيظن أن الحساب
    معطوب. الآن يراه في الجدول ويفتحه بضغطة، وكل فتح يُقيَّد في سجل التدقيق.
    """
    u = session.get(User, user_id)
    if u is None:
        raise HTTPException(status_code=404, detail="المستخدم غير موجود")
    guard.ensure_may_manage_user(session, ctx, u, "فتح قفل دخول")

    cleared = _unlock_user(u.username)
    log_audit(
        session,
        username=ctx.username,
        user_role=ctx.role_code,
        action="UNLOCK_USER_LOGIN",
        entity_type="User",
        entity_id=u.username,
        new_value={"cleared_attempts": cleared},
    )
    return {"ok": True, "cleared_attempts": cleared, "username": u.username}


@router.get("/system/security-status")
def security_status(
    _ctx: AuthContext = Depends(require_perm("user.manage")),
    session: Session = Depends(get_db),
):
    """حالة أمن كلمات المرور — أرقام حقيقية من قاعدة البيانات، بلا أي كلمة مرور."""
    from pluto_scada.services.security_audit import security_status as _status

    return _status(session)


class GeneratePasswordRequest(BaseModel):
    username: Optional[str] = None
    full_name: Optional[str] = None


@router.post("/system/generate-password")
def generate_password_endpoint(
    req: GeneratePasswordRequest,
    _ctx: AuthContext = Depends(require_perm("user.manage")),
):
    """توليد كلمة مرور قوية بدون ربطها بحساب — يستخدم من قبل الأدمن عند إنشاء أو تعديل حساب."""
    return {
        "temporary_password": generate_strong_password(
            username=req.username or "",
            full_name=req.full_name or "",
        )
    }


@router.get("/shifts")
def list_shifts(_ctx: AuthContext = Depends(get_current_user), session: Session = Depends(get_db)):
    return [
        {"id": s.id, "code": s.code, "name_ar": s.name_ar, "name_en": s.name_en, "start_hour": s.start_hour, "end_hour": s.end_hour}
        for s in session.scalars(select(Shift).order_by(Shift.id)).all()
    ]


@router.get("/operators")
def list_operators(_ctx: AuthContext = Depends(get_current_user), session: Session = Depends(get_db)):
    return [
        {"id": o.id, "code": o.code, "name": o.name, "phone": o.phone, "shift_id": o.shift_id, "is_active": o.is_active}
        for o in session.scalars(select(Operator).order_by(Operator.id)).all()
    ]


@router.post("/operators")
def create_operator(
    req: OperatorRequest,
    ctx: AuthContext = Depends(require_perm("user.manage")),
    session: Session = Depends(get_db),
):
    op_code = next_serial_code(session, Operator, "code", "OP", width=4)
    op = Operator(code=op_code, name=req.name.strip(), phone=req.phone, shift_id=req.shift_id)
    session.add(op)
    session.flush()
    log_audit(session, username=ctx.username, user_role=ctx.role_code, action="CREATE_OPERATOR", entity_type="Operator", entity_id=op.code)
    return {"ok": True, "id": op.id, "code": op.code}


@router.get("/audit-logs")
def get_audit_logs(
    limit: int = 200,
    offset: int = 0,
    action: Optional[str] = None,
    username: Optional[str] = None,
    _ctx: AuthContext = Depends(require_perm("user.manage")),
    session: Session = Depends(get_db),
):
    stmt = select(AuditLog)
    if action:
        stmt = stmt.where(AuditLog.action == action)
    if username:
        stmt = stmt.where(AuditLog.username == username)
    rows = session.scalars(
        stmt.order_by(AuditLog.id.desc()).offset(max(0, offset)).limit(max(1, min(500, limit)))
    ).all()
    return [
        {
            "id": a.id,
            "username": a.username,
            "user_role": a.user_role,
            "action": a.action,
            "entity_type": a.entity_type,
            "entity_id": a.entity_id,
            "old_value": a.old_value,
            "new_value": a.new_value,
            "source": a.source,
            "created_at": a.created_at.strftime("%Y-%m-%d %H:%M:%S") if a.created_at else None,
            "entry_hash": a.entry_hash,
            "prev_hash": a.prev_hash,
        }
        for a in rows
    ]


@router.get("/audit-logs/verify")
def verify_audit_trail(
    limit: int = 0,
    _ctx: AuthContext = Depends(require_perm("user.manage")),
    session: Session = Depends(get_db),
):
    """Recompute the hash chain: any edited, inserted or removed audit row is reported."""
    from pluto_scada.services.audit_service import verify_chain

    result = verify_chain(session, limit or None)
    result["verified_at"] = local_now().strftime("%Y-%m-%d %H:%M:%S")
    return result
