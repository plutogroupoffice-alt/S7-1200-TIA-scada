/* الخطّاف الذي يجعل أي شاشة «حيّة» بسطر واحد.
 *
 *     useLiveRefresh(reload, ["/api/work-orders", "/api/batches"]);
 *
 * - يستدعي `reload` عند أي عملية تخص المسارات المذكورة — من أي جهاز آخر.
 * - يستدعيها أيضاً عند عودة التركيز للتبويب (فتغطي فترة كان فيها موقوفاً).
 * - يدمج العمليات المتلاحقة (مثل استلام 5 أصناف في ثانية) في تحديث واحد.
 * - لا يمسّ حالة النماذج المفتوحة: `reload` يجلب القوائم فقط.
 */

import { useEffect, useRef } from "react";

import { onLiveEvent, pingLive, type LiveEvent } from "./live";

export interface LiveRefreshOptions {
  /** أوقف الاشتراك (مثلاً: شاشة لا يملك المستخدم صلاحيتها) */
  enabled?: boolean;
  /** أقل فاصل زمني بين تحديثين (ms) */
  minGapMs?: number;
  /** حدّث عند العودة للتبويب/الشاشة */
  refreshOnFocus?: boolean;
  /** مرّر الحدث إلى دالة التحديث (لتمييز الجديد عن القديم) */
  passEvent?: boolean;
}

export function useLiveRefresh(
  refresh: (event?: LiveEvent) => void,
  paths: string[],
  options: LiveRefreshOptions = {},
): void {
  const { enabled = true, minGapMs = 400, refreshOnFocus = true, passEvent = false } = options;

  const refreshRef = useRef(refresh);
  refreshRef.current = refresh;
  const pathKey = paths.join("|");
  const passRef = useRef(passEvent);
  passRef.current = passEvent;

  useEffect(() => {
    if (!enabled) return;
    const prefixes = pathKey.split("|").filter(Boolean);
    let pending: number | null = null;
    let lastRun = 0;

    const matches = (event: LiveEvent): boolean => {
      if (event.path === "*") return true;
      if (!prefixes.length) return false;
      return prefixes.some((prefix) => event.path === prefix || event.path.startsWith(prefix));
    };

    const run = (event?: LiveEvent) => {
      if (pending !== null) return; // عملية واحدة تكفي — البقية أثناءها
      const wait = Math.max(0, minGapMs - (Date.now() - lastRun));
      pending = window.setTimeout(() => {
        pending = null;
        lastRun = Date.now();
        refreshRef.current(passRef.current ? event : undefined);
      }, Math.max(120, wait));
    };

    const off = onLiveEvent((event) => {
      if (matches(event)) run(event);
    });

    const onFocus = () => {
      run(undefined);
      pingLive("FOCUS");
    };
    const onVisible = () => {
      if (document.visibilityState === "visible") onFocus();
    };
    if (refreshOnFocus) {
      window.addEventListener("focus", onFocus);
      document.addEventListener("visibilitychange", onVisible);
    }

    return () => {
      off();
      if (pending !== null) window.clearTimeout(pending);
      if (refreshOnFocus) {
        window.removeEventListener("focus", onFocus);
        document.removeEventListener("visibilitychange", onVisible);
      }
    };
  }, [enabled, pathKey, minGapMs, refreshOnFocus]);
}
