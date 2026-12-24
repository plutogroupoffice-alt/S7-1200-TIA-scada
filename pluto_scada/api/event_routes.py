"""مسارات «نبض النظام»: ينتظرها كل جهاز ليعرف أن شيئاً تغيّر في المصنع.

الشاشات لا تسأل «هل تغيّر شيء؟» كل ثانية (إهدار) ولا تجلس بلا تحديث (كارثة)،
بل تُبقي طلباً واحداً معلّقاً على الخادم؛ ويعود هذا الطلب في **نفس اللحظة** التي
تُنفّذ فيها أي عملية من أي جهاز، فيعيد كل جهاز جلب بياناته.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query

from pluto_scada.api.deps import AuthContext, get_current_user
from pluto_scada.services.live_events import MAX_WAIT_SECONDS, live_bus

router = APIRouter(prefix="/api/live", tags=["live"])


@router.get("/events")
async def poll_live_events(
    since: int = Query(0, ge=-1, description="آخر رقم حدث رآه هذا الجهاز"),
    timeout: float = Query(20.0, ge=0.0, le=MAX_WAIT_SECONDS, description="أقصى مدة انتظار (ثانية)"),
    ctx: AuthContext = Depends(get_current_user),
):
    """انتظار طويل لأحداث العمليات.

    - ``timeout=0`` → إجابة فورية (مفيدة عند فتح الشاشة أو استئناف التبويب).
    - ``resync=true`` → الجهاز غاب طويلاً؛ عليه إعادة جلب كل شيء.

    المسار ``/api/live/events`` مقصود: ``/api/events`` محجوز لسجل أحداث المصنع
    (``mes_routes``) منذ الإصدارات الأولى، ولا يجوز أن يتصادم معه النبض.
    """
    payload = await live_bus.wait_for_events(since, timeout)
    payload["user"] = ctx.username
    return payload


@router.get("/state")
def live_events_state(ctx: AuthContext = Depends(get_current_user)):
    """حالة الناقل — تُعرض في شاشة الصحة/المتابعة للمهندس."""
    state = live_bus.snapshot()
    state["user"] = ctx.username
    return state
