/* نبض النظام الحيّ — محرّك واحد في المتصفح يوقظ كل الشاشات لحظة حدوث أي عملية.
 *
 * الفكرة: بدل أن تسأل كل شاشة «هل تغيّر شيء؟» كل ثانية (إهدار للشبكة) أو تجلس
 * بلا سؤال أبداً (وهو العطل: أمر شغل جديد لا يظهر عند المشغّل إلا بعمل Refresh)،
 * نُبقي **طلباً واحداً معلّقاً** على الخادم:
 *
 *     GET /api/live/events?since=<آخر رقم رأيناه>&timeout=20
 *
 * الخادم لا يجيب حتى تحدث عملية من أي جهاز، فيعود الطلب في نفس اللحظة بالحدث،
 * ثم نعيد فتحه فوراً. أقصى تأخير = زمن الشبكة المحلية (أجزاء من الثانية).
 *
 * - كل حدث يحمل رقماً متزايداً `seq`؛ عند إعادة الاتصال نطلب «ما بعد آخر رقم
 *   رأيناه» فقط، فلا نضيّع حدثاً ولا نكرّره.
 * - لو غاب الجهاز مدةً أطول من عمر سجل الخادم، يرد `resync: true` فنطلب من كل
 *   شاشة إعادة تحميل كاملة.
 * - حدث من نفس التبويب (نفس `X-Client-Key`) لا يُطلق تحديثاً، لأن الشاشة حدّثت
 *   نفسها بعد عمليتها أصلاً.
 */

import { CLIENT_KEY, getAuthToken } from "./api";

export interface LiveEvent {
  /** رقم متزايد على مستوى الخادم */
  seq: number;
  /** الكيان: work-orders · batches · parties · sales-invoices … أو "*" لإعادة مزامنة */
  entity: string;
  ref: string | null;
  verb: string | null;
  /** HTTP verb: POST / PUT / PATCH / DELETE (أو RESYNC / FOCUS) */
  action: string;
  /** المسار الكامل — الشاشات تُطابق عليه: "/api/work-orders" */
  path: string;
  actor: string | null;
  origin: string | null;
  status: number;
  at: string;
}

export type LiveStatus = "idle" | "live" | "reconnecting" | "paused";

const eventListeners = new Set<(event: LiveEvent) => void>();
const statusListeners = new Set<(status: LiveStatus) => void>();

let seq = 0;
let running = false;
let retry = 0;
let status: LiveStatus = "idle";
let inflight: AbortController | null = null;
let timer: number | null = null;

function setStatus(next: LiveStatus): void {
  if (status === next) return;
  status = next;
  statusListeners.forEach((fn) => {
    try {
      fn(next);
    } catch {
      /* شاشة أُغلقت */
    }
  });
}

function emit(event: LiveEvent): void {
  eventListeners.forEach((fn) => {
    try {
      fn(event);
    } catch {
      /* شاشة أُغلقت في منتصف التحديث */
    }
  });
}

/** يشترك في أحداث العمليات. يرجع دالة إلغاء الاشتراك. */
export function onLiveEvent(fn: (event: LiveEvent) => void): () => void {
  eventListeners.add(fn);
  return () => {
    eventListeners.delete(fn);
  };
}

/** يشترك في حالة الاتصال (لعرض مؤشر «لحظي» في الشريط العلوي). */
export function onLiveStatus(fn: (status: LiveStatus) => void): () => void {
  statusListeners.add(fn);
  fn(status);
  return () => {
    statusListeners.delete(fn);
  };
}

export function getLiveStatus(): LiveStatus {
  return status;
}

function schedule(delayMs: number): void {
  if (!running) return;
  if (timer !== null) window.clearTimeout(timer);
  timer = window.setTimeout(() => {
    timer = null;
    void pump();
  }, delayMs);
}

async function pump(): Promise<void> {
  if (!running) return;
  const token = getAuthToken();
  if (!token) {
    setStatus("paused");
    schedule(4000);
    return;
  }
  inflight?.abort();
  inflight = new AbortController();
  try {
    const res = await fetch(`/api/live/events?since=${seq}&timeout=20`, {
      headers: {
        "X-Pluto-Token": token,
        Authorization: `Bearer ${token}`,
        "X-Client-Key": CLIENT_KEY,
      },
      credentials: "same-origin",
      cache: "no-store",
      signal: inflight.signal,
    });
    if (res.status === 401) {
      // الجلسة انتهت — لا نُغرق الخادم بطلبات؛ شاشة الدخول ستُستدعى من app.ts
      setStatus("paused");
      schedule(20000);
      return;
    }
    if (!res.ok) throw new Error(`live ${res.status}`);
    const data = await res.json();
    retry = 0;
    setStatus("live");
    if (data?.resync) {
      const latest = Number(data?.seq);
      if (Number.isFinite(latest)) seq = latest;
      emit({
        seq,
        entity: "*",
        ref: null,
        verb: null,
        action: "RESYNC",
        path: "*",
        actor: null,
        origin: null,
        status: 200,
        at: new Date().toISOString(),
      });
    } else {
      for (const raw of (data?.events || []) as LiveEvent[]) {
        const value = Number(raw?.seq);
        if (!Number.isFinite(value) || value <= seq) continue;
        seq = value;
        if (raw.origin && raw.origin === CLIENT_KEY) continue; // عمليتنا نحن
        emit(raw);
      }
    }
    schedule(0);
  } catch (err) {
    if (!running) return;
    if ((err as { name?: string })?.name === "AbortError") return;
    retry += 1;
    setStatus("reconnecting");
    schedule(Math.min(15000, 1500 * 2 ** Math.min(retry, 3)));
  }
}

/** يبدأ النبض (مرة واحدة لكل تبويب). آمن للاستدعاء المتكرر. */
export function startLivePulse(): void {
  if (running) return;
  running = true;
  retry = 0;
  setStatus("reconnecting");
  void pump();
}

/** يوقف النبض (تسجيل خروج أو إغلاق الشاشة). */
export function stopLivePulse(): void {
  running = false;
  if (timer !== null) {
    window.clearTimeout(timer);
    timer = null;
  }
  inflight?.abort();
  inflight = null;
  setStatus("idle");
}

/**
 * تحديث فوري عند عودة المستخدم للتبويب أو للشاشة: يغطي فترة كان المتصفح فيها
 * موقوفاً أو جهازاً ناماً، حتى لا يرى المشغّل صورة قديمة أبداً.
 */
let lastPingAt = 0;

export function pingLive(action: "FOCUS" | "RESUME" = "FOCUS"): void {
  // شاشتان مفتوحتان في نفس التبويب تطلبان التحديث عند العودة — يكفي حدث واحد
  const now = Date.now();
  if (now - lastPingAt < 500) return;
  lastPingAt = now;
  emit({
    seq,
    entity: "*",
    ref: null,
    verb: null,
    action,
    path: "*",
    actor: null,
    origin: null,
    status: 200,
    at: new Date().toISOString(),
  });
}
