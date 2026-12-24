/**
 * 2.11.0 — مسار URL واحد لكل شاشة + أوضاع العرض الثانوية.
 *
 * قبل ذلك كانت كل الشاشات حالة React داخل تبويب واحد (`setWorkstation("F5")`)، فلا
 * يمكن فتح «الإنذارات» على شاشة و«الخط الحيّ» على أخرى، ولا حفظ اختصار يفتح شاشة
 * بعينها. هنا نُعطي كل شاشة مساراً ثابتاً، والمسار يصبح **المصدر الوحيد للحقيقة**
 * عند فتح نافذة جديدة أو إعادة تحميلها.
 *
 * أوضاع العرض:
 *   - عادي: `/alarms`
 *   - شاشة ثانوية نظيفة: `/alarms?kiosk=1` (أو `?standalone=true`) — بلا شريط
 *     جانبي، شريط علوي مصغّر (اتصال + وقت + إنذارات حرجة) يكفي لغرفة التحكم.
 *   - نافذة تابعة: `?embed=<id>` — تستقبل حالة PLC من النافذة القائدة بدل أن تفتح
 *     اتصالاً خاصاً بها.
 */

/** مفاتيح محطات العمل — يجب أن تطابق `WorkstationKey` في App.tsx */
export type WorkstationKey =
  | "F1" | "F2" | "F3" | "F4" | "F5" | "F6" | "F7" | "F8"
  | "S1" | "S2" | "S4" | "S5" | "S6" | "S7" | "S9" | "S11"
  | "S13" | "S14" | "S15" | "S16";

/** مسار ← (شاشة، تبويب فرعي). الترتيب هو ترتيب الظهور في قائمة «فتح في نافذة». */
export interface RouteDef {
  /** الجزء الظاهر في العنوان بعد الشرطة المائلة — فارغ = الجذر */
  path: string;
  ws: WorkstationKey;
  /** التبويب الفرعي المطلوب فتحه داخل الشاشة (F2 → produce …) */
  sub?: string;
  /** اسم مختصر يظهر في عنوان النافذة وفي قائمة التخطيطات */
  title: string;
}

export const ROUTES: RouteDef[] = [
  { path: "", ws: "S11", title: "اليوم" },
  { path: "live", ws: "F1", title: "الخط الحيّ" },
  { path: "production", ws: "F2", sub: "workorders", title: "أوامر الإنتاج" },
  { path: "produce", ws: "F2", sub: "produce", title: "بدء إنتاج" },
  { path: "batches", ws: "F2", sub: "batches", title: "سجل الدفعات" },
  { path: "kpis", ws: "F2", sub: "kpis", title: "مؤشرات الأداء" },
  { path: "recipes", ws: "F3", sub: "recipes", title: "التركيبات" },
  { path: "mix-calculator", ws: "F3", sub: "calculator", title: "حاسبة الخلطات" },
  { path: "delivery", ws: "F4", title: "تسليم المنتج" },
  { path: "alarms", ws: "F5", sub: "alarms", title: "الإنذارات" },
  { path: "equipment", ws: "F5", sub: "equipment", title: "ساعات التشغيل" },
  { path: "reports", ws: "F5", sub: "reports", title: "مركز التقارير" },
  { path: "accounting", ws: "S9", title: "التقارير المالية" },
  { path: "expenses", ws: "S6", title: "المصروفات" },
  { path: "parties", ws: "S7", sub: "directory", title: "العملاء والموردون" },
  { path: "custody", ws: "S7", sub: "withdrawals", title: "أمانات الخامات" },
  { path: "invoices", ws: "S1", title: "الفواتير" },
  { path: "treasury", ws: "F8", sub: "quick", title: "الخزينة والبنك" },
  { path: "assets", ws: "F8", sub: "assets", title: "الأصول" },
  { path: "materials", ws: "S14", sub: "catalog", title: "الخامات والجرد" },
  { path: "material-ledger", ws: "S14", sub: "ledger", title: "كشف حركة خامة" },
  { path: "spares", ws: "S15", title: "قطع الغيار" },
  { path: "purchases", ws: "F7", title: "المشتريات" },
  { path: "products", ws: "S13", title: "المنتج النهائي" },
  { path: "maintenance", ws: "S16", title: "الصيانة" },
  { path: "oee", ws: "S4", title: "كفاءة الخط" },
  { path: "planning", ws: "S2", title: "تخطيط الإنتاج" },
  { path: "system", ws: "F6", sub: "plc_net", title: "إدارة النظام" },
  { path: "records", ws: "S5", title: "السجلات والنسخ" },
];

/** بحث بالمفتاح (شاشة + تبويب فرعي) — يُستخدم عند التنقّل داخل نافذة. */
export function routeFor(ws: WorkstationKey, sub?: string | null): RouteDef {
  const hit =
    (sub ? ROUTES.find((r) => r.ws === ws && r.sub === sub) : undefined) ??
    ROUTES.find((r) => r.ws === ws && !r.sub) ??
    ROUTES.find((r) => r.ws === ws);
  return hit ?? { path: "live", ws: "F1", title: "الخط الحيّ" };
}

/** الخريطة العكسية: مسار → تعريف. المسار المجهول يعود للخط الحيّ. */
export function routeByPath(path: string): RouteDef {
  const clean = path.replace(/^\/+|\/+$/g, "");
  return ROUTES.find((r) => r.path === clean) ?? ROUTES.find((r) => r.path === "live")!;
}

export interface WindowMode {
  /** وضع الشاشة الثانوية: بلا شريط جانبي + شريط علوي مصغّر */
  kiosk: boolean;
  /** معرّف النافذة القائدة التي نبثّ لها/نستقبل منها الحالة (فارغ = مستقلة) */
  embed: string | null;
  /** مسار الشاشة الحالي (بلا شرطة مائلة) */
  path: string;
}

const KIOSK_KEYS = ["kiosk", "standalone"];

/** تقرأ الوضع من عنوان الصفحة. `search` يُمرَّر للاختبار. */
export function readWindowMode(search: string = typeof window === "undefined" ? "" : window.location.search): WindowMode {
  let params: URLSearchParams;
  try {
    params = new URLSearchParams(search);
  } catch {
    params = new URLSearchParams();
  }
  const kiosk = KIOSK_KEYS.some((k) => {
    const v = params.get(k);
    return v !== null && !["0", "false", "no", "off"].includes(v.toLowerCase());
  });
  const embed = (params.get("embed") || "").trim() || null;
  return { kiosk, embed, path: "" };
}

/** يبني عنوان شاشة كامل مع أعلام الوضع. */
export function buildUrl(
  path: string,
  opts: { kiosk?: boolean; embed?: string | null; origin?: string; base?: string } = {},
): string {
  const base = opts.base ?? (typeof window === "undefined" ? "/" : window.location.pathname.replace(/[^/]*$/, ""));
  const origin = opts.origin ?? (typeof window === "undefined" ? "" : window.location.origin);
  const url = new URL(`${base}${path}`, `${origin || "http://localhost"}/`.replace(/\/+$/, "/") + "");
  if (opts.kiosk) url.searchParams.set("kiosk", "1");
  if (opts.embed) url.searchParams.set("embed", opts.embed);
  return origin ? `${url.pathname}${url.search}` : `${url.pathname}${url.search}`;
}

/** عنوان نافذة جديدة لنفس الشاشة الحالية (زر «فتح في نافذة»). */
export function popoutUrl(path: string, mode: "plain" | "kiosk" = "kiosk"): string {
  return buildUrl(path, { kiosk: mode === "kiosk" });
}

/**
 * يفتح شاشة في نافذة مستقلة. لا نستخدم اسم نافذة ثابتاً لكل الشاشات (وإلا
 * استبدلت كل نافذة السابقة) — الاسم مرتبط بالمسار.
 */
export function openWindow(
  path: string,
  opts: {
    kiosk?: boolean;
    left?: number;
    top?: number;
    width?: number;
    height?: number;
    reuse?: boolean;
  } = {},
): Window | null {
  if (typeof window === "undefined") return null;
  const url = buildUrl(path, { kiosk: opts.kiosk ?? true });
  const name = opts.reuse ? `pluto-${path || "home"}` : `pluto-${path || "home"}-${Date.now().toString(36)}`;
  const features = [
    "popup=yes",
    opts.width ? `width=${Math.round(opts.width)}` : "width=1280",
    opts.height ? `height=${Math.round(opts.height)}` : "height=800",
    opts.left !== undefined ? `left=${Math.round(opts.left)}` : "",
    opts.top !== undefined ? `top=${Math.round(opts.top)}` : "",
  ]
    .filter(Boolean)
    .join(",");
  try {
    return window.open(url, name, features);
  } catch {
    return null;
  }
}
