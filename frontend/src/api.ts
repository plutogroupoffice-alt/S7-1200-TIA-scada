/* Proxy-Safe Industrial SCADA REST & Storage Client */

const memStore: Record<string, string> = {};

export function storageGet(key: string): string | null {
  try {
    return localStorage.getItem(key);
  } catch {
    return memStore[key] ?? null;
  }
}

export function storageSet(key: string, val: string): void {
  memStore[key] = val;
  try {
    localStorage.setItem(key, val);
  } catch {
    /* sandboxed iframe fallback */
  }
}

export function storageRemove(key: string): void {
  delete memStore[key];
  try {
    localStorage.removeItem(key);
  } catch {
    /* sandboxed iframe fallback */
  }
}

export interface UserProfile {
  id: number;
  username: string;
  full_name: string;
  role_code: string;
  role_name_ar: string;
  permissions: string[];
}

/** Warehouse balance row used to bind the P&ID silos / oil tank to real stock. */
export interface MaterialStockRowLite {
  id: number;
  name: string;
  category_name?: string;
  code?: string;
  current_stock_kg: number;
  min_stock_kg?: number;
  is_oil_liquid?: boolean;
  is_manual_micro?: boolean;
  unit?: string;
}

/**
 * 2.11.4 — خطة استكمال الدورة من نقطة التوقف.
 *
 * المرحلة (`phase`) والفصل بينها وبين التفريغ يأتيان من الخادم لأنهما مشتقّان من
 * الأزمنة المحفوظة في وحدة التحكم (`MIX_ELAP_S` مقابل `MIX_TIME_SP`)، لا من
 * `MIX_STEP` لأنه يُصفَّر مع الإيقاف.
 */
export interface CycleResumePlan {
  phase: "MIXING" | "DISCHARGING" | "EMPTY";
  phase_label_ar: string;
  /**
   * 2.11.5 — `has_stuck_batch` صار يعني «شحنة عالقة فعلاً»: في الذاكرة **والخط
   * ليس في دورة أوتوماتيكية سليمة**. البت `mix_has_bch` مرفوع طوال الدورة
   * الطبيعية (من تفريغ الميزان حتى نهاية التفريغ)، فلو حُكم به وحده ظهرت
   * عبارة «شحنة عالقة» وزر الاستكمال والخط يعمل — وهذا ما رصده المشغّل.
   */
  has_stuck_batch: boolean;
  /** شحنة معلنة في الذاكرة (يشمل مرحلة الخلط الطبيعية أثناء التشغيل) */
  batch_in_memory: boolean;
  /** الخلاط أو البريمة أو ساقية المنتج النهائي شغّالة الآن */
  line_energised: boolean;
  mix_elapsed_s: number;
  mix_remaining_s: number;
  mix_time_sp: number;
  disch_elapsed_s: number;
  disch_remaining_s: number;
  disch_time_sp: number;
  mix_step: number;
  auto_mode: boolean;
  sys_run: boolean;
  gate_open: boolean;
  mixer_running: boolean;
  screw_running: boolean;
  final_screw_running: boolean;
  estimated_s: number;
  can_resume?: boolean;
  blockers_ar?: string[];
  steps?: Array<{ key: string; title_ar: string; detail_ar: string }>;
  hold_s_default?: number;
}

/**
 * 2.11.3 — حكم الشحنة العالقة في الخلاط كما ترجعه وحدة التحكم.
 * كل حقل مقروء من وسوم فعلية؛ ``has_stuck_batch``/``is_released`` حكم الخادم لا الواجهة.
 */
export interface MixerStuckBatchState {
  /** 2.11.5 — شحنة عالقة فعلاً: في الذاكرة والخط ليس في دورة أوتوماتيكية سليمة */
  has_stuck_batch: boolean;
  /** شحنة معلنة في الذاكرة — تبقى true أثناء التشغيل الطبيعي أيضاً */
  batch_in_memory: boolean;
  /** وصلت الحركة إلى الخلاط/البريمة/الساقية النهائية */
  line_energised: boolean;
  is_released: boolean;
  mix_has_bch: boolean;
  dump_in_prog: boolean;
  mix_is_empty: boolean;
  mix_step: number;
  auto_mode: boolean;
  sys_run: boolean;
  gate_open: boolean;
  mixer_running: boolean;
  screw_running: boolean;
  final_screw_running: boolean;
  manual_permit: boolean;
  can_drain?: boolean;
  blockers_ar?: string[];
  /** الخطوة التالية الواحدة — تُعرض كما هي بدل قائمة تعليمات */
  next_step_ar?: string;
  hold_s_default?: number;
}

export interface PlcPublicState {
  operating_mode: "READ_ONLY" | "CONTROL_ENABLED";
  /** سبب آخر تغيير تلقائي للوضع: LINK_ONLINE | LINK_LOST | LINK_ONLINE_WRITES_UNVERIFIED */
  mode_reason?: string;
  mode_reason_ar?: string;
  mode_auto?: boolean;
  connected: boolean;
  data_quality: "LIVE" | "STALE" | "CACHED" | "DISCONNECTED";
  last_poll_utc: string | null;
  active_work_order_id: number | null;
  active_operator_name: string;
  plc: {
    ip_address: string;
    tcp_port: number;
    unit_id: number;
    protocol: string;
    latency_ms: number;
    avg_latency_ms: number;
    total_polls: number;
    failed_polls: number;
    reconnect_count: number;
    last_error: string | null;
  };
  pipeline: {
    hopper_batch_id: number | null;
    mixer_batch_id: number | null;
  };
  manual_add?: {
    waiting: boolean;
    baseline_kg: number | null;
    current_kg: number | null;
    added_kg: number | null;
    /** وزن الإضافات المطلوب من التركيبة (كجم/باتشة) — 0 إذا لم تُخطَّط إضافات */
    expected_kg?: number;
    tolerance_kg?: number;
    difference_kg?: number | null;
    min_kg: number;
    satisfied: boolean;
    verdict_ar?: string;
  } | null;
  /** نتيجة آخر وقفة إضافة يدوية: VERIFIED | UNVERIFIED | null */
  manual_add_last_result?: "VERIFIED" | "UNVERIFIED" | null;
  manual_add_last_detail?: {
    expected_kg?: number | null;
    added_kg?: number | null;
    tolerance_kg?: number | null;
    verdict_ar?: string | null;
  } | null;
  active_alarms: Array<{
    id: number;
    alarm_code: string;
    category: string;
    description_ar: string;
    severity: string;
    started_at: string;
    acknowledged: boolean;
  }>;
  live_trend: Array<{
    t: string;
    wt: number;
    sp: number;
    cut: number;
  }>;
  values: Record<string, any>;
  /**
   * مخارج معلنة على وحدة التحكم لكنها غير مقروءة منها (مثال 2.10.3: `Q_SIREN_2` على %Q1.0
   * عند وحدة تحكم قديمة أو مشروع لم يُحمَّل عليه الخرج). الشاشة تعرضها «غير مقروءة» لا «مطفأة».
   */
  unavailable_outputs?: string[];
}

let activeToken: string | null = storageGet("pluto_token");
let onUnauthorizedCb: (() => void) | null = null;

/**
 * بصمة هذا «الجهاز» (تبويب واحد). تُرسل مع كل طلب في ترويسة ``X-Client-Key``
 * حتى يعرف النبض الحيّ أن الحدث صادر من نفس الشاشة فلا تُعيد تحميل نفسها بلا داعٍ.
 * تُحفظ في sessionStorage: تبقى مع إعادة تحميل التبويب وتتغيّر مع كل تبويب جديد.
 */
function makeClientKey(): string {
  const rand = Math.random().toString(36).slice(2, 10);
  return `c-${Date.now().toString(36)}-${rand}`;
}

export const CLIENT_KEY: string = (() => {
  try {
    const existing = sessionStorage.getItem("pluto_client_key");
    if (existing) return existing;
    const fresh = makeClientKey();
    sessionStorage.setItem("pluto_client_key", fresh);
    return fresh;
  } catch {
    return makeClientKey();
  }
})();

export function setAuthToken(tok: string | null): void {
  activeToken = tok;
  if (tok) storageSet("pluto_token", tok);
  else {
    storageRemove("pluto_token");
    try {
      document.cookie = "pluto_token=; Max-Age=0; path=/";
    } catch {
      /* ignore */
    }
  }
}

export function getAuthToken(): string | null {
  return activeToken;
}

export function registerUnauthorizedHandler(cb: () => void): void {
  onUnauthorizedCb = cb;
}

export async function apiRequest<T = any>(method: string, url: string, body?: unknown, signal?: AbortSignal): Promise<T> {
  const headers: Record<string, string> = { "Content-Type": "application/json", "X-Client-Key": CLIENT_KEY };
  const finalUrl = url;
  if (activeToken && !url.startsWith("/api/auth/login")) {
    // The token travels in headers only — never in the URL, where it would leak into
    // server access logs, browser history and referrer headers.
    headers["X-Pluto-Token"] = activeToken;
    headers["Authorization"] = `Bearer ${activeToken}`;
  }

  const res = await fetch(finalUrl, {
    signal,
    method,
    headers,
    credentials: "same-origin",
    body: body !== undefined ? JSON.stringify(body) : undefined,
  });

  const data = await res.json().catch(() => ({}));
  if (res.status === 401) {
    const msg = data.detail || "انتهت الجلسة، يرجى تسجيل الدخول مجدداً";
    if (!url.startsWith("/api/auth/login") && onUnauthorizedCb) {
      onUnauthorizedCb();
    }
    throw new Error(msg);
  }
  if (!res.ok) {
    throw new Error(data.detail || "تعذر تنفيذ العملية المطلوبة");
  }
  return data as T;
}

export const apiGet = <T = any>(url: string) => apiRequest<T>("GET", url);
export const apiPost = <T = any>(url: string, body?: unknown) => apiRequest<T>("POST", url, body);
export const apiPut = <T = any>(url: string, body?: unknown) => apiRequest<T>("PUT", url, body);
export const apiDelete = <T = any>(url: string, body?: unknown) => apiRequest<T>("DELETE", url, body);
export const apiPatch = <T = any>(url: string, body?: unknown) => apiRequest<T>("PATCH", url, body);

/* 2.10.17 — كان هنا `PLUTO_LOGO_URL` (ترس + سنبلة). طُلب إزالة تلك الصورة من التطبيق
 *  نهائياً: حُذف الملف من `public/`، وحُذف مسار الخادم، وحُذف هذا الثابت كي لا يُعاد
 *  استخدامه بالخطأ في شاشة جديدة. هوية النظام تُعرض بالنص وبعلامة PG وحدها. */
export const PLUTO_GROUP_LOGO_URL = "/pluto-group-logo.png";
// العلامة المفردة (PG) — تُقرأ عند 15px، تُستخدم في فوتر الشاشة والورق
export const PLUTO_GROUP_MARK_URL = "/pluto-mark.png";
// الشعار الرسمي بخلفية **شفافة** (1200×1200) — لصفحة الدخول والترويسة على أي لون
export const PLUTO_GROUP_LOGO_TRANSPARENT_URL = "/pluto-group-logo-transparent.png";

/* ---- هوية «بلوتو جروب»: مصدر واحد لرقم التواصل وسطر الحقوق في كل شاشة وطبعة ---- */
export const PLUTO_SALES_PHONE = "01004842551";
export const PLUTO_SALES_PHONE_DISPLAY = "01004842551";
export const PLUTO_SALES_PHONE_TEL = "tel:+201004842551";
export const PLUTO_COPYRIGHT_YEAR = "2026";
export const PLUTO_COMPANY = "Pluto Group";
/** سطر الحقوق؛ رقم الهاتف يظهر مرة واحدة منفصلاً كرابط اتصال في تذييل التطبيق. */
export const PLUTO_CREDIT_LINE = `Developed by ${PLUTO_COMPANY} · © ${PLUTO_COPYRIGHT_YEAR}`;
/** نسخته العربية لمستخدم الشاشة */
export const PLUTO_CREDIT_LINE_AR = `تطوير ${PLUTO_COMPANY} — للدعم والمبيعات: ${PLUTO_SALES_PHONE_DISPLAY}`;

/** هوية صاحب النشاط (المصنع) — تُدخَل من شاشة الإعدادات وتُطبع في ترويسة كل ورقة. */
export interface FactoryIdentity {
  name_ar: string;
  name_en: string;
  address: string;
  phone: string;
  tax_id: string;
  line_code: string;
}

/** يحوّل صفوف /api/settings إلى هوية جاهزة للعرض في الترويسات. */
export function factoryFromSettings(rows: Array<{ key: string; value?: string | null }> | null | undefined): FactoryIdentity {
  const map = new Map<string, string>();
  (rows || []).forEach((r) => map.set(r.key, (r.value ?? "").toString().trim()));
  return {
    name_ar: map.get("factory_name_ar") || "المصنع",
    name_en: map.get("factory_name_en") || "",
    address: map.get("factory_address") || "",
    phone: map.get("factory_phone") || "",
    tax_id: map.get("factory_tax_id") || "",
    line_code: map.get("production_line_code") || "",
  };
}

// F1 reviews the snapshot; F2 is the canonical work-order list.
export function activateOrder(id:number|string,reviewed:object={}){
  return apiPost<{message_ar:string}>(`/api/work-orders/${id}/activate`,reviewed);
}
