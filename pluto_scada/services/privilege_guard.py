"""سقف الصلاحيات — منع تصعيدها (2.6.1، البند #18 من مراجعة المحاسبة/الإدارة).

المشكلة التي وُجد هذا الملف لأجلها
------------------------------------
كانت كل مسارات إدارة المستخدمين تحمي نفسها بصلاحية واحدة: `user.manage`. ومن يملك
`user.manage` كان يستطيع — بحكم الواقع — أن يصبح مدير نظام كامل:

1. ينشئ مستخدماً جديداً بدور `Admin` ويكتب كلمته ⇒ حساب مدير بيده.
2. يغيّر **دوره هو** إلى `Admin` ⇒ تصعيد مباشر.
3. يعيد تعيين كلمة مرور حساب `Admin` الحقيقي ⇒ استيلاء على الحساب.

والخطر ليس نظرياً: يكفي أن يُمنح `user.manage` لموظف مكتب/موارد بشرية لاحقاً، أو أن يُسلَّم
حساب مدير مساعد، حتى يصبح النظام كله مفتوحاً بلا كلمة سر مسروقة ولا ثغرة شبكة.

القاعدة الآن (سقف صلاحيات صريح)
--------------------------------
    لا أحد يستطيع منح أو سحب أو تعديل ما هو أعلى من صلاحياته هو.

- **إنشاء/تعديل مستخدم**: دور المستخدم الهدف يجب أن تكون صلاحياته **جزءاً** من صلاحيات الفاعل.
- **تعديل مستخدم أعلى منك**: ممنوع — ولو كان التعديل في الاسم فقط (لأن المسار يسمح بتغيير
  الدور في نفس الطلب).
- **إعادة تعيين كلمة مرور**: ممنوعة على حساب أعلى منك (وإلا صار استيلاءً على الحساب).
- **تغيير دورك أنت**: ممنوع دائماً — لا يرفع أحد نفسه، ولو كان مدير نظام.
- **تعطيل حساب أعلى منك**: ممنوع.

ما لا يفعله هذا الملف
---------------------
لا يغيّر مصفوفة الصلاحيات الحالية ولا يمنح أحداً شيئاً؛ هو **حاجز رفض** فقط. مدير النظام
(صلاحياته كل شيء) يبقى قادراً على كل ما كان يقدر عليه.
"""

from __future__ import annotations

from fastapi import HTTPException, status
from sqlalchemy.orm import Session

from pluto_scada.api.deps import AuthContext
from pluto_scada.db.models import Role, User

DENY = status.HTTP_403_FORBIDDEN


def role_permissions(session: Session, role: Role) -> set[str]:
    """صلاحيات دور، مقروءة من العلاقة الحقيقية في قاعدة البيانات لا من الرمز."""
    return {p.code for p in role.permissions}


def actor_permissions(session: Session, ctx: AuthContext) -> set[str]:
    """صلاحيات الفاعل كما هي في الخادم الآن — لا نثق بما في الرمز."""
    user = session.get(User, ctx.user_id)
    if user is None or user.role is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="الحساب غير نشط")
    return {p.code for p in user.role.permissions}


def _audit_denial(ctx: AuthContext, action_ar: str, message_ar: str, target: str | None = None) -> None:
    """تسجيل الرفض في سجل التدقيق — بجلسة مستقلة، لأن الطلب المرفوض يُلغى (rollback).

    الرفض نفسه معلومة أمنية: من حاول، وماذا حاول، وعلى أي حساب. بلا هذا السطر يصبح
    منع التصعيد صامتاً، ولا يعرف مدير النظام أن أحداً جرّب.
    """
    try:
        from pluto_scada.db import engine as db_engine
        from pluto_scada.services.audit_service import log_audit

        with db_engine.SessionLocal() as audit_session:
            log_audit(
                audit_session,
                username=ctx.username,
                user_role=ctx.role_code,
                action="PRIVILEGE_DENIED",
                entity_type="User",
                entity_id=target or ctx.username,
                new_value={"attempt": action_ar, "reason": message_ar},
            )
            audit_session.commit()
    except Exception:  # التسجيل لا يجوز أن يُفشل الرفض نفسه
        pass


def _forbidden(message_ar: str, ctx: AuthContext | None = None, action_ar: str = "", target: str | None = None) -> HTTPException:
    if ctx is not None:
        _audit_denial(ctx, action_ar or "privilege", message_ar, target)
    return HTTPException(status_code=DENY, detail=message_ar)


def ensure_may_assign_role(session: Session, ctx: AuthContext, target_role: Role) -> None:
    """هل يملك الفاعل كل صلاحيات الدور الذي يريد منحه؟"""
    if ctx.role_code == "admin":
        return
    mine = actor_permissions(session, ctx)
    theirs = role_permissions(session, target_role)
    extra = theirs - mine
    if extra:
        raise _forbidden(
            "لا يمكنك منح دور يحمل صلاحيات لا تملكها أنت "
            f"({len(extra)} صلاحية زائدة مثل: {', '.join(sorted(extra)[:3])}). "
            "اطلب من الأدمن.",
            ctx,
            "assign_role",
            target_role.code,
        )


def ensure_may_manage_user(session: Session, ctx: AuthContext, target: User, action_ar: str) -> None:
    """هل يملك الفاعل كل صلاحيات الحساب الهدف؟ (وإلا فهو أعلى منه)"""
    if ctx.role_code == "admin":
        return
    if target.id == ctx.user_id:
        return  # التعامل مع الحساب نفسه يُعالج في القاعدة التالية
    if target.role is None:
        raise _forbidden(f"حساب {target.username} بلا دور وظيفي — راجعه من مدير النظام", ctx, action_ar, target.username)
    mine = actor_permissions(session, ctx)
    theirs = role_permissions(session, target.role)
    extra = theirs - mine
    if extra:
        raise _forbidden(
            f"لا يمكنك {action_ar} حساب «{target.username}» لأنه أعلى منك صلاحية "
            f"({len(extra)} صلاحية لا تملكها).",
            ctx,
            action_ar,
            target.username,
        )


def ensure_not_self_role_change(ctx: AuthContext, target: User, new_role: Role | None) -> None:
    """لا يرفع أحد نفسه — ولا يغيّر دوره بنفسه أصلاً (حتى لو خفضه)."""
    if new_role is None or target.id != ctx.user_id:
        return
    if (target.role.code if target.role else None) != new_role.code:
        raise _forbidden(
            "لا يمكنك تغيير دورك بنفسك. تغيير أدوار الحسابات يتم من حساب مدير نظام آخر.",
            ctx,
            "self_role_change",
            target.username,
        )
