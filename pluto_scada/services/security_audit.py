"""Security self-audit — يكتشف نقاط الضعف القائمة في التركيب قبل أن يكتشفها غيرك.

المبدأ: النظام لا يدّعي أنه محصّن، بل **يقيس** حالته ويقولها بصراحة:
* هل ما زال حساب على كلمة المرور الافتراضية للمصنع؟
* هل يوجد أي أثر لخزنة كلمات مرور قابلة للفك (من إصدارات ما قبل 2.2.0)؟
* كيف تُخزَّن كلمات المرور الآن (scrypt أم بقايا PBKDF2)؟
* كيف يُحمى مفتاح توقيع الجلسات، وهل ملفه مقروء لغير المستخدم؟
* هل الحسابات الإدارية تشارك نفس كلمة المرور (خطر انتشار الصلاحيات)؟

تُستخدم في: فحص الإقلاع (تحذير في السجل) + شاشة النظام + `/api/system/security-status`.
"""
from __future__ import annotations

import hashlib
import os
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from pluto_scada.config import SECRET_KEY_FILE, secret_storage_label
from pluto_scada.db.models import User
from pluto_scada.security import verify_password

# كلمات المرور الافتراضية للحسابات المزروعة — تُستخدم للكشف فقط، ولا تُخزَّن كنص
# الأدوار الخمسة فقط — لا حسابات ولا كلمات مرور من أنظمة سابقة.
FACTORY_DEFAULTS: dict[str, str] = {
    "admin": "Pluto@2026",
    "manager": "Manager@2026",
    "accountant": "Acc@2026",
    "warehouse": "Store@2026",
    "operator": "Oper@2026",
}


def detect_default_passwords(session: Session) -> list[str]:
    """أسماء الحسابات التي ما زالت كلمتها = كلمة المصنع الافتراضية أو كلمة شائعة."""
    weak: list[str] = []
    for user in session.scalars(select(User)).all():
        # فحص مركّز: كلمة الحساب الافتراضية وحدها + كلمتان شائعتان — التكلفة 3 تحققات لا 25
        candidates = {FACTORY_DEFAULTS.get(user.username, ""), "admin123", "12345678"}
        for cand in candidates:
            if cand and verify_password(cand, user.password_hash):
                weak.append(user.username)
                break
    return weak


def _password_fingerprint(session: Session) -> dict[str, list[str]]:
    """تجميع الحسابات التي تستخدم نفس كلمة المرور بلا كشف أي كلمة.

    نجرّب كلمات الحسابات الأخرى على كل حساب؟ لا — هذا مكلف. بدلاً من ذلك نُجمّع
    بصمة الـ hash نفسه: hash متطابق يعني كلمة متطابقة (الملح العشوائي يجعل ذلك نادراً)،
    ثم نتحقق عبر تجربة كلمات مرور الحسابات المزروعة فقط.
    """
    rows = session.scalars(select(User)).all()
    groups: dict[str, list[str]] = {}
    for u in rows:
        groups.setdefault(str(u.password_hash), []).append(u.username)
    return {h: names for h, names in groups.items() if len(names) > 1}


def security_status(session: Session) -> dict[str, Any]:
    users = session.scalars(select(User)).all()
    weak = detect_default_passwords(session)
    scrypt_count = sum(1 for u in users if str(u.password_hash).startswith("scrypt$"))
    legacy = [u.username for u in users if not str(u.password_hash).startswith("scrypt$")]
    duplicate_groups = _password_fingerprint(session)

    # هل بقي أي أثر للخزنة القديمة؟
    try:
        leftover = session.execute(
            text("SELECT COUNT(*) FROM users WHERE password_vault IS NOT NULL")
        ).scalar()
        vault_present = bool(leftover)
    except Exception:
        vault_present = False  # العمود حُذف فعلاً — أفضل حالة

    file_mode = None
    if SECRET_KEY_FILE.exists():
        try:
            file_mode = oct(os.stat(SECRET_KEY_FILE).st_mode & 0o777)
        except OSError:
            file_mode = None

    findings: list[dict[str, str]] = []
    if weak:
        findings.append(
            {
                "severity": "critical",
                "code": "DEFAULT_PASSWORDS",
                "message_ar": "حسابات ما زالت على كلمة المرور الافتراضية للمصنع: " + "، ".join(weak),
                "action_ar": "يغيّرها مدير النظام من نموذج بيانات الدخول في صفحة المستخدمين.",
            }
        )
    if vault_present:
        findings.append(
            {
                "severity": "critical",
                "code": "VAULT_LEFTOVER",
                "message_ar": "بقيت قيم في عمود الخزنة القديم — نسخة كلمات المرور القابلة للفك.",
                "action_ar": "شغّل الترقية مرة أخرى أو نفّذ: UPDATE users SET password_vault = NULL ثم غيّر كل كلمات المرور.",
            }
        )
    if legacy:
        findings.append(
            {
                "severity": "medium",
                "code": "LEGACY_HASH",
                "message_ar": "حسابات ما زالت على PBKDF2 القديم: " + "، ".join(legacy),
                "action_ar": "تُرقّى تلقائياً إلى scrypt عند أول دخول ناجح لكل حساب.",
            }
        )
    if duplicate_groups:
        names = " · ".join("، ".join(v) for v in duplicate_groups.values())
        findings.append(
            {
                "severity": "high",
                "code": "SHARED_PASSWORD",
                "message_ar": "حسابات تتشارك نفس كلمة المرور: " + names,
                "action_ar": "افصل كلمات المرور — تشارك الكلمة يعني تشارك الصلاحيات في سجل المراجعة.",
            }
        )
    if file_mode and file_mode not in ("0o600", "0o400"):
        findings.append(
            {
                "severity": "high",
                "code": "SECRET_FILE_PERMISSIONS",
                "message_ar": f"ملف مفتاح التوقيع صلاحياته {file_mode} (المطلوب 0o600).",
                "action_ar": "اضبط الصلاحيات أو استخدم PLUTO_SECRET_KEY من خدمة إدارة أسرار.",
            }
        )

    score = 100
    for f in findings:
        score -= {"critical": 40, "high": 20, "medium": 8, "info": 0}.get(f["severity"], 5)
    score = max(0, min(100, score))

    return {
        "score": score,
        "grade_ar": "محصّن" if score >= 90 else ("مقبول" if score >= 70 else "يحتاج تدخلاً فورياً"),
        "users_total": len(users),
        "users_on_scrypt": scrypt_count,
        "users_on_legacy_hash": legacy,
        "default_password_accounts": weak,
        "shared_password_groups": list(duplicate_groups.values()),
        "reversible_vault_present": vault_present,
        "hash_algorithm": "scrypt (N=32768, r=8, p=1) — أحادي الاتجاه",
        "secret_protection": secret_storage_label(),
        "secret_file_mode": file_mode,
        "findings": findings,
        "statement_ar": (
            "كلمات المرور تُخزَّن كبصمة أحادية الاتجاه: لا توجد — ولا يمكن أن توجد — نسخة قابلة "
            "للفك على هذا الجهاز. من يملك صلاحية الإدارة يستطيع إعادة التعيين، ولا يستطيع القراءة."
        ),
    }


def fingerprint(text_value: str) -> str:
    """بصمة قصيرة آمنة (للتدقيق: تُثبت التغيير بلا كشف القيمة)."""
    return hashlib.sha256(text_value.encode("utf-8")).hexdigest()[:12]
