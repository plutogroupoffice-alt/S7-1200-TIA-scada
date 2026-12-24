/**
 * 2.11.0 — تخطيط غرف التحكم: فتح مجموعة شاشات وتوزيعها على الشاشات المتصلة.
 *
 * ثلاثة مستويات، بترتيب ما يسمح به المتصفح فعلاً:
 *
 * 1. **Window Management API** (`window.getScreenDetails()`): نعرف عدد الشاشات
 *    وأبعادها وحدود كل شاشة (`availLeft/availTop/availWidth/availHeight`)، فنضع
 *    كل نافذة في مكانها الحقيقي. متاح في Chrome/Edge على سطح المكتب بعد إذن
 *    المستخدم.
 * 2. **`screen.isExtended`**: نعرف أن هناك أكثر من شاشة لكن بلا إحداثياتها؛
 *    نوزّع النوافذ على أعمدة محسوبة (الشاشة الثانية عادة على يمين الأولى).
 * 3. **Fallback يدوي**: نفتح النوافذ في تبويبات/نوافذ عادية ونُظهر للمستخدم
 *    الإحداثيات المقترحة لكل واحدة لينقلها بنفسه.
 *
 * لا يوجد هنا أي طلب شبكة ولا أي سر: التخطيطات نص عادي في `localStorage`.
 */

import { openWindow, type RouteDef } from "./routing";

export interface ScreenRect {
  /** فهرس الشاشة كما يرجعه المتصفح */
  index: number;
  /** حدود منطقة العمل (بلا شريط مهام) */
  left: number;
  top: number;
  width: number;
  height: number;
  /** الشاشة الأساسية (فيها شريط المهام) */
  primary: boolean;
  /** هل هذه شاشة لمس (Windows) */
  touch?: boolean;
  label?: string;
}

export interface LayoutItem {
  /** مسار الشاشة (من routing.ts) */
  path: string;
  /** الشاشة المستهدفة */
  screenIndex: number;
  /** الإحداثيات والأبعاد النهائية داخل تلك الشاشة */
  left: number;
  top: number;
  width: number;
  height: number;
}

export interface WorkspaceLayout {
  name: string;
  /** ISO — تُعرض في القائمة لتمييز أحدث نسخة */
  updatedAt: string;
  items: LayoutItem[];
}

export type ScreenAccess = "granted" | "prompt" | "denied" | "unsupported";

export interface ScreensResult {
  screens: ScreenRect[];
  access: ScreenAccess;
  /** ملاحظة عربية تُعرض للمستخدم بجانب الزر */
  note: string;
}

const STORAGE_PREFIX = "pluto_workspace";
const MAX_SCREENS = 8;
const MAX_ITEMS = 12;

/** هل يدعم المتصفح Window Management API؟ */
export function supportsScreenDetails(): boolean {
  return typeof window !== "undefined" && typeof (window as any).getScreenDetails === "function";
}

/**
 * يقرأ الشاشات المتصلة. لا يطلب إذناً من تلقاء نفسه إلا إذا استُدعي من زر
 * (user gesture) — المتصفح يرفض غير ذلك.
 */
export async function listScreens(): Promise<ScreensResult> {
  const fallback: ScreenRect = {
    index: 0,
    left: 0,
    top: 0,
    width: (typeof window !== "undefined" && window.screen?.width) || 1920,
    height: (typeof window !== "undefined" && window.screen?.height) || 1080,
    primary: true,
  };

  if (!supportsScreenDetails()) {
    return {
      screens: [fallback],
      access: "unsupported",
      note: "المتصفح لا يدعم قراءة الشاشات المتصلة — استخدم «فتح في نافذة» ثم انقل النافذة يدوياً.",
    };
  }

  try {
    const details: any = await (window as any).getScreenDetails();
    const raw: any[] = Array.isArray(details?.screens) ? details.screens : [];
    const screens: ScreenRect[] = raw.slice(0, MAX_SCREENS).map((s, i) => ({
      index: i,
      left: Number(s.availLeft ?? s.left ?? 0),
      top: Number(s.availTop ?? s.top ?? 0),
      width: Number(s.availWidth ?? s.width ?? 1280),
      height: Number(s.availHeight ?? s.height ?? 720),
      primary: !!s.isPrimary,
      touch: !!s.isTouch,
      label: s.label || undefined,
    }));
    if (!screens.length) screens.push(fallback);
    return {
      screens,
      access: "granted",
      note:
        screens.length > 1
          ? `${screens.length} شاشة متصلة — التوزيع التلقائي متاح.`
          : "شاشة واحدة متصلة — النوافذ ستُفتح متتالية على نفس الشاشة.",
    };
  } catch (err: any) {
    const denied = err?.name === "NotAllowedError" || err?.name === "PermissionDeniedError";
    const hasExtended = typeof window !== "undefined" && !!(window.screen as any)?.isExtended;
    const screens = [fallback, ...(hasExtended ? [secondaryGuess(fallback)] : [])];
    return {
      screens,
      access: denied ? "denied" : "prompt",
      note: denied
        ? "المتصفح رفض إذن قراءة الشاشات — سيتم التوزيع بإحداثيات تقديرية ويمكنك سحب النوافذ."
        : "لم يُمنح إذن قراءة الشاشات بعد — اضغط «قراءة الشاشات» ووافق على الطلب.",
    };
  }
}

/** تقدير موقع الشاشة الثانية يمين الأولى (الحالة الأشهر في غرف التحكم). */
function secondaryGuess(first: ScreenRect): ScreenRect {
  return { ...first, index: 1, left: first.left + first.width, top: first.top, primary: false };
}

/**
 * يبني تخطيطاً افتراضياً: الشاشة الأولى تأخذ الشاشات التشغيلية (الخط/اليوم)،
 * والثانية الإنذارات، والثالثة التقارير. أي عنصر زائد يبدأ من الشاشة الأولى.
 */
export function defaultLayout(routes: RouteDef[], screens: ScreenRect[]): LayoutItem[] {
  if (!screens.length) return [];
  const items: LayoutItem[] = [];
  const used = new Map<number, number>(); // screenIndex → عدد العناصر عليه
  const quotas = ["S11", "F1", "F5", "F2", "S14"]; // أولوية الأهم في غرفة التحكم

  const ordered = [...routes].sort((a, b) => {
    const ia = quotas.indexOf(a.ws);
    const ib = quotas.indexOf(b.ws);
    return (ia === -1 ? 99 : ia) - (ib === -1 ? 99 : ib);
  });

  ordered.slice(0, MAX_ITEMS).forEach((r, i) => {
    const screen = screens[i % screens.length];
    const slot = used.get(screen.index) || 0;
    used.set(screen.index, slot + 1);
    items.push(place(screen, slot, r.path));
  });
  return items;
}

/**
 * يضع العنصر رقم `slot` على الشاشة: عنصر واحد = ملء الشاشة، عنصران = يمين/يسار،
 * أكثر = شبكة عمودية متساوية. كل الأبعاد من `avail*` فتتجنّب شريط المهام.
 */
export function place(screen: ScreenRect, slot: number, path: string): LayoutItem {
  const cols = slot === 0 ? 1 : 2;
  const total = Math.max(1, slot + 1);
  const rows = Math.ceil(total / cols);
  const w = Math.floor(screen.width / cols);
  const h = Math.floor(screen.height / rows);
  const col = slot % cols;
  const row = Math.floor(slot / cols);
  return {
    path,
    screenIndex: screen.index,
    left: screen.left + col * w,
    top: screen.top + row * h,
    width: w,
    height: h,
  };
}

/**
 * يفتح كل عناصر التخطيط. يرجع عدد النوافذ التي نجح فتحها فعلاً — المتصفح قد
 * يحجب النوافذ المتتالية، ولذلك نفتحها في نفس دورة النقر ونبلّغ المستخدم.
 */
export function applyLayout(layout: WorkspaceLayout, opts: { kiosk?: boolean } = {}): number {
  let opened = 0;
  for (const item of layout.items) {
    const win = openWindow(item.path, {
      kiosk: opts.kiosk ?? true,
      left: item.left,
      top: item.top,
      width: item.width,
      height: item.height,
    });
    if (win) opened += 1;
  }
  return opened;
}

/* ------------------------------- الحفظ ------------------------------- */

function key(user?: string | null): string {
  return user ? `${STORAGE_PREFIX}@${user}` : STORAGE_PREFIX;
}

export function loadLayouts(user?: string | null): WorkspaceLayout[] {
  try {
    const raw = localStorage.getItem(key(user));
    if (!raw) return [];
    const parsed = JSON.parse(raw);
    if (!Array.isArray(parsed)) return [];
    return parsed.filter(
      (l: any) => l && typeof l.name === "string" && Array.isArray(l.items),
    ) as WorkspaceLayout[];
  } catch {
    return [];
  }
}

export function saveLayout(layout: WorkspaceLayout, user?: string | null): WorkspaceLayout[] {
  const all = loadLayouts(user).filter((l) => l.name !== layout.name);
  all.push({ ...layout, updatedAt: new Date().toISOString() });
  all.sort((a, b) => a.name.localeCompare(b.name, "ar"));
  try {
    localStorage.setItem(key(user), JSON.stringify(all.slice(0, 20)));
  } catch {
    /* مساحة ممتلئة */
  }
  return all;
}

export function deleteLayout(name: string, user?: string | null): WorkspaceLayout[] {
  const all = loadLayouts(user).filter((l) => l.name !== name);
  try {
    localStorage.setItem(key(user), JSON.stringify(all));
  } catch {
    /* ignore */
  }
  return all;
}

/** تخطيط جاهز للشاشات الثلاث الأكثر شيوعاً في غرفة التحكم. */
export function presetLayouts(screens: ScreenRect[]): WorkspaceLayout[] {
  const now = new Date().toISOString();
  const s0 = screens[0] || { index: 0, left: 0, top: 0, width: 1920, height: 1080, primary: true };
  const s1 = screens[1] || secondaryGuess(s0);
  const s2 = screens[2] || { ...secondaryGuess(s1), index: 2, left: s1.left + s1.width };
  return [
    {
      name: "غرفة تحكم — شاشتان",
      updatedAt: now,
      items: [place(s0, 0, "live"), place(s1, 0, "alarms")],
    },
    {
      name: "غرفة تحكم — ثلاث شاشات",
      updatedAt: now,
      items: [place(s0, 0, "live"), place(s1, 0, "alarms"), place(s2, 0, "kpis")],
    },
    {
      name: "شاشة رأسية للإنذارات + شاشة الخط",
      updatedAt: now,
      items: [place(s0, 0, "live"), place(s1, 0, "alarms")],
    },
  ];
}

/** ملخّص إحداثيات مقروء للمستخدم إن مُنع التوزيع التلقائي. */
export function describeLayout(layout: WorkspaceLayout): string {
  return layout.items
    .map((i) => `${i.path || "home"} → شاشة ${i.screenIndex + 1} (${Math.round(i.left)},${Math.round(i.top)} · ${i.width}×${i.height})`)
    .join(" · ");
}

export const SCREEN_LIMITS = { maxScreens: MAX_SCREENS, maxItems: MAX_ITEMS } as const;
