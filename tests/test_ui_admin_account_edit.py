"""التحقق من أن تعديل بيانات الدخول يتم من نموذج إداري موحّد فقط."""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _src() -> str:
    return (ROOT / "frontend" / "src" / "components" / "EngineeringAdminView.tsx").read_text(encoding="utf-8")


def test_credentials_change_uses_one_admin_form_and_revokes_sessions() -> None:
    s = _src()
    assert "تغيير كلمة مرور المستخدم" in s
    assert "admin_current_password" in s
    assert "new_username" in s and "new_password" in s and "confirm_password" in s
    assert "/credentials" in s
    assert "حفظ الإعدادات وخروج الجلسات" in s
    assert "sessions_revoked" in s
    assert "كلمة مرور المدير الحالية للتأكيد" in s


def test_legacy_self_service_and_temporary_reset_paths_are_removed() -> None:
    s = _src()
    app = (ROOT / "frontend" / "src" / "App.tsx").read_text(encoding="utf-8")
    server = (ROOT / "pluto_scada" / "api" / "auth_routes.py").read_text(encoding="utf-8")
    deps = (ROOT / "pluto_scada" / "api" / "deps.py").read_text(encoding="utf-8")
    assert "ForcePasswordChange" not in app
    assert "must_change_password" not in app
    assert "/api/auth/change-password" not in app
    assert "/reset-password" not in s
    assert "resetCard" not in s and "newCreds" not in s
    assert "@router.post(\"/auth/change-password\")" not in server
    assert "@router.post(\"/users/{user_id}/reset-password\")" not in server
    assert "يجب تغييرها قبل أي عمل آخر" not in deps


def test_profile_editor_does_not_offer_another_password_form() -> None:
    s = _src()
    assert "كلمة المرور الجديدة (اتركها فارغة" not in s
    assert "تعديل بيانات الحساب" in s
    assert "حفظ التعديلات" in s
    assert "setEditErr(" in s


def test_create_user_form_still_validates_and_reports_failures() -> None:
    s = _src()
    i = s.index('apiPost("/api/users"')
    window = s[max(0, i - 700):i]
    assert "try {" in window
    assert "setCreateErr(" in s
    assert "12 خانة" in s
    assert "صالحة مباشرة" in s


def test_login_explains_admin_help_without_forcing_a_password_change() -> None:
    app = (ROOT / "frontend" / "src" / "App.tsx").read_text(encoding="utf-8")
    assert "اطلب من مدير النظام تحديث بيانات الدخول" in app
    assert "سيُطلب تغييرها فوراً عند أول دخول" not in app
    assert "١٥ دقيقة" in app
