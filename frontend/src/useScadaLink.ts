/**
 * نبض الأحداث الحية (MES) — رابط واحد خفيف لكل نافذة:
 * يبدأ نبض `/api/live/events` ويُبلّغ React بحالة الاتصال (لحظي/متوقف/ربط).
 *
 * حالة خط Siemens S7 التشغيلية لا تمرّ من هنا: تقرأها شاشة الخط الحية (F1)
 * من نقاط REST الخاصة بـ S7 مباشرة، فلا WebSocket حالة PLC بعد اليوم.
 */

import { useEffect, useState } from "react";

import { onLiveStatus, startLivePulse, stopLivePulse, type LiveStatus } from "./live";

export interface LinkState {
  /** حالة النبض الحيّ (أحداث MES) */
  live: LiveStatus;
}

export function useScadaLink(enabled: boolean): LinkState {
  const [live, setLive] = useState<LiveStatus>("idle");
  useEffect(() => {
    if (!enabled) return;
    const off = onLiveStatus(setLive);
    startLivePulse();
    return () => {
      off();
      stopLivePulse();
    };
  }, [enabled]);
  return { live };
}
