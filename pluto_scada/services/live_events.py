"""نبض النظام الحيّ — ناقل أحداث واحد يوقظ كل الأجهزة لحظة حدوث أي عملية.

**المشكلة التي وُلد من أجلها:** كل شاشة كانت تجلب بياناتها مرة واحدة عند فتحها
(‏``useEffect(() => { reloadAll(); }, [mode])``)، فإذا أضاف الأدمن أمر شغل والمشغّل
فاتح صفحة أوامر الشغل، بقي المشغّل يرى صورة قديمة حتى يعمل Refresh — وهذا يعني أن
أي عملية على أي جهاز لا تظهر على بقية الأجهزة إلا بالصدفة.

**الحل:** سجل أحداث (journal) في الذاكرة + انتظار طويل (long-poll) يعيد الحدث في
نفس اللحظة:

1. كل طلب **كاتب** ناجح (``POST/PUT/PATCH/DELETE``) على ``/api/...`` يُسجّل حدثاً
   عبر الوسيط في ``main.py`` — بلا أن نعدّل مئات المسارات واحداً واحداً، فأي مسار
   جديد يشارك تلقائياً.
2. كل جهاز يحتفظ برقم آخر حدث رآه (``seq``) ويطلب ``GET /api/events?since=N``؛
   الخادم يُبقي الطلب معلّقاً حتى يحدث شيء (أو 20 ثانية) ثم يعيده فوراً.
3. لو انقطع الاتصال مدةً أطول من عمر السجل، يعيد الخادم ``resync: true`` فتحدّث
   الشاشة كل شيء — فلا تبقى شاشة «قديمة» أبداً.

التصميم مقصود أن يكون بسيطاً: لا Redis ولا وسيط خارجي، لأن النظام يعمل على خادم
واحد داخل المصنع. والأحداث تعيش في الذاكرة فقط (لا تُكتب في قاعدة البيانات).
"""

from __future__ import annotations

import asyncio
import threading
from collections import deque
from datetime import datetime
from typing import Any

#: عدد الأحداث المحفوظة للرجوع إليها بعد انقطاع قصير (~آلاف العمليات في الوردية)
JOURNAL_SIZE = 500

#: أقصى مدة يبقى فيها طلب الانتظار معلّقاً (ثانية) — أقصر من مهلة أي Proxy تقليدي
MAX_WAIT_SECONDS = 25.0

#: الطرق التي تُغيّر شيئاً — هي وحدها التي تُنتج أحداثاً
MUTATING_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})

#: مسارات لا تُنتج أحداثاً: نبض المستخدم نفسه لا يهم بقية الشاشات
_SILENT_PATHS = (
    "/api/live/events",   # الانتظار الطويل نفسه
    "/api/auth/login",    # لا يغيّر بيانات المصنع
    "/api/auth/refresh",
)


def describe_path(path: str) -> dict[str, Any]:
    """يستخرج من المسار: الكيان، المعرّف، والفعل.

    ``/api/work-orders/12/activate`` → ``entity="work-orders", ref="12", verb="activate"``
    """
    parts = [p for p in path.strip("/").split("/") if p]
    if parts and parts[0] == "api":
        parts = parts[1:]
    if not parts:
        return {"entity": "", "ref": None, "verb": None}
    entity = parts[0]
    rest = parts[1:]
    ref: str | None = None
    verb: str | None = None
    if rest:
        if rest[0].isdigit():
            ref = rest[0]
            if len(rest) > 1:
                verb = rest[1]
        else:
            verb = rest[0]
    return {"entity": entity, "ref": ref, "verb": verb}


class LiveEventBus:
    """سجل أحداث + إيقاظ المنتظرين، آمن للاستخدام من خيوط العمل (threads).

    مسارات FastAPI المتزامنة (``def``) تعمل في threadpool، أما الانتظار فيعمل على
    حلقة الأحداث. لذلك الإيقاظ يتم بـ ``loop.call_soon_threadsafe``.
    """

    def __init__(self, journal_size: int = JOURNAL_SIZE) -> None:
        self._lock = threading.Lock()
        self._seq = 0
        self._journal: deque[dict[str, Any]] = deque(maxlen=journal_size)
        self._waiters: set[tuple[Any, asyncio.Event]] = set()
        #: عدّاد إحصائي بسيط يُعرض في شاشة الصحة (لا يؤثر على المنطق)
        self.published_total = 0

    # ---------------------------------------------------------------- publishing
    def publish(
        self,
        *,
        path: str,
        method: str,
        status: int = 200,
        actor: str | None = None,
        origin: str | None = None,
        detail: str | None = None,
    ) -> dict[str, Any]:
        """يسجّل حدثاً ويوقظ كل المنتظرين فوراً. استدعِه من أي خيط."""
        info = describe_path(path)
        with self._lock:
            self._seq += 1
            event = {
                "seq": self._seq,
                "entity": info["entity"],
                "ref": info["ref"],
                "verb": info["verb"],
                "action": method.upper(),
                "path": path,
                "detail": detail,
                "actor": actor,
                "origin": origin,
                "status": status,
                "at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            }
            self._journal.append(event)
            waiters = list(self._waiters)
            self.published_total += 1
        for loop, signal in waiters:
            try:
                loop.call_soon_threadsafe(signal.set)
            except RuntimeError:
                # الحلقة أُغلقت (جهاز أغلق المتصفح) — لا شيء نفعله
                continue
        return event

    # ------------------------------------------------------------------ reading
    @property
    def latest_seq(self) -> int:
        with self._lock:
            return self._seq

    @property
    def waiting_clients(self) -> int:
        with self._lock:
            return len(self._waiters)

    def events_since(self, since: int) -> tuple[list[dict[str, Any]], bool]:
        """يرجع الأحداث بعد ``since`` وهل يحتاج العميل إعادة مزامنة كاملة.

        ``resync=True`` يحدث لو كان الرقم أقدم من أقدم حدث محفوظ (انقطاع طويل)، أو
        لو كان الرقم سالباً/غير منطقي (جهاز جديد أو ساعة شاشة أُعيد تحميلها).
        """
        with self._lock:
            if not self._journal:
                return [], since < 0
            oldest = self._journal[0]["seq"]
            latest = self._seq
        if since < 0 or since > latest:
            return [], True
        if since and since < oldest - 1:
            return [], True
        with self._lock:
            events = [e for e in self._journal if e["seq"] > since]
        return events, False

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return {
                "latest": self._seq,
                "journalled": len(self._journal),
                "oldest": self._journal[0]["seq"] if self._journal else None,
                "waiting_clients": len(self._waiters),
                "published_total": self.published_total,
            }

    # ------------------------------------------------------------------ waiting
    async def wait_for_events(self, since: int, timeout: float = 20.0) -> dict[str, Any]:
        """انتظار طويل: يعود فور وقوع حدث بعد ``since`` أو بعد ``timeout``."""
        events, resync = self.events_since(since)
        if events or resync:
            return self._payload(events, resync)

        loop = asyncio.get_running_loop()
        signal = asyncio.Event()
        entry = (loop, signal)
        with self._lock:
            self._waiters.add(entry)
        deadline = loop.time() + max(0.0, min(timeout, MAX_WAIT_SECONDS))
        try:
            while True:
                remaining = deadline - loop.time()
                if remaining <= 0:
                    break
                signal.clear()
                try:
                    await asyncio.wait_for(signal.wait(), timeout=remaining)
                except asyncio.TimeoutError:
                    break
                events, resync = self.events_since(since)
                if events or resync:
                    return self._payload(events, resync)
        finally:
            with self._lock:
                self._waiters.discard(entry)
        events, resync = self.events_since(since)
        return self._payload(events, resync)

    def _payload(self, events: list[dict[str, Any]], resync: bool) -> dict[str, Any]:
        return {
            "seq": self._seq,
            "events": events,
            "resync": resync,
            "waiting_clients": self.waiting_clients,
        }


#: الناقل الواحد لكل العملية (workstation/شاشات/خادم)
live_bus = LiveEventBus()


def should_publish(method: str, path: str, status: int) -> bool:
    """هل هذا الطلب يستحق أن يوقظ بقية الأجهزة؟"""
    if method.upper() not in MUTATING_METHODS:
        return False
    if status >= 400:
        return False
    if not path.startswith("/api/"):
        return False
    return not any(path.startswith(p) for p in _SILENT_PATHS)
