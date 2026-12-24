"""Security, PBKDF2-SHA256 password hashing, signed stateless tokens, and strict five-role RBAC definitions."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
import secrets
from typing import Any

from pluto_scada.config import get_secret_key

# Granular Industrial Permissions across PLUTO SCADA, MES, WMS & Accounting
PERMISSIONS: list[tuple[str, str, str]] = [
    ("scada.view", "عرض شاشة مراقبة خط الإنتاج الحية", "View Live Line Mimic"),
    ("scada.control", "تشغيل وإيقاف المعدات وتنفيذ دورات الإنتاج", "Operate Line & Equipment"),
    ("scada.setpoints", "تعديل أزمنة ومعاملات ضبط المعدات على الخط", "Adjust Equipment Timing & Setpoints"),
    ("plc.configure", "إعداد اتصال وحدة التحكم الشبكي ومعايرة الخط", "Configure PLC Network & Line Calibration"),
    ("batch.view", "عرض سجل الخلطات المنفذة وتذاكر الوزن", "View Executed Batches & Weight Tickets"),
    ("alarm.view", "عرض شاشة الإنذارات وسجل الأعطال", "View Active & Historical Alarms"),
    ("alarm.ack", "إقرار الإنذارات وكتم السارينة وتوثيق المعالجة", "Acknowledge Alarms & Mute Horn"),
    ("recipe.view", "عرض التركيبات الفنية وحاسبة الخلطات", "View Technical Formulas & Calculator"),
    ("recipe.manage", "إنشاء وتعديل واعتماد التركيبات الفنية", "Create, Edit & Approve Formulas"),
    ("recipe.cost", "عرض وتعديل أسعار الخامات وتكاليف التركيبات والتقارير المالية", "Manage Material Prices & Financial Costs"),
    ("workorder.view", "عرض أوامر التشغيل المعتمدة", "View Production Work Orders"),
    ("workorder.manage", "إنشاء واعتماد وإلغاء أوامر التشغيل", "Create & Approve Work Orders"),
    ("workorder.dispatch", "تحميل أمر التشغيل لبدء التنفيذ على الخط", "Dispatch Work Order to Line"),
    ("customer.manage", "إدارة بيانات العملاء والموردين", "Manage Customers & Suppliers"),
    ("party.view", "عرض ملفات العملاء والموردين وكشوف الحساب الموحّدة", "View Party Files & Unified Statements"),
    ("inventory.view", "عرض أرصدة وحركات المخازن والخامات والمنتج التام", "View Warehouse Stock & Ledger"),
    ("inventory.manage", "تسجيل أذون الاستلام والجرد وأذون التسليم", "Record Receipts, Stock Counts & Deliveries"),
    ("report.production", "عرض وتصدير تقارير الإنتاج والجودة", "View Production & Quality Reports"),
    ("report.inventory", "عرض وتصدير تقارير المخازن والتوريد والتسليم", "View Inventory & Delivery Reports"),
    ("report.financial", "عرض وتصدير التقارير المالية وتكاليف الإنتاج", "View Financial & Costing Reports"),
    ("report.view", "الوصول لمركز التقارير حسب الاختصاص الوظيفي", "Access Reports Module"),
    ("equipment.manage", "إدارة الصيانة الوقائية وساعات تشغيل المعدات", "Manage Preventive Maintenance & Runtime"),
    ("user.manage", "إدارة حسابات المستخدمين وكلمات المرور والأدوار وسجل المراجعة", "Manage Accounts, Passwords & Audit Trail"),
    ("system.settings", "إدارة بيانات المصنع والنسخ الاحتياطي لقواعد البيانات", "Manage Plant Identity & Database Backups"),
    ("print.production", "طباعة وتصدير تقارير الإنتاج والجودة", "Print / Export Production & Quality Reports"),
    ("print.inventory", "طباعة وتصدير تقارير المخازن والتوريد والتسليم", "Print / Export Inventory & Logistics Reports"),
    ("print.financial", "طباعة وتصدير التقارير المالية والتكاليف", "Print / Export Financial & Costing Reports"),
    ("print.batch_ticket", "طباعة تذاكر الوزن وبطاقات الباتشة", "Print Batch Weight Tickets"),
    ("sales.manage", "إصدار فواتير البيع وتحصيل الدفعات وتسجيل مرتجعات العملاء", "Issue Invoices, Collect Payments & Record Returns"),
    ("spare.parts", "إدارة قطع الغيار وسجلات الصيانة وصرف القطع من المخزن", "Manage Spare Parts & Maintenance Logs"),
    ("toll.view", "عرض التصنيع لدى الغير: خامات العملاء وأرصدة الأمانة وأوامر الشغل والانحرافات", "View Toll Manufacturing: Customer Materials, Balances, Work Orders & Variances"),
    ("toll.execute", "تنفيذ أوامر التصنيع لدى الغير على الخط: استهلاك الخامات وتسجيل الإنتاج فقط", "Execute Toll Orders on the Line: Material Consumption & Output"),
    ("toll.manage", "تسجيل استلام خامات العملاء وتركيباتهم وأوامر الشغل (تشغيل مخزني بلا مال)", "Manage Customer Material Receipts, Recipes & Work Orders (No Money)"),
    ("toll.invoice", "فوترة وتحصيل التصنيع لدى الغير: فواتير الأجرة والخامات والتحصيلات", "Invoice & Collect Toll Manufacturing: Fee, Material & Collections"),
    ("purchase.view", "عرض أوامر الشراء وفواتير الموردين وتقارير المطابقة", "View Purchase Orders, Supplier Invoices & Match"),
    ("purchase.manage", "إنشاء واعتماد أوامر الشراء واستلام الخامات ومطابقة فواتير الموردين", "Manage Purchase Orders, Receipts & Supplier Invoices"),
    ("expense.view", "عرض المصروفات والرواتب وقطع الغيار المستهلكة وأرباح الفترة", "View Expenses, Payroll & Period Profit"),
    ("expense.manage", "تسجيل المصروفات وإلغاؤها وإدارة الموظفين وتشغيل مسير الرواتب", "Record Expenses, Manage Employees & Run Payroll"),
]

# Five-role plant separation of duties. PLC/system administration belongs to Admin only.
ROLE_DEFINITIONS: list[dict[str, Any]] = [
    {
        "code": "admin", "name_ar": "الأدمن / مطور النظام", "name_en": "Admin",
        "description": "إدارة النظام والمستخدمين والصلاحيات وإعداد PLC والتدقيق؛ لا ينفذ أعمال المصنع تلقائياً",
        "permissions": ["scada.view", "batch.view", "alarm.view", "recipe.view", "workorder.view",
            "party.view", "inventory.view", "report.production", "report.inventory", "report.financial",
            "report.view", "user.manage", "system.settings", "print.production",
            "print.inventory", "print.financial", "print.batch_ticket", "toll.view", "purchase.view",
            "expense.view", "plc.configure"],
    },
    {
        "code": "manager", "name_ar": "مدير المصنع", "name_en": "Manager",
        "description": "رؤية المصنع ومتابعة واعتماد العمليات التشغيلية والإدارية دون إعداد النظام أو اعتماد القيود المالية",
        "permissions": ["scada.view", "batch.view", "alarm.view", "alarm.ack", "recipe.view", "recipe.manage",
            "recipe.cost", "workorder.view", "workorder.manage", "workorder.dispatch", "customer.manage",
            "party.view", "toll.view", "inventory.view", "report.view", "report.production", "report.inventory",
            "report.financial", "equipment.manage", "print.production", "print.inventory", "print.financial",
            "print.batch_ticket", "spare.parts", "purchase.view", "purchase.manage", "expense.view"],
    },
    {
        "code": "accountant", "name_ar": "المحاسب", "name_en": "Accountant",
        "description": "إدارة الفواتير والأسعار والتكاليف والخزينة والتقارير المالية ومطابقة المستندات",
        "permissions": ["recipe.view", "recipe.cost", "inventory.view", "customer.manage", "party.view",
            "workorder.view", "workorder.manage", "batch.view", "toll.view", "toll.manage", "toll.invoice",
            "report.view", "report.financial", "report.inventory", "print.financial", "print.inventory",
            "sales.manage", "purchase.view", "purchase.manage", "expense.view", "expense.manage"],
    },
    {
        "code": "warehouse", "name_ar": "أمين المخزن / المخازن", "name_en": "Warehouse",
        "description": "تنفيذ الاستلام والصرف والتسليم والجرد والحركة الفعلية للمخزون وقطع الغيار",
        "permissions": ["inventory.view", "inventory.manage", "customer.manage", "party.view", "toll.view",
            "toll.manage", "report.view", "report.inventory", "print.inventory", "spare.parts", "purchase.view",
            "purchase.manage"],
    },
    {
        "code": "operator", "name_ar": "المشغل", "name_en": "Operator",
        "description": "تنفيذ الأوامر المعتمدة على الخط وتسجيل الإنذارات والأحداث والنتائج وعرض التركيبة المعتمدة",
        "permissions": ["scada.view", "scada.control", "batch.view", "workorder.view", "workorder.dispatch",
            "toll.execute", "alarm.view", "alarm.ack", "recipe.view", "inventory.view", "report.production",
            "print.batch_ticket"],
    },
]

# --------------------------------------------------------------------------- #
# Password hashing — one-way by construction (2.2.0)
# --------------------------------------------------------------------------- #
# 2.2.0: scrypt with an explicit per-user random salt, memory-hard parameters and a
# strictly parsed format. There is deliberately **no reversible counterpart anywhere in
# this codebase**: no escrow, no "show password" path, no key that can reconstruct a
# password. The only privileged action is *reset*, never *reveal*.
import os as _os

# CPU/memory cost (2^15 = 32 MiB, ~50-100 ms). تُخفَّض فقط في بيئات الاختبار الآلي:
# PLUTO_SCRYPT_N=4096 يجعل مجموعة الاختبارات سريعة بلا المساس بجودة الإنتاج.
_SCRYPT_N = max(2**12, int(_os.environ.get("PLUTO_SCRYPT_N", "32768")))
_SCRYPT_R = 8
_SCRYPT_P = 1
_SCRYPT_DKLEN = 32
_MIN_SALT_BYTES = 16
# OpenSSL refuses scrypt above a small default memory cap; the cost parameters need explicit headroom.
_SCRYPT_MAXMEM = 128 * _SCRYPT_N * _SCRYPT_R * 2


def hash_password(password: str, salt: str | None = None) -> str:
    """Hash a password with scrypt. ``salt`` is accepted only for deterministic tests."""
    salt_bytes = bytes.fromhex(salt) if salt else secrets.token_bytes(_MIN_SALT_BYTES)
    dk = hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt_bytes,
        n=_SCRYPT_N,
        r=_SCRYPT_R,
        p=_SCRYPT_P,
        dklen=_SCRYPT_DKLEN,
        maxmem=_SCRYPT_MAXMEM,
    )
    return f"scrypt${_SCRYPT_N}${_SCRYPT_R}${_SCRYPT_P}${salt_bytes.hex()}${dk.hex()}"


def verify_password(password: str, password_hash: str) -> bool:
    """Constant-time verification. Supports legacy PBKDF2 rows for a clean upgrade path."""
    if not password or not password_hash:
        return False
    try:
        parts = password_hash.split("$")
        if parts[0] == "scrypt" and len(parts) == 6:
            _, n_s, r_s, p_s, salt_hex, digest_hex = parts
            dk = hashlib.scrypt(
                password.encode("utf-8"),
                salt=bytes.fromhex(salt_hex),
                n=int(n_s),
                r=int(r_s),
                p=int(p_s),
                dklen=len(bytes.fromhex(digest_hex)),
                maxmem=max(_SCRYPT_MAXMEM, 256 * int(n_s) * int(r_s)),
            )
            return hmac.compare_digest(dk.hex(), digest_hex)
        if parts[0] == "pbkdf2_sha256" and len(parts) == 4:
            _, iters_s, salt_hex, hex_digest = parts
            dk = hashlib.pbkdf2_hmac(
                "sha256", password.encode("utf-8"), salt_hex.encode("ascii"), int(iters_s)
            )
            return hmac.compare_digest(dk.hex(), hex_digest)
        return False
    except Exception:
        return False


def password_needs_rehash(password_hash: str) -> bool:
    """True when the stored row predates the current algorithm/parameters."""
    return not str(password_hash or "").startswith(f"scrypt${_SCRYPT_N}${_SCRYPT_R}${_SCRYPT_P}$")


# كلمات المرور الافتراضية للحسابات المزروعة + الأكثر شيوعاً في المصانع — ممنوعة نهائياً
BANNED_PASSWORDS: frozenset[str] = frozenset(
    p.lower()
    for p in (
        "Pluto@2026", "Manager@2026", "Oper@2026", "Store@2026", "Acc@2026",
        "password", "Password1", "12345678", "123456789", "1234567890", "qwerty123",
        "admin123", "Admin@123", "P@ssw0rd", "P@ssword1", "letmein123", "welcome123",
        "pluto2026", "Pluto2026", "factory123", "changeme", "ChangeMe@123",
    )
)

MIN_PASSWORD_LENGTH = 12


def password_policy_error(password: str, *, username: str = "", full_name: str = "") -> str | None:
    """Return an Arabic reason when the password is unacceptable, else None.

    Rules (deliberately simple enough for a factory floor to comply with):
    * ≥ 12 characters.
    * Not one of the factory defaults or a common password.
    * Must not contain the username or the person's first name.
    * At least three of: lowercase, uppercase, digit, symbol — or ≥ 16 characters.
    """
    pw = password or ""
    if len(pw) < MIN_PASSWORD_LENGTH:
        return f"كلمة المرور يجب ألا تقل عن {MIN_PASSWORD_LENGTH} خانة"
    if pw.lower() in BANNED_PASSWORDS:
        return "كلمة المرور هذه من الكلمات الافتراضية/الشائعة — اختر كلمة غير متوقعة"
    low = pw.lower()
    for token in (username, full_name.split(" ")[0] if full_name else ""):
        token = (token or "").strip().lower()
        if token and len(token) >= 3 and token in low:
            return "كلمة المرور لا يجوز أن تحتوي اسم المستخدم أو اسم الشخص"
    classes = sum(
        (
            any(c.islower() for c in pw),
            any(c.isupper() for c in pw),
            any(c.isdigit() for c in pw),
            any(not c.isalnum() for c in pw),
        )
    )
    if classes < 3 and len(pw) < 16:
        return "استخدم حروفاً كبيرة وصغيرة وأرقاماً ورموزاً (ثلاثة أنواع على الأقل) أو كلمة أطول من 16 خانة"
    # تكرار حرف واحد يغلب على الكلمة = ليست عبارة مرور بل حشو («aaaaaaaaaaaaaaaa1» ليست 16 خانة قوية)
    if max(pw.count(c) for c in set(pw)) > max(4, len(pw) // 3):
        return "التكرار المفرط لحرف واحد يجعل الكلمة سهلة التخمين — نوّع الحروف"
    if classes < 2:
        return "استخدم نوعين مختلفين على الأقل من الحروف/الأرقام/الرموز"
    return None


def generate_strong_password(length: int = 20, *, username: str = "", full_name: str = "") -> str:
    """One-time password shown once to the admin — never stored in recoverable form.

    Built from an unambiguous alphabet (no l/1, O/0) so it can be dictated over the phone.
    Also ensures the password does not contain the username or person's name.
    """
    alphabet = "abcdefghijkmnpqrstuvwxyz"
    upper = "ABCDEFGHJKLMNPQRSTUVWXYZ"
    digits = "23456789"
    symbols = "!@#$%*-+?"
    pools = (alphabet, upper, digits, symbols)
    everything = "".join(pools)

    # Tokens to avoid: username and first name
    avoid_tokens = set()
    for token in (username, full_name.split(" ")[0] if full_name else ""):
        token = (token or "").strip().lower()
        if token and len(token) >= 3:
            avoid_tokens.add(token)

    max_attempts = 100
    for _ in range(max_attempts):
        chars = [secrets.choice(p) for p in pools]
        chars += [secrets.choice(everything) for _ in range(max(4, length - len(chars)))]
        secrets.SystemRandom().shuffle(chars)
        password = "".join(chars)

        # Check if password contains any forbidden token
        low_pw = password.lower()
        if not any(token in low_pw for token in avoid_tokens):
            return password

    # Fallback: if we couldn't avoid the name after 100 attempts, generate without the check
    # (extremely rare case, e.g., username is very common like "ali")
    chars = [secrets.choice(p) for p in pools]
    chars += [secrets.choice(everything) for _ in range(max(4, length - len(chars)))]
    secrets.SystemRandom().shuffle(chars)
    return "".join(chars)


def password_stamp(version) -> int:
    """نسخة كلمة المرور: عدد صحيح يتزايد مع كل تغيير/إعادة تعيين.

    كل رمز دخول يحمل القيمة لحظة إصداره؛ اختلافها يعني «الرمز يخصّ كلمة مرور قديمة» فيُرفض.
    """
    try:
        return int(version or 0)
    except (TypeError, ValueError):
        return 0


def create_access_token(
    user_id: int,
    username: str,
    role_code: str,
    ttl_seconds: int = 86400 * 7,
    session_id: str | None = None,
    password_stamp_value: int = 0,
) -> str:
    payload = {
        "uid": user_id,
        "sub": username,
        "role": role_code,
        "iat": int(time.time()),
        "exp": int(time.time()) + ttl_seconds,
        # revocable session identity (see services/session_service.py)
        "sid": session_id,
        # أي تغيير لكلمة المرور يُبطل هذا الرمز فوراً (2.2.0)
        "pv": int(password_stamp_value or 0),
    }
    raw = base64.urlsafe_b64encode(json.dumps(payload, separators=(",", ":")).encode("utf-8")).rstrip(b"=")
    sig = hmac.new(get_secret_key().encode("utf-8"), raw, hashlib.sha256).digest()
    sig_b64 = base64.urlsafe_b64encode(sig).rstrip(b"=")
    return f"{raw.decode('ascii')}.{sig_b64.decode('ascii')}"


def decode_access_token(token: str) -> dict[str, Any] | None:
    try:
        raw_s, sig_s = token.split(".", 1)
        raw = raw_s.encode("ascii")
        expected = base64.urlsafe_b64encode(
            hmac.new(get_secret_key().encode("utf-8"), raw, hashlib.sha256).digest()
        ).rstrip(b"=")
        if not hmac.compare_digest(expected, sig_s.encode("ascii")):
            return None
        pad = "=" * (-len(raw_s) % 4)
        payload = json.loads(base64.urlsafe_b64decode(raw_s + pad).decode("utf-8"))
        if int(payload.get("exp", 0)) < int(time.time()):
            return None
        return payload
    except Exception:
        return None
