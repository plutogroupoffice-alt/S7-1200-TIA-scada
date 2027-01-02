"""حراسات تقسيم الشاشات حسب المستخدم (2.6.0).

السبب: كان المحاسب يرى ١٢ شاشة من ١٦ (فيها المخازن والصيانة والمشتريات) لأن قاعدة الإظهار
كانت «تملك صلاحية واحدة ⇒ ترى الشاشة كاملة». النتيجة توهان. الآن كل مستخدم يرى شاشات
مجموعته فقط؛ الشاشات المدمجة أو الخارجة عن نطاق الدور لا تظهر في القائمة.

هذه الحراسات تحمي القرار من الرجوع:
- كل شاشة يجب أن تُعلن لمن تُعرض (`userGroups`).
- المجموعات الخمس والدور ← المجموعة مثبتة.
- القائمة تُصفّى بالمجموعة الفعلية، ولا يوجد تبديل دور عرض من الواجهة.
- الهبوط يأتي من بيت المجموعة لا من أول شاشة في القائمة الفنية.
"""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "frontend" / "src" / "App.tsx"
GROUPS = ROOT / "frontend" / "src" / "groups.ts"


def _app() -> str:
    return APP.read_text(encoding="utf-8")


def _screens() -> list[tuple[str, list[str]]]:
    """(مفتاح الشاشة، مجموعاتها) من تعريفات محطات العمل."""
    src = _app()
    block = src[src.index("export const WORKSTATION_DEFS") : src.index("\n];", src.index("export const WORKSTATION_DEFS"))]
    out, seen = [], set()
    for part in re.split(r'(?=\n  \{\s*\n?\s*key: ")', block):
        k = re.search(r'key: "(\w+)"', part)
        if not k or k.group(1) in seen:
            continue
        seen.add(k.group(1))
        g = re.search(r"userGroups: \[([^\]]*)\]", part)
        tokens = [x.strip().strip('"') for x in g.group(1).split(",")] if g else []
        out.append((k.group(1), [t for t in tokens if t]))
    return out


def test_five_user_groups_and_role_mapping() -> None:
    src = GROUPS.read_text(encoding="utf-8")
    for g in ("OPS", "ACC", "STOCK", "ADMIN", "MANAGER"):
        assert f'key: "{g}"' in src, f"المجموعة {g} غير معرّفة"
    mapping = {"admin": "ADMIN", "manager": "MANAGER", "accountant": "ACC", "warehouse": "STOCK", "operator": "OPS"}
    for role, grp in mapping.items():
        assert re.search(rf"\b{role}: \"{grp}\"", src), f"{role} يجب أن ينتمي إلى {grp}"
    assert "MANAGER" in src and "ADMIN" in src


def test_every_screen_declares_its_groups() -> None:
    """كل شاشة تُعلن مجموعتها صراحةً — إما مجموعة، أو [] لمن دُمج في شاشة أحدث."""
    src = _app()
    block = src[src.index("export const WORKSTATION_DEFS") : src.index("\n];", src.index("export const WORKSTATION_DEFS"))]
    entries = [e for e in re.split(r"(?=\n  \{\s*\n?\s*key: \")", block) if re.search(r'key: "', e)]
    keys = {re.search(r'key: "(\w+)"', e).group(1) for e in entries}
    declared = {re.search(r'key: "(\w+)"', e).group(1) for e in entries if "userGroups:" in e}
    assert len(keys) >= 16, f"عدد الشاشات تغيّر: {len(keys)}"
    assert not (keys - declared), f"شاشات بلا userGroups: {sorted(keys - declared)}"


def test_group_screen_counts_are_the_agreed_ones() -> None:
    screens = _screens()
    groups = {g: {k for k, gs in screens if g in gs} for g in ("ACC", "STOCK", "OPS", "MANAGER", "ADMIN")}
    # اللقطة المتفق عليها بعد نقل بيانات F9 (تصنيع الغير) إلى F2/S1/S7:
    # المحاسب يرى الخزينة والأصول (F8) والمشتريات (F7) والتقارير، والأدمن ثلاثة فقط.
    assert groups == {
        "ACC": {"S11", "S1", "S7", "S9", "S6", "F8", "F7"},   # المشتريات للمحاسب أيضاً
        "STOCK": {"S11", "S7", "F4", "F7", "S13", "S14", "S15"},
        "OPS": {"S11", "F1", "F2", "F3", "F5", "S2", "S4"},
        "MANAGER": {"S11", "F1", "F2", "F3", "F4", "F5", "F7", "F8", "S1", "S2", "S4", "S6",
                    "S7", "S9", "S13", "S14", "S15", "S16"},
        "ADMIN": {"S11", "F1", "F6", "S5"},
    }
    assert all(gs for _, gs in screens)


def test_nav_filters_to_role_group_without_view_as_or_extra_bucket() -> None:
    src = _app()
    assert "const userGroup: UserGroup = groupForRole(user.role_code);" in src
    assert "permittedAll.filter((w) => screenInGroup(w.userGroups, userGroup))" in src, "القائمة غير مفلترة بالمجموعة"
    assert "extraWorkstations" not in src, "ظهرت قائمة إضافية خارج دور المستخدم"
    assert 'storageSet("pluto_view_as"' not in src, "اختيار مجموعة عرض أخرى ما زال محفوظاً"
    assert "effectiveGroup" not in src, "تصفية القائمة ما زالت تعتمد على مجموعة قابلة للتبديل"


def test_landing_comes_from_the_group_not_the_first_technical_screen() -> None:
    src = _app()
    assert "homeForGroup(" in src, "الهبوط لا يستخدم بيت المجموعة"
    assert "pluto_ws@" in src, "آخر شاشة لكل مستخدم غير محفوظة"
    # الحماقة القديمة التي كانت تُهبط المحاسب على F2:
    assert 'setWorkstation(owned[0]?.key ?? "F1")' not in src, "عاد الهبوط على أول شاشة فنية"


# --------------------------------------------------------------------------- #
# 2.7.0 — «الدفتر»: شاشة واحدة تجمع خمساً بلا منطق محاسبي جديد
# --------------------------------------------------------------------------- #
def test_one_destination_per_migrated_domain() -> None:
    src = _app()
    for key, view in {"F4": "DeliveriesHubView", "F7": "PurchasesHubView", "S1": "InvoicesView",
                      "S7": "PartiesHubView", "S9": "AccountingReportsView", "S13": "ProductsHubView",
                      "S14": "MaterialsHubView", "S15": "SparesHubView", "S16": "MaintenanceHubView"}.items():
        assert re.search(r'workstation === "' + key + r'" && \(?\s*<' + view, src)
    for retired in ("LedgerBookView", "FactoryWorkspaceView", "WarehouseWmsView", "PurchasingView", "PartiesView"):
        assert not (ROOT / "frontend" / "src" / "components" / (retired + ".tsx")).exists()


def test_line_is_independent_of_production_and_maintenance_forms() -> None:
    src = _app()
    live_idx = src.index("<LiveLine")
    seg_start = src.rfind('workstation === "F1"', 0, live_idx)
    seg_end = src.find('workstation ===', live_idx)
    line = src[seg_start:seg_end]
    assert "<LiveLine" in line and "<ProductionMesView" not in line and "HubView" not in line
    assert 'goto("S10")' not in (ROOT / "frontend/src/components/TodayView.tsx").read_text()


TODAY = ROOT / "frontend" / "src" / "components" / "TodayView.tsx"
ADMIN_CONSOLE = ROOT / "frontend" / "src" / "components" / "AdminConsoleView.tsx"


def test_today_is_the_landing_for_every_group() -> None:
    groups = (ROOT / "frontend" / "src" / "groups.ts").read_text(encoding="utf-8")
    assert groups.count('home: "S11"') == 5, "كل مجموعة يجب أن تهبط على «اليوم»"
    src = TODAY.read_text(encoding="utf-8")
    # كل رقم في «اليوم» يأتي من مسار قائم، وكل بطاقة لها طريق
    for path in ("/api/work-orders-active", "/api/sales-invoices", "/api/purchase-orders", "/api/parties/customers"):
        assert path in src, f"«اليوم» لا يقرأ {path}"
    assert "goto(" in src, "بطاقات «اليوم» بلا طريق إلى مكان التصرف"
    # فشل أي مسار لا يُسقط الشاشة
    assert src.count("catch") >= 4


def test_admin_can_open_settings_and_records_directly_without_a_master() -> None:
    assert not ADMIN_CONSOLE.exists()
    assert 'workstation === "F6" &&' in _app() and 'workstation === "S5" &&' in _app()
    assert set(k for k, gs in _screens() if "ADMIN" in gs) == {"S11", "F1", "F6", "S5"}


# --------------------------------------------------------------------------- #
# 2.9.1 — الشاشات القديمة لا تُلوّث القائمة (حتى لمدير النظام)
# --------------------------------------------------------------------------- #
def test_legacy_screens_are_not_listed_at_all() -> None:
    groups = (ROOT / "frontend" / "src" / "groups.ts").read_text(encoding="utf-8")
    assert 'if (groups.length === 0) return false;' in groups, "الشاشة المدمجة ([]) صارت تظهر في القائمة"
    # ولا في وضع «كل الشاشات» لمدير النظام
    assert groups.index('if (groups.length === 0) return false;') < groups.index('if (g === "ALL") return true;'), (
        "ترتيب الشروط يسمح للشاشات القديمة بالظهور في وضع «كل الشاشات»"
    )

    # 2.9.2 — طلب صاحب النظام: لا قسم «شاشات قديمة» إطلاقاً؛ الشاشات المدمجة تخرج من القائمة كلياً
    src = _app()
    assert "شاشات قديمة" not in src, "عاد قسم الشاشات القديمة إلى القائمة"
    assert "permittedAll.filter((w) => screenInGroup(w.userGroups, userGroup))" in src, "الشاشات المدمجة لا تُصفّى عبر تعريف المجموعة"


def test_handlers_passed_to_screens_are_stable() -> None:
    """2.9.2 — الجذر الحقيقي لتعليق الأزرار: دوال جديدة كل رسم + الشريط الحيّ يرسم كل ثانية."""
    src = _app()
    for fn in ("notify", "confirmCmd", "hasPerm"):
        assert f"const {fn} = useCallback(" in src, f"{fn} ليست ثابتة الهوية — ستُشعل حلقات جلب لا نهائية"
    assert 'const perms = user?.permissions;' in src, "hasPerm يجب أن تعتمد على مصفوفة الصلاحيات لا على user كاملاً"


def test_current_menu_has_no_retired_master_workstations() -> None:
    current = {k for k, gs in _screens() if gs}
    assert current == {"F1", "F2", "F3", "F4", "F5", "F7", "F8", "S1", "S2", "S4", "S6", "S7", "S9",
                       "S11", "S5", "F6", "S13", "S14", "S15", "S16"}
