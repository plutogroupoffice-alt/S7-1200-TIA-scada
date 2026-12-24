/**
 * 2.11.0 — ناقل النوافذ: كيف تعرف الشاشة الثانية ما يحدث في الأولى بلا سيرفر.
 *
 * `BroadcastChannel` هو الوسيلة الأساسية. لكنه لا يعمل في حالتين واقعيتين:
 *   1. متصفح قديم أو نافذة داخل `iframe` مقيدة.
 *   2. نافذتان في **متجرين مختلفين** (تبويبان منفصلان لا يتشاركان نفس الكائن) —
 *      وهنا يبقى حدث `storage` هو الجسر.
 * لذلك الناقل يرسل على القناتين معاً، ويعطي كل رسالة `id` فريداً ليتجاهل
 * المستقبِل نسخته المكرّرة (نفس الرسالة تصل من BroadcastChannel ومن storage).
 *
 * قاعدة مهمة: **لا نمرّر أسراراً في الرسائل**. رمز الجلسة يبقى في `localStorage`
 * ويقرؤه كل تبويب بنفسه؛ الناقل ينقل بيانات عرض فقط (حالة PLC، التنقّل، التصفية).
 */

export type BusKind =
  | "hello" // نافذة جديدة تسأل: من القائد؟ وأعطني آخر حالة
  | "welcome" // القائد يرد: هذه حالتي الحالية
  | "plc-state" // حالة PLC كاملة (تبثّها النافذة القائدة)
  | "live-status" // live | reconnecting | paused | idle
  | "nav" // الانتقال إلى شاشة (كل النوافذ تتبع إن طُلب)
  | "filters" // تصفية مشتركة لأي شاشة
  | "alarm-ack" // تأكيد إنذار — يظهر فوراً في بقية النوافذ
  | "auth" // دخول/خروج — النوافذ الأخرى تتبعه
  | "theme" // فاتح/غامق
  | "leader" // إعلان قيادة/تخلٍّ عن القيادة
  | "heartbeat"; // نبض القائد ليعرف التابعون أنه ما زال حياً

export interface BusMessage<T = any> {
  kind: BusKind;
  /** معرّف الرسالة — لمنع التكرار بين broadcast و storage */
  mid: string;
  /** معرّف النافذة المرسلة */
  from: string;
  /** طابع زمني (ms) */
  at: number;
  /** الحمولة — صغيرة دائماً */
  data?: T;
}

export interface BusApi {
  /** يرسل رسالة لكل النوافذ الأخرى */
  post: <T>(kind: BusKind, data?: T) => void;
  /** يشترك في كل الرسائل (يرجع دالة إلغاء) */
  onMessage: (fn: (msg: BusMessage) => void) => () => void;
  /** يشترك في نوع واحد فقط */
  on: <T = any>(kind: BusKind, fn: (data: T, msg: BusMessage) => void) => () => void;
  /** معرّف هذه النافذة */
  id: string;
  /** هل القناة الحقيقية متاحة؟ (للتشخيص في الشريط) */
  hasChannel: boolean;
  /** يغلق القناة (إغلاق النافذة) */
  close: () => void;
}

const CHANNEL_NAME = "pluto-scada";
const STORAGE_KEY = "pluto_scada_bus";
/** أقصى حجم لحمولة واحدة: حالة PLC كاملة ~40KB — نسمح 512KB ونمنع ما فوقها */
const MAX_PAYLOAD = 512 * 1024;

let counter = 0;
const newMid = (): string => `${Date.now().toString(36)}-${(counter++).toString(36)}-${Math.random().toString(36).slice(2, 7)}`;

function makeWindowId(): string {
  try {
    const existing = sessionStorage.getItem("pluto_win_id");
    if (existing) return existing;
    const fresh = `w-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 8)}`;
    sessionStorage.setItem("pluto_win_id", fresh);
    return fresh;
  } catch {
    return `w-${Math.random().toString(36).slice(2, 10)}`;
  }
}

export function createBus(windowId: string = makeWindowId()): BusApi {
  const listeners = new Set<(msg: BusMessage) => void>();
  const seen = new Set<string>();
  let channel: BroadcastChannel | null = null;

  const remember = (mid: string): boolean => {
    if (seen.has(mid)) return false;
    seen.add(mid);
    // ذاكرة محدودة: نتجاهل الأقدم بعد 400 معرّفاً (الرسائل تُقرأ بترتيبها)
    if (seen.size > 400) {
      const first = seen.values().next().value;
      if (first) seen.delete(first);
    }
    return true;
  };

  const deliver = (raw: unknown) => {
    const msg = raw as BusMessage;
    if (!msg || typeof msg !== "object" || !msg.kind || !msg.mid) return;
    if (msg.from === windowId) return; // رسالتنا نحن
    if (!remember(msg.mid)) return; // وصلت من القناتين
    listeners.forEach((fn) => {
      try {
        fn(msg);
      } catch {
        /* نافذة أُغلقت أثناء التسليم */
      }
    });
  };

  try {
    if (typeof BroadcastChannel !== "undefined") {
      channel = new BroadcastChannel(CHANNEL_NAME);
      channel.onmessage = (ev) => deliver(ev.data);
    }
  } catch {
    channel = null;
  }

  // احتياطي: حدث storage يصل لكل التبويبات على نفس الأصل
  try {
    if (typeof window !== "undefined" && window.addEventListener) {
      window.addEventListener("storage", (ev) => {
        if (ev.key !== STORAGE_KEY || !ev.newValue) return;
        try {
          deliver(JSON.parse(ev.newValue));
        } catch {
          /* رسالة مشوّهة — نتجاهلها */
        }
      });
    }
  } catch {
    /* بيئة بلا localStorage (اختبار) */
  }

  const post = <T,>(kind: BusKind, data?: T): void => {
    const msg: BusMessage<T> = { kind, mid: newMid(), from: windowId, at: Date.now(), data };
    let payload = "";
    try {
      payload = JSON.stringify(msg);
    } catch {
      return; // حمولة غير قابلة للتسلسل (دالة/دورة) — لا نُفشل الواجهة
    }
    // لا نُكرّر ما نحن أرسلناه ولا نستقبله، لكن نُسجّله لتفادي ارتداده عبر storage
    remember(msg.mid);
    try {
      channel?.postMessage(msg);
    } catch {
      /* قناة مغلقة */
    }
    if (payload.length <= MAX_PAYLOAD) {
      try {
        localStorage.setItem(STORAGE_KEY, payload);
      } catch {
        /* مساحة ممتلئة أو وضع خاص — القناة الأساسية تكفي */
      }
    }
  };

  return {
    id: windowId,
    post,
    onMessage(fn) {
      listeners.add(fn);
      return () => listeners.delete(fn);
    },
    on<T = any>(kind: BusKind, fn: (data: T, msg: BusMessage) => void) {
      const wrapped = (msg: BusMessage) => {
        if (msg.kind === kind) fn(msg.data as T, msg);
      };
      listeners.add(wrapped);
      return () => listeners.delete(wrapped);
    },
    hasChannel: !!channel,
    close() {
      try {
        channel?.close();
      } catch {
        /* already closed */
      }
      listeners.clear();
    },
  };
}

/** ناقل واحد للتطبيق كله — يُنشأ عند أول استيراد. */
export const bus: BusApi = createBus();

/** مفتاح مشترك لحفظ/قراءة التصفية بين النوافذ (بدل تمريرها في الرسائل كلها). */
export const FILTER_KEY = "pluto_filters";

export function readFilters<T = Record<string, unknown>>(): T | null {
  try {
    const raw = localStorage.getItem(FILTER_KEY);
    return raw ? (JSON.parse(raw) as T) : null;
  } catch {
    return null;
  }
}

export function writeFilters(filters: unknown): void {
  try {
    localStorage.setItem(FILTER_KEY, JSON.stringify(filters));
  } catch {
    /* وضع خاص */
  }
}
