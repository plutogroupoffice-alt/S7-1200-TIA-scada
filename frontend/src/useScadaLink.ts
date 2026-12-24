/**
 * 2.11.0 — نبض حيّ **واحد** لكل النوافذ: قائد واحد والباقي تابعون.
 *
 * المشكلة قبل 2.11.0: كل تبويب يفتح `WebSocket` خاصاً، ويضرب `/api/plc/state`
 * كل 2.5 ثانية، ويُشغّل نبض الأحداث. أربع شاشات = أربعة اتصالات ونبضات على نفس
 * الخادم ونفس PLC. على جهاز غرفة تحكم واحد يعمل 24/7 هذا حمل لا لزوم له.
 *
 * الحل:
 *   - كل نافذة تطلب القيادة (رسالة `hello`). أول نافذة تجيب تصير **قائدة**.
 *   - القائد وحده يفتح WebSocket + poll + `startLivePulse`، ويبثّ كل تغيّر عبر
 *     `windowBus` (`plc-state` · `live-status`).
 *   - التابعة لا تفتح شيئاً؛ تعيد استخدام ما يصل. إن مات القائد (heartbeat غائب
 *     7 ثوانٍ أو `beforeunload`) تتقدّم نافذة جديدة للقيادة تلقائياً.
 *   - التابعة لا تُجمَّد في الخلفية: يصلها `plc-state` من القائد فيبقى رسمها حياً.
 *
 * `useScadaLink` في `useScadaLink.ts` هو الواجهة الجاهزة للاستخدام داخل React.
 */

import { useEffect, useRef, useState } from "react";

import { apiGet, getAuthToken, CLIENT_KEY } from "./api";
import { onLiveEvent, onLiveStatus, startLivePulse, stopLivePulse, type LiveStatus } from "./live";
import { bus, type BusMessage } from "./windowBus";

export interface LinkState<T = any> {
  /** هذه النافذة هي التي تحمل الاتصال بالخادم */
  leader: boolean;
  /** حالة PLC كما تصل من الخادم (أو من القائد) */
  state: T | null;
  /** حالة النبض الحيّ */
  live: LiveStatus;
  /** آخر تحديث (ms) — لمراقبة التجمد في شاشة الغرفة */
  updatedAt: number;
  /** عدد النوافذ الحيّة على نفس الجهاز (تقريبي من رسائل hello) */
  peers: number;
}

const HB_MS = 5000; // نبض القائد
const LEADER_TIMEOUT_MS = 12000; // بعدها يُعتبر القائد ميتاً
const CLAIM_DELAY_MS = 700; // مهلة صغيرة حتى ترد النوافذ الموجودة
const POLL_MS = 2500;

interface HelloData {
  joinedAt: number;
}
interface LeaderData {
  leader: boolean;
}

/**
 * خيط القيادة: يبدأ بعد تسجيل الدخول، وينتهي عند الخروج.
 * يُدار من `useScadaLink` (خطّاف واحد لكل نافذة) ويعيد الحالة للواجهة.
 */
export function useScadaLink(enabled: boolean): LinkState {
  const [leader, setLeader] = useState(false);
  const [state, setState] = useState<any>(null);
  const [live, setLive] = useState<LiveStatus>("idle");
  const [updatedAt, setUpdatedAt] = useState(0);
  const [peers, setPeers] = useState(0);

  // مراجع لا تُعيد إنشاء الآثار (نفس درس 2.9.2: الهوية الثابتة تمنع إغراق الخادم)
  const leaderRef = useRef(false);
  const lastLeaderBeat = useRef(0);
  const wsRef = useRef<WebSocket | null>(null);
  const claimTimer = useRef<number | null>(null);

  useEffect(() => {
    if (!enabled) {
      setLive("idle");
      return;
    }
    let disposed = false;

    const becomeLeader = () => {
      if (disposed || leaderRef.current) return;
      leaderRef.current = true;
      setLeader(true);
      lastLeaderBeat.current = Date.now();
      bus.post("leader", { leader: true } satisfies LeaderData);
      startLivePulse();
    };

    const stepDown = () => {
      if (!leaderRef.current) return;
      leaderRef.current = false;
      setLeader(false);
      try {
        stopLivePulse();
      } catch {
        /* ignore */
      }
      try {
        wsRef.current?.close();
      } catch {
        /* ignore */
      }
      wsRef.current = null;
    };

    // ---- رسائل النوافذ ----
    const offHello = bus.on<HelloData>("hello", () => {
      setPeers((n) => n + 1);
      // القائد يرد على الوافد الجديد بحالته الكاملة فوراً
      if (leaderRef.current && state) bus.post("plc-state", state);
    });
    const offLeader = bus.on<LeaderData>("leader", (data, _msg: BusMessage) => {
      if (data?.leader) {
        // نافذة أخرى أعلنت القيادة: نتخلّى بلا صراع
        if (leaderRef.current) stepDown();
        lastLeaderBeat.current = Date.now();
      }
    });
    const offState = bus.on("plc-state", (data) => {
      if (leaderRef.current) return; // بيانات القائد نفسه — لا نستبدلها بنسخة قديمة
      setState(data);
      setUpdatedAt(Date.now());
    });
    const offLive = bus.on<LiveStatus>("live-status", (data) => {
      if (leaderRef.current) return;
      if (data) setLive(data);
    });
    const offBeat = bus.on("heartbeat", () => {
      lastLeaderBeat.current = Date.now();
    });

    // ---- انتخابات القيادة ----
    // ننتظر قليلاً قبل المطالبة بها حتى ترد النوافذ الموجودة. إن كان هناك قائد
    // نشِط فسنجد heartbeat/leader. إن لم يوجد نأخذها.
    claimTimer.current = window.setTimeout(() => {
      if (disposed) return;
      const silentFor = Date.now() - lastLeaderBeat.current;
      if (silentFor >= CLAIM_DELAY_MS) becomeLeader();
      else bus.post("hello", { joinedAt: Date.now() } satisfies HelloData);
    }, CLAIM_DELAY_MS);

    // نُعلن وجودنا فوراً حتى يعرف القائد الحالي أن هناك نافذة جديدة
    bus.post("hello", { joinedAt: Date.now() } satisfies HelloData);

    // مراقبة القائد: إن تجمّد/أُغلق نأخذ القيادة
    const guard = window.setInterval(() => {
      if (disposed) return;
      const silentFor = Date.now() - lastLeaderBeat.current;
      if (leaderRef.current) {
        lastLeaderBeat.current = Date.now();
        bus.post("heartbeat");
      } else if (silentFor > LEADER_TIMEOUT_MS) {
        becomeLeader();
      }
    }, HB_MS);

    // ---- القائد فقط: الاتصال الحقيقي ----
    const stopLeader = (() => {
      let pollTimer: number | null = null;
      let reconnectTimer: number | null = null;
      let wsOpen = false;
      let lastWsMessageAt = 0;
      let wsBackoffMs = 1000;

      const pushState = (next: any) => {
        setState(next);
        setUpdatedAt(Date.now());
        bus.post("plc-state", next);
      };

      const scheduleReconnect = (): void => {
        if (disposed || !leaderRef.current || !getAuthToken()) return;
        if (reconnectTimer !== null) window.clearTimeout(reconnectTimer);
        const delay = wsBackoffMs;
        wsBackoffMs = Math.min(15000, wsBackoffMs * 2);
        reconnectTimer = window.setTimeout(() => {
          reconnectTimer = null;
          openWs();
        }, delay);
      };

      const openWs = (): void => {
        if (disposed || !leaderRef.current) return;
        try {
          const tok = getAuthToken();
          if (!tok) return;
          const proto = window.location.protocol === "https:" ? "wss:" : "ws:";
          const ws = new WebSocket(`${proto}//${window.location.host}/ws/scada`, [`pluto-auth.${tok}`]);
          wsRef.current = ws;
          ws.onopen = () => {
            wsOpen = true;
            wsBackoffMs = 1000;
            lastWsMessageAt = Date.now();
          };
          ws.onmessage = (ev) => {
            lastWsMessageAt = Date.now();
            try {
              const msg = JSON.parse(ev.data);
              if (msg && msg.operating_mode) pushState(msg);
            } catch {
              /* ignore malformed frames */
            }
          };
          ws.onerror = () => {
            wsOpen = false;
          };
          ws.onclose = () => {
            wsOpen = false;
            if (wsRef.current === ws) wsRef.current = null;
            scheduleReconnect();
          };
        } catch {
          wsOpen = false;
          scheduleReconnect();
        }
      };

      const poll = async (): Promise<void> => {
        if (disposed || !leaderRef.current) return;
        // Skip redundant HTTP polling while WebSocket is healthy and delivering frames.
        if (wsOpen && Date.now() - lastWsMessageAt < 6000) return;
        try {
          const st = await apiGet("/api/plc/state");
          if (!disposed && leaderRef.current) pushState(st);
        } catch {
          /* نُبقي الحالة السابقة بدل مسح الشاشة */
        }
      };

      // يبدأ فقط حين نكون قائداً: نراقب بتكرار قصير
      const boot = window.setInterval(() => {
        if (disposed || !leaderRef.current) return;
        window.clearInterval(boot);
        void poll();
        openWs();
        pollTimer = window.setInterval(poll, POLL_MS) as unknown as number;
      }, 150);

      return () => {
        window.clearInterval(boot);
        if (pollTimer !== null) {
          window.clearInterval(pollTimer);
          pollTimer = null;
        }
        if (reconnectTimer !== null) {
          window.clearTimeout(reconnectTimer);
          reconnectTimer = null;
        }
        wsOpen = false;
      };
    })();

    // حالة النبض الحيّ تُبثّ للتابعين
    const offStatus = onLiveStatus((s) => {
      setLive(s);
      if (leaderRef.current) bus.post("live-status", s);
    });

    // النافذة الجديدة تطلب الحالة فوراً (لا تنتظر نبضة القائد التالية)
    if (!leaderRef.current) bus.post("hello", { joinedAt: Date.now() } satisfies HelloData);

    // إغلاق النافذة: نُخبر الآخرين أنهم أحرار في القيادة
    const onUnload = () => {
      if (leaderRef.current) bus.post("leader", { leader: false } satisfies LeaderData);
    };
    window.addEventListener("beforeunload", onUnload);

    return () => {
      disposed = true;
      if (claimTimer.current !== null) window.clearTimeout(claimTimer.current);
      window.clearInterval(guard);
      offHello();
      offLeader();
      offState();
      offLive();
      offBeat();
      offStatus();
      stopLeader();
      window.removeEventListener("beforeunload", onUnload);
      stepDown();
      leaderRef.current = false;
      lastLeaderBeat.current = 0;
    };
    // `state` غير مطلوب في التبعيات: نستخدم مرجعاً داخل الإغلاق عند الرد على hello
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [enabled]);

  // إبقاء جسم الرد على `hello` محدثاً (بدل إعادة تشغيل الخيط كل تغيّر حالة)
  const stateRef = useRef<any>(null);
  stateRef.current = state;
  useEffect(() => {
    const off = bus.on("hello", () => {
      if (leaderRef.current && stateRef.current) bus.post("plc-state", stateRef.current);
    });
    return off;
  }, []);

  return { leader, state, live, updatedAt, peers };
}

/** مرجع للاختبارات: كيف تُسمّى رسائل الناقل المستخدمة هنا. */
export const LINK_MESSAGES = {
  hello: "hello",
  plcState: "plc-state",
  liveStatus: "live-status",
  heartbeat: "heartbeat",
  leader: "leader",
  poll: POLL_MS,
  heartbeatMs: HB_MS,
  leaderTimeoutMs: LEADER_TIMEOUT_MS,
} as const;

/** يُستخدم للتحقق أن أصل الحدث ليس نافذتنا — يعيد استخدام منطق live.ts نفسه. */
export const SELF_ORIGIN = CLIENT_KEY;

/** اشتراك اختياري في أحداث العمليات لمن يريد (مثل شاشة الإنذارات). */
export { onLiveEvent };
