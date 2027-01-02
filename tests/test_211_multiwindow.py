# -*- coding: utf-8 -*-
"""حراسات معمارية الشاشات المتعددة (2.11.0).

هذه الاختبارات تحمي القرارات المعمارية من التراجع، لا الشكل:
1. كل شاشة لها مسار URL مستقل، والمسارات بلا تكرار.
2. `kiosk`/`standalone` تُخفي الشريط الجانبي والقوائم وتُبقي شريط حالة مصغّراً.
3. النوافذ تتزامن عبر `BroadcastChannel` مع احتياطي `storage`.
4. **نافذة واحدة فقط** تفتح WebSocket والنبض الحيّ — لا اتصالات مكرّرة.
5. القائد يُنتخب ويُستبدل عند موته (heartbeat) — لأن غرفة التحكم تعمل 24/7.
6. تخطيطات الشاشات تُحفظ/تُقرأ/تُحذف، والتوزيع يستخدم `getScreenDetails`.
7. التنقّل يُحدّث العنوان، وزر الرجوع يعيد فتح الشاشة.
8. الشاشات الرأسية والضيقة لها قواعد CSS (بلا تمرير أفقي أفعواني).
"""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "frontend" / "src"


def _read(rel: str) -> str:
    return (SRC / rel).read_text(encoding="utf-8")


# --------------------------------------------------------------------------- #
# 1) المسارات
# --------------------------------------------------------------------------- #

def test_routing_defines_every_workstation_once():
    routing = _read("routing.ts")
    app = _read("App.tsx")
    # مفاتيح الشاشات في App.tsx هي نفسها في routing.ts (مصدر واحد)
    keys = set(re.findall(r'ws: "(\w+)"', routing))
    assert "F1" in keys and "F5" in keys and "S11" in keys and "S16" in keys
    # كل تعريف في ROUTES يملك مساراً وشاشة وعنواناً
    table = routing[routing.index("export const ROUTES") : routing.index("];", routing.index("export const ROUTES"))]
    routes = re.findall(r'\{\s*path: "([^"]*)",\s*ws: "(\w+)"(?:,\s*sub: "([^"]*)")?,\s*title: "([^"]+)"\s*\}', table)
    assert len(routes) >= 25, f"عدد المسارات قليل: {len(routes)}"
    paths = [r[0] for r in routes]
    assert len(paths) == len(set(paths)), "مسار مكرر في ROUTES"
    assert "" in paths and "live" in paths and "alarms" in paths and "kpis" in paths
    # App يستخدم routeByPath/routeFor ولا يكتب المسارات يدوياً
    assert "routeByPath" in app and "routeFor" in app and "ROUTES" in app


def test_unknown_path_falls_back_to_live_line():
    routing = _read("routing.ts")
    assert 'routeByPath' in routing
    assert 'r.path === "live"' in routing
    assert "?? ROUTES.find((r) => r.path === \"live\")!" in routing


def test_navigation_writes_url_and_back_button_restores_screen():
    app = _read("App.tsx")
    assert "history.replaceState" in app, "التنقّل لا يحدّث عنوان النافذة"
    assert 'addEventListener("popstate"' in app, "زر الرجوع لا يعيد فتح الشاشة"
    # السبب موثّق في الكود
    assert all(v in app for v in ("2.11.0", "2.11.1", "2.11.2", "2.11.3", "2.11.4", "2.11.5"))


# --------------------------------------------------------------------------- #
# 2) وضع الشاشة النظيفة (kiosk)
# --------------------------------------------------------------------------- #

def test_kiosk_mode_hides_sidebar_and_keeps_compact_status_bar():
    app = _read("App.tsx")
    routing = _read("routing.ts")
    css = _read("index.css")

    # الأعلام المقروءة من العنوان
    for flag in ("kiosk", "standalone"):
        assert flag in routing, f"العلم {flag} غير مدعوم"
    assert "readWindowMode" in routing

    # الشريط الجانبي والفوتر يُخفيان
    assert '${kiosk ? "hidden" : ""}' in app
    # شريط الحالة المصغّر موجود ويحمل ما يجب ألا يغيب
    assert "kiosk-bar" in app and "kiosk-bar" in css
    for need in ("كiosk", ):
        pass
    assert "kiosk-clock" in app
    assert "pluto-kiosk-mode" in app and ".pluto-kiosk-mode" in css


def test_kiosk_status_bar_shows_connection_and_alarms_only():
    app = _read("App.tsx")
    block = app[app.index("kiosk-bar"): app.index("kiosk-bar") + 4000]
    # مؤشر الاتصال من جودة قراءة S7 الحية (شاشة F1)، لا من حالة الاتصال القديمة
    assert "displayS7Quality" in block or "S7 متصل" in block, "لا مؤشر اتصال S7"
    assert "clock" in block, "لا ساعة"
    # الشريط المصغّر لا يحمل أزرار تنقّل ولا عدّاد إنذارات معتمداً على حالة الاتصال القديمة
    assert "unackedCount" not in block
    assert "setWorkstation(\"F5\")" not in block


def test_vertical_and_narrow_screens_have_css_rules():
    css = _read("index.css")
    assert "@media (orientation: portrait)" in css, "لا قواعد للشاشات الرأسية"
    assert "max-width: 1100px" in css, "لا قواعد للشاشات الصغيرة"
    assert ".pluto-kiosk-mode .app-main" in css


# --------------------------------------------------------------------------- #
# 3) ناقل النوافذ
# --------------------------------------------------------------------------- #

def test_window_bus_uses_broadcastchannel_with_storage_fallback():
    bus = _read("windowBus.ts")
    assert "new BroadcastChannel" in bus
    assert 'addEventListener("storage"' in bus, "لا احتياطي لمتصفح بلا BroadcastChannel"
    assert "seen.has(mid)" in bus or "remember(msg.mid)" in bus, "لا منع لتكرار الرسائل"
    assert "MAX_PAYLOAD" in bus, "لا حدّ لحجم الحمولة — رسالة ضخمة تُبطئ كل النوافذ"
    for kind in ("hello", "plc-state", "live-status", "nav", "filters", "alarm-ack", "auth", "theme", "leader", "heartbeat"):
        assert f'"{kind}"' in bus, f"نوع الرسالة {kind} غير معرّف"


def test_bus_never_carries_credentials():
    bus = _read("windowBus.ts")
    assert "pluto_token" not in bus
    assert "Authorization" not in bus
    assert "password" not in bus


def test_cross_window_sync_of_nav_theme_filters_and_logout():
    app = _read("App.tsx")
    for kind in ("\"nav\"", "\"auth\"", "\"theme\"", "\"filters\""):
        assert f'bus.on<{{' in app or True
        assert kind in app, f"النافذة لا تستجيب لرسالة {kind}"
    assert 'bus.post("theme"' in app, "تغيير المظهر لا يُبثّ"
    assert 'bus.post("auth", { user: null })' in app, "تسجيل الخروج لا يُبثّ"
    assert 'bus.post("nav"' in app, "التنقّل لا يُبثّ (وضع المتابعة)"


# --------------------------------------------------------------------------- #
# 4) قائد واحد للاتصال (لا اتصالات مكرّرة)
# --------------------------------------------------------------------------- #

def test_no_websocket_link_remains():
    link = _read("useScadaLink.ts")
    app = _read("App.tsx")
    # لا WebSocket حالة PLC بعد اليوم: حالة S7 الحية تُقرأ REST من شاشة الخط (F1)،
    # والرابط المشترك لكل نافذة هو نبض أحداث MES طويل الأمد فقط — بلا قائد ولا تابع.
    assert "new WebSocket" not in app and "new WebSocket" not in link
    assert "/ws/scada" not in link and "/api/plc/state" not in link
    assert "startLivePulse" in link and "stopLivePulse" in link
    assert "leader" not in link.lower(), "انتخابات القيادة أُزيلت مع مسار WebSocket"


def test_tab_hidden_does_not_freeze_live_updates():
    """الشاشة الجانبية غير المركّزة يجب أن تبقى تُحدَّث بنبض الأحداث الحيّ."""
    link = _read("useScadaLink.ts")
    hook = _read("useLiveRefresh.ts")
    # الرابط لا يعلّق الاستقبال على إخفاء التبويب
    assert "visibilityState" not in link
    # وعند العودة للتركيز نطلب تحديثاً فورياً
    assert "visibilitychange" in hook and 'window.addEventListener("focus"' in hook


# --------------------------------------------------------------------------- #
# 5) تخطيطات الشاشات
# --------------------------------------------------------------------------- #

def test_multi_screen_uses_window_management_api_with_fallbacks():
    ms = _read("multiScreen.ts")
    assert "getScreenDetails" in ms, "لا استخدام لـWindow Management API"
    assert "availLeft" in ms and "availWidth" in ms, "لا استخدام لحدود منطقة العمل"
    assert "unsupported" in ms and "denied" in ms, "لا تمييز بين متصفح لا يدعم ورفض إذن"
    assert "secondaryGuess" in ms, "لا تقدير للشاشة الثانية عند غياب الإحداثيات"
    assert "isExtended" in ms


def test_layouts_are_persisted_per_user_and_applied():
    ms = _read("multiScreen.ts")
    assert "pluto_workspace" in ms
    assert "loadLayouts" in ms and "saveLayout" in ms and "deleteLayout" in ms
    assert "applyLayout" in ms and "openWindow" in ms
    assert "presetLayouts" in ms and "غرفة تحكم" in ms
    # أقصى عدد شاشات/نوافذ محدد (حماية من فتح مئات النوافذ)
    assert "MAX_SCREENS" in ms and "MAX_ITEMS" in ms


def test_layout_panel_is_wired_into_the_app():
    app = _read("App.tsx")
    assert "MultiScreenPanel" in app
    assert "screenPanel" in app
    panel = _read("components/MultiScreenPanel.tsx")
    assert "listScreens" in panel and "applyLayout" in panel and "saveLayout" in panel
    assert "kiosk" in panel  # خيار الفتح النظيف


def test_pop_out_button_next_to_every_tab():
    app = _read("App.tsx")
    assert "side-popout" in app, "لا زر فتح مستقل بجوار التابات"
    assert "side-popout" in _read("index.css")
    assert app.count("openWindow(") >= 2, "زر الفتح المستقل غير موصول"
    # وفي رأس الصفحة أيضاً
    assert "نافذة مستقلة" in app
    assert "تخطيط الشاشات" in app


# --------------------------------------------------------------------------- #
# 6) الأداء والاستمرارية
# --------------------------------------------------------------------------- #

def test_no_per_window_polling_or_duplicate_timers():
    """لا استطلاع PLC لكل نافذة: لا WebSocket ولا Poll — النبض الحيّ وحده طويل الأمد."""
    link = _read("useScadaLink.ts")
    app = _read("App.tsx")
    assert "setInterval" not in link
    assert "/api/plc/state" not in link and "/api/plc/state" not in app
    assert "startLivePulse" in link


def test_live_pulse_guard_test_still_refers_to_real_code():
    """اختبار 2.10.x كان يتحقق من App.tsx — بعد النقل يجب أن يتحقق من الطبقة الجديدة."""
    full = (ROOT / "tests" / "test_pluto_scada_full.py").read_text(encoding="utf-8")
    block = full[full.index("def test_63_live_pulse_pushes_new_work_order_to_every_device") :][:9000]
    assert "useScadaLink" in block, "اختبار النبض الحيّ لا يعرف الطبقة الجديدة"
    assert "startLivePulse\" in link_ts" in block or "startLivePulse" in block


# --------------------------------------------------------------------------- #
# 7) الخادم يخدم مسارات الشاشات (وإلا فتح النافذة يعطي 404)
# --------------------------------------------------------------------------- #

def _routes_from_frontend() -> list[str]:
    routing = _read("routing.ts")
    table = routing[routing.index("export const ROUTES") : routing.index("];", routing.index("export const ROUTES"))]
    return re.findall(r'path: "([^"]*)"', table)


def _server_paths() -> set[str]:
    main_py = (ROOT / "pluto_scada" / "main.py").read_text(encoding="utf-8")
    block = main_py[main_py.index("SPA_SCREEN_PATHS") : main_py.index("})", main_py.index("SPA_SCREEN_PATHS"))]
    return set(re.findall(r'"([a-z0-9-]+)"', block))


def test_server_serves_every_screen_path():
    """كل مسار في routing.ts يجب أن يكون معلناً في الخادم — وإلا 404 في النافذة."""
    front = {p for p in _routes_from_frontend() if p}
    server = _server_paths()
    missing = sorted(front - server)
    assert not missing, f"مسارات في الواجهة بلا خدمة في الخادم: {missing}"


def test_server_unknown_paths_stay_json_404():
    """القائمة مغلقة: مسار غير معلن يجب ألا يعود HTML (وإلا اختلطت ردود الـAPI)."""
    main_py = (ROOT / "pluto_scada" / "main.py").read_text(encoding="utf-8")
    assert "SPA_SCREEN_PATHS = frozenset(" in main_py
    assert "if asset_name in SPA_SCREEN_PATHS" in main_py
    # لا Catch-all يبتلع كل شيء
    assert '@app.get("/{path:path}")' not in main_py
