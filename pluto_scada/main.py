"""FastAPI Application Entrypoint for PLUTO SCADA & FACTORY MANAGEMENT SYSTEM."""

from __future__ import annotations

import os
import time
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from sqlalchemy import select
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from pluto_scada import __product__, __version__
from fastapi import Depends

from pluto_scada.api.deps import get_current_user
from pluto_scada.api import (
    accounting_routes,
    assets_treasury_routes,
    auth_routes,
    document_routes,
    document_tx_routes,
    expenses_routes,
    inventory_routes,
    invoices_routes,
    mes_routes,
    plc_routes,
    report_routes,
    maintenance_routes,
    mrp_routes,
    ops_routes,
    party_routes,
    purchases_routes,
    purchasing_routes,
    record_routes,
    sales_routes,
    toll_routes,
)
from pluto_scada.api import catalog_routes, event_routes
from pluto_scada.config import DB_PATH, WEB_DIR
from pluto_scada.db.bootstrap import bootstrap_database
from pluto_scada.runtime.scada_runtime import runtime_instance
from pluto_scada.runtime.logging_config import get_logger, setup_logging
from pluto_scada.security import decode_access_token
from pluto_scada.services.live_events import live_bus, should_publish
from pluto_scada.timeutil import local_now, tz_label


@asynccontextmanager
async def lifespan(_app: FastAPI):
    setup_logging()
    get_logger("app").info("PLUTO SCADA starting — plant time %s", local_now().strftime("%Y-%m-%d %H:%M:%S"))
    bootstrap_database()
    # 2.10.13 — لا زرع لبيانات عرض في الخلفية إطلاقاً.
    #
    # كان الإقلاع يزرع «سنة كاملة» مُختلقة: موردون وعملاء بأسماء وهمية، فواتير
    # وتحصيلات ورواتب وتوقفات معدات لم تحدث، كلها موسومة DEMO-YEAR. النتيجة أن
    # أي رقم على الشاشة قد يكون مُختلقاً، ولا سبيل للتمييز بلا فلترة. صار
    # التأسيس **كتالوجاً فقط** (خامات، تركيبات، قطع غيار) بأرصدة مقيَّدة، وكل
    # حركة بعده يقوم بها المستخدم بنفسه.
    #
    # من يريد بيانات عرض لتدريب/عرض تجاري يشغّلها صراحةً:
    #     python scripts/seed_demo_year.py
    await runtime_instance.start()
    try:
        yield
    finally:
        await runtime_instance.stop()


# Interactive API docs expose every route, schema and permission to any browser on the
# plant LAN. Off by default; a technician can switch them on with PLUTO_ENABLE_DOCS=1.
DOCS_ENABLED = os.environ.get("PLUTO_ENABLE_DOCS", "0").strip().lower() in ("1", "true", "yes", "on")

# Native OpenTelemetry instrumentation is switched off on purpose:
#   1. This is an offline plant-LAN HMI — no collector, no exporter, no traces to send.
#   2. In the frozen Windows build the telemetry middleware crashed every request
#      (`TypeError: get_logger() takes 1 positional argument but 3 were given` from
#      fastapi.telemetry._asgi) because a global logger provider was configured by the
#      bundled OpenTelemetry while the resolved get_logger had a different signature.
# Turning it off makes startup deterministic on every machine (CI smoke test proved it).
app = FastAPI(
    title=__product__,
    version=__version__,
    lifespan=lifespan,
    telemetry={"tracing": False, "metrics": False, "logs": False, "operation_spans": False},
    docs_url="/docs" if DOCS_ENABLED else None,
    redoc_url="/redoc" if DOCS_ENABLED else None,
    openapi_url="/openapi.json" if DOCS_ENABLED else None,
)

_SERVER_STARTED_AT = time.monotonic()


# Same-origin LAN app by default; external origins require explicit opt-in via PLUTO_CORS_ORIGINS.
_CORS_ORIGINS = [
    origin.strip()
    for origin in os.environ.get("PLUTO_CORS_ORIGINS", "").split(",")
    if origin.strip()
]
if _CORS_ORIGINS:
    app.add_middleware(
        CORSMiddleware,
        allow_origins=_CORS_ORIGINS,
        allow_credentials=False,
        allow_methods=["*"],
        allow_headers=["*"],
    )

# Hardening headers for a control-room display that is always on a plant LAN.
# frame-ancestors keeps the Arena preview usable while still blocking foreign framing.
# frame-src blob: is **required**: the in-app document viewer renders every printed sheet
# inside <iframe src="blob:…">. Without it the browser blocks the frame and shows
# «This content is blocked. Contact the site owner to fix the issue.» instead of the paper.
SECURITY_CSP = (
    "default-src 'self'; "
    "img-src 'self' data: blob:; "
    "font-src 'self' data:; "
    "style-src 'self' 'unsafe-inline'; "
    "script-src 'self'; "
    "connect-src 'self' ws: wss:; "
    "frame-src 'self' blob:; "
    "child-src 'self' blob:; "
    "object-src 'none'; "
    "base-uri 'self'; "
    "form-action 'self'; "
    "frame-ancestors 'self' https://*.e2b.app"
)


@app.get("/api/system/access")
def system_access(request: Request):
    """عنوان الدخول من أجهزة المصنع على نفس الشبكة (يظهر في شاشة الدخول).

    متاح قبل تسجيل الدخول لأنه جواب سؤال «أكتب إيه في المتصفح؟» — ولا يكشف أي
    بيانات عن المصنع أو النسخة أو المستخدمين، فقط عنوان هذا الجهاز على الشبكة.
    """
    from pluto_scada.services.network_service import DEFAULT_PORT, access_info

    host = request.headers.get("host") or ""
    port = request.url.port
    if port is None:
        port = int(host.rsplit(":", 1)[1]) if ":" in host else DEFAULT_PORT
    return access_info(port, request_host=host)


@app.get("/api/system/version")
def system_version(ctx=Depends(get_current_user)):
    """نسخة النظام كما هي مبنية فعلاً — تعرضها الواجهة في الشريط الجانبي.

    كانت النسخة مكتوبة يدوياً في الواجهة فتظل قديمة بعد كل تحديث، وهذا يجعل المستخدم
    يشك أن التحديث لم يُثبَّت. المصدر الآن هو حزمة السيرفر نفسها.
    """
    return {
        "product": __product__,
        "version": __version__,
        "plant_time": local_now().strftime("%Y-%m-%d %H:%M:%S"),
        "timezone": tz_label(),
        "user": getattr(ctx, "username", None),
        "role": getattr(ctx, "role_code", None),
    }


@app.get("/api/system/runtime")
def system_runtime(ctx=Depends(get_current_user)):
    """Authenticated runtime diagnostics for the SCADA Runtime host & operations view."""
    db_size_mb = 0.0
    try:
        if DB_PATH.exists():
            db_size_mb = round(DB_PATH.stat().st_size / (1024 * 1024), 2)
    except OSError:
        db_size_mb = 0.0
    return {
        "product": __product__,
        "version": __version__,
        "pid": os.getpid(),
        "uptime_s": round(max(0.0, time.monotonic() - _SERVER_STARTED_AT), 1),
        "operating_mode": runtime_instance.operating_mode,
        "data_quality": runtime_instance.compute_data_quality(),
        "ws_clients": len(runtime_instance._ws_clients),
        "db_size_mb": db_size_mb,
        "plant_time": local_now().strftime("%Y-%m-%d %H:%M:%S"),
        "timezone": tz_label(),
        "user": getattr(ctx, "username", None),
    }


@app.middleware("http")
async def security_headers(request: Request, call_next):
    resp = await call_next(request)
    resp.headers.setdefault("X-Content-Type-Options", "nosniff")
    resp.headers.setdefault("Referrer-Policy", "same-origin")
    resp.headers.setdefault("X-Permitted-Cross-Domain-Policies", "none")
    resp.headers.setdefault("Permissions-Policy", "geolocation=(), microphone=(), camera=()")
    resp.headers.setdefault("Content-Security-Policy", SECURITY_CSP)
    return resp


app.include_router(auth_routes.router)
app.include_router(plc_routes.router)
app.include_router(mes_routes.router)
app.include_router(inventory_routes.router)
app.include_router(report_routes.router)
app.include_router(maintenance_routes.router)
app.include_router(sales_routes.router)
# 2.10.0 — مركز الفواتير: جدول واحد للقراءة، ونموذج واحد للكتابة فوق الخدمات القائمة
app.include_router(invoices_routes.router)
# 2.10.0 — مركز المشتريات: جدول واحد لأوامر الشراء وفواتير الموردين
app.include_router(purchases_routes.router)
app.include_router(accounting_routes.router)
app.include_router(purchasing_routes.router)
app.include_router(assets_treasury_routes.router)
app.include_router(mrp_routes.router)
app.include_router(ops_routes.router)
app.include_router(toll_routes.router)
app.include_router(document_routes.router)
app.include_router(document_tx_routes.router)
app.include_router(record_routes.router)
app.include_router(expenses_routes.router)
app.include_router(party_routes.router)
app.include_router(event_routes.router)
app.include_router(catalog_routes.router)


def _request_actor(request: Request) -> tuple[str | None, str | None]:
    """(اسم المستخدم، معرّف هذا الجهاز) — ليعرف كل جهاز أن الحدث ليس من نفسه."""
    actor = None
    raw = request.headers.get("x-pluto-token") or ""
    if not raw:
        auth = request.headers.get("authorization") or ""
        if auth.lower().startswith("bearer "):
            raw = auth.split(" ", 1)[1]
    if raw:
        payload = decode_access_token(raw.strip())
        if payload:
            actor = payload.get("sub")
    origin = (request.headers.get("x-client-key") or "").strip()[:64] or None
    return actor, origin


@app.middleware("http")
async def broadcast_business_events(request: Request, call_next):
    """كل عملية كاتبة **ناجحة** تُوقظ بقية الأجهزة في نفس اللحظة.

    وضع النبض هنا — في وسيط واحد — مقصود: أي مسار جديد يُضاف للنظام يشارك في
    التحديث اللحظي تلقائياً، بدل أن ننسى استدعاءه في كل نقطة كتابة (وهو بالضبط
    سبب العطل الذي جعل أمر شغل جديداً لا يظهر عند المشغّل).
    """
    response = await call_next(request)
    try:
        path = request.url.path
        if should_publish(request.method, path, response.status_code):
            actor, origin = _request_actor(request)
            live_bus.publish(
                path=path,
                method=request.method,
                status=response.status_code,
                actor=actor,
                origin=origin,
            )
    except Exception:  # النبض لا يجوز أن يُفشل العملية نفسها أبداً
        get_logger("live").exception("failed to publish live event for %s %s", request.method, request.url.path)
    return response


@app.get("/api/health")
def health_check():
    # Anonymous probe: confirms the server is alive without advertising the version,
    # the operating mode or the data-quality state of the plant.
    return {
        "status": "ok",
        "plant_time": local_now().strftime("%Y-%m-%d %H:%M:%S"),
        "timezone": tz_label(),
    }


@app.middleware("http")
async def disable_static_caching(request: Request, call_next):
    resp = await call_next(request)
    if request.url.path == "/":
        resp.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    return resp


def _ws_authorized(payload: dict) -> bool:
    """A live-line socket needs an active user, a valid session and `scada.view`."""
    from pluto_scada.db import engine as db_engine
    from pluto_scada.db.models import User
    from pluto_scada.services.session_service import get_session_id

    try:
        with db_engine.db_session() as s:
            if str(payload.get("sid") or "") != get_session_id(s):
                return False
            user = s.scalar(select(User).where(User.id == int(payload["uid"]), User.is_active.is_(True)))
            if user is None or user.role is None:
                return False
            return "scada.view" in {p.code for p in user.role.permissions}
    except Exception:
        get_logger("ws").exception("websocket authorization check failed")
        return False


def _ws_token_from_handshake(ws: WebSocket, query_token: str | None) -> tuple[str | None, str | None]:
    """Prefer cookie or Sec-WebSocket-Protocol over URL query tokens (avoids URL logging)."""
    cookie_tok = ws.cookies.get("pluto_token")
    if cookie_tok:
        return cookie_tok, None
    proto_hdr = ws.headers.get("sec-websocket-protocol") or ""
    for part in proto_hdr.split(","):
        p = part.strip()
        if p.startswith("pluto-auth."):
            return p[len("pluto-auth.") :], p
    return query_token, None


@app.websocket("/ws/scada")
async def scada_websocket(ws: WebSocket, token: str | None = None):
    eff_tok, subproto = _ws_token_from_handshake(ws, token)
    payload = decode_access_token(eff_tok) if eff_tok else None
    if not payload or not _ws_authorized(payload):
        await ws.close(code=4401)
        return
    await runtime_instance.register_ws(ws, subprotocol=subproto)
    try:
        while True:
            await ws.receive_text()
    except WebSocketDisconnect:
        runtime_instance.unregister_ws(ws)
    except Exception:
        runtime_instance.unregister_ws(ws)


if (WEB_DIR / "assets").exists():
    app.mount("/assets", StaticFiles(directory=str(WEB_DIR / "assets")), name="assets")

# 2.10.17 — أُزيل مسار `/pluto-logo.png`: صورة الترس/السنبلة مرفوضة ولا وجود لها
# في التطبيق. المسار يرجع 404 من الآن، وأي طلب قديم له لا يعرض صورة مخزَّنة.
# الهوية البصرية: الشعار الرسمي (PLUTO GROUP) + العلامة PG + النص.

# شعار مجموعة PLUTO (الشعار الرسمي بالألوان: البرتقالي والكحلي والأبيض)
@app.get("/pluto-group-logo.png", include_in_schema=False)
def serve_pluto_group_logo():
    logo = WEB_DIR / "pluto-group-logo.png"
    if not logo.exists():
        raise HTTPException(status_code=404, detail="لم يُوضع ملف الشعار بعد")
    return FileResponse(str(logo), media_type="image/png", headers={"Cache-Control": "no-cache"})


# شعار مجموعة PLUTO بخلفية **شفافة** — نسخة صفحة الدخول (2.10.4).
# لا يُخدَم تلقائياً: الأصول في جذر الموقع تُقدَّم من قائمة صريحة، وأي ملف غير مسجّل هنا
# يرجع 404 فيظهر الشعار مكسوراً (حدث فعلاً قبل تسجيله). يُقرأ من الواجهة المبنية،
# ثم من مجلد المصدر كي يعمل التشغيل التطويري ولو كانت الواجهة المبنية قديمة.
@app.get("/pluto-group-logo-transparent.png", include_in_schema=False)
def serve_pluto_group_logo_transparent():
    for folder in (WEB_DIR, WEB_DIR.parent.parent / "frontend" / "public"):
        logo = folder / "pluto-group-logo-transparent.png"
        if logo.exists():
            return FileResponse(str(logo), media_type="image/png", headers={"Cache-Control": "no-cache"})
    raise HTTPException(status_code=404, detail="لم يُوضع ملف الشعار الشفاف بعد")


# العلامة المفردة (المونوجرام PG) — تُطبع صغيرة في فوتر كل ورقة بدل الشعار الكامل
# (الشعار الكامل بخط "PLUTO GROUP" لا يُقرأ عند 14px، لذلك نستخدم العلامة وحدها)
@app.get("/pluto-mark.png", include_in_schema=False)
def serve_pluto_mark():
    mark = WEB_DIR / "pluto-mark.png"
    if not mark.exists():
        raise HTTPException(status_code=404, detail="لم يُوضع ملف العلامة بعد")
    return FileResponse(str(mark), media_type="image/png", headers={"Cache-Control": "no-cache"})


# أيقونات التطبيق وملف الـmanifest (من شعار PLUTO GROUP) — تُخدَم من جذر الموقع
_APP_ASSETS = {
    "favicon.ico": "image/x-icon",
    "favicon-32.png": "image/png",
    "apple-touch-icon.png": "image/png",
    "icon-192.png": "image/png",
    "icon-512.png": "image/png",
    "pluto-app-icon.png": "image/png",
    "manifest.webmanifest": "application/manifest+json",
}


# 2.11.0 — كل شاشة صار لها مسار URL مستقل حتى تُفتح في نافذة على شاشة أخرى
# (`/alarms` · `/live` · `/kpis` …). بلا هذه القائمة يعطي الخادم 404 عند إعادة
# تحميل نافذة أو فتحها مباشرة، فيفقد قرار «كل تاب = نافذة» قيمته كلها.
#
# القائمة **مغلقة** (لا Catch-all): لا يجوز أن يبتلع مسار الشاشات أي طلب آخر
# فيتحول 404 حقيقي إلى صفحة HTML تُخلط في ردود API. أي مسار جديد يُضاف في
# `frontend/src/routing.ts` يجب أن يُضاف هنا أيضاً — والاختبار
# `tests/test_211_multiwindow.py::test_server_serves_every_screen_path` يفرض ذلك.
SPA_SCREEN_PATHS = frozenset({
    "live", "production", "produce", "batches", "kpis",
    "recipes", "mix-calculator", "delivery",
    "alarms", "equipment", "reports",
    "accounting", "expenses", "parties", "custody", "invoices",
    "treasury", "assets", "materials", "material-ledger",
    "spares", "purchases", "products", "maintenance", "oee",
    "planning", "system", "records",
})


def _serve_spa():
    """صفحة التطبيق الواحدة — تُقرأ الشاشة من المسار في المتصفح."""
    return FileResponse(str(WEB_DIR / "index.html"), headers={"Cache-Control": "no-cache"})


@app.get("/{asset_name}", include_in_schema=False)
def serve_app_asset(asset_name: str):
    """أيقونة التطبيق / manifest — تُقرأ من الواجهة المبنية ثم من المصدر.

    ملاحظة 2.11.0: مسار الشاشة يصل إلى هنا أيضاً لأن FastAPI يطابق المسار الواحد
    بهذا التعريف أولاً — لذلك نُمرّره إلى صفحة التطبيق بدل 404.
    """
    if asset_name in SPA_SCREEN_PATHS:
        return _serve_spa()
    media = _APP_ASSETS.get(asset_name)
    if media is None:
        raise HTTPException(status_code=404, detail="Not Found")
    for folder in (WEB_DIR, WEB_DIR.parent.parent / "frontend" / "public"):
        f = folder / asset_name
        if f.exists():
            return FileResponse(str(f), media_type=media, headers={"Cache-Control": "no-cache"})
    raise HTTPException(status_code=404, detail="لم يُولَّد ملف الأيقونة بعد")


@app.get("/", include_in_schema=False)
def serve_spa_index():
    return _serve_spa()
