/**
 * تنسيق الأرقام والتواريخ — مصدر واحد لكل الشاشات (2.5.0).
 *
 * All screens use one formatter, so every number is consistently rendered with Latin digits.
 * Every number passes through `numLocale()` and uses the format 13,899.49.
 */

/** Locale used for all numeric formatting. The application is English-only. */
export const numLocale = (): string => "en-US";

/**
 * يحوّل أي قيمة إلى رقم صالح أو null.
 *
 * 2.10.6 — كانت `Number(v)` تُنتج NaN لِأي نص غير رقمي ("N/A"، "1,234.50"، "-")
 * فيظهر **NaN** حرفياً على الشاشة وعلى الورق المطبوع، وهو أسوأ من فراغ: المحاسب
 * يقرأ NaN كرقم. كما كانت المسافة " " تتحول إلى 0.00 فتُقرأ كرصيد صفري.
 */
const toNum = (v: number | string | null | undefined): number | null => {
  if (v === null || v === undefined) return null;
  if (typeof v === "string") {
    const t = v.trim();
    if (t === "") return null;
    const n = Number(t.replace(/[\s,٬،]/g, ""));
    return Number.isFinite(n) ? n : null;
  }
  return Number.isFinite(v) ? (v as number) : null;
};

/**
 * يوحّد الصفر السالب إلى صفر.
 *
 * 2.10.6 — تقريب الكسور الصغيرة جداً (مثل -0.004 أو -1e-12 من جمع عشري) كان يُنتج
 * «-0.00» فيُقرأ كرصيد دائن وهو صفر. صفر واحد بلا إشارة هو الصحيح محاسبياً.
 */
const unsign = (n: number, d: number): number => (Math.abs(n) < 0.5 * 10 ** -d ? 0 : n);

/** رقم بعدد منازل عشريّة (بلا منازل ثابتة) */
export const fmtNum = (v: number | string | null | undefined, d = 2): string => {
  const n = toNum(v);
  return n === null ? "—" : unsign(n, d).toLocaleString(numLocale(), { maximumFractionDigits: d });
};

/** رقم صحيح بفواصل الآلاف */
export const fmtInt = (v: number | string | null | undefined): string => {
  const n = toNum(v);
  return n === null ? "—" : unsign(n, 0).toLocaleString(numLocale(), { maximumFractionDigits: 0 });
};

/** مبلغ مالي: منزلتان دائماً */
export const fmtMoney = (v: number | string | null | undefined): string => {
  const n = toNum(v);
  return n === null
    ? "—"
    : unsign(n, 2).toLocaleString(numLocale(), { minimumFractionDigits: 2, maximumFractionDigits: 2 });
};

/** كمية بالكيلوجرام */
export const fmtKg = (v: number | string | null | undefined, d = 2): string => `${fmtNum(v, d)} كجم`;

/** تاريخ/وقت مقروء — دائماً بأرقام إنجليزية */
export const fmtDateTime = (d: Date | string | number = new Date()): string => {
  const dt = d instanceof Date ? d : new Date(d);
  return Number.isNaN(dt.getTime()) ? "—" : dt.toLocaleString(numLocale());
};

/** Paper uses Latin digits independently of the operator’s screen preference. */
export const printNumber = (v: number): string =>
  Number.isFinite(v) ? v.toLocaleString("en-US", { maximumFractionDigits: 4 }) : "—";

/**
 * مبلغ مالي على الورق: منزلتان دائماً.
 *
 * 2.10.6 — كان المال يُطبع بـ`printNumber` (حتى 4 منازل بلا حد أدنى)، فيخرج
 * «100» و«1,234.5» في مستند محاسبي. العمود المالي يجب أن يطبع 100.00 و1,234.50
 * دائماً — المستند الورقي لا يحتمل شكلين لنفس القيمة.
 */
export const printMoney = (v: number): string =>
  Number.isFinite(v)
    ? unsign(v, 2).toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 })
    : "—";
