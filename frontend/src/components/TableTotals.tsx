import React from "react";
import { fmtNum, numLocale } from "../format";

/**
 * سطر مجاميع موحّد لكل الجداول اليدوية (غير Workbench).
 *
 * الاستخدام: داخل <table> بعد </tbody>:
 *   <TableTotalsRow
 *     rows={filteredRows}
 *     label={`الإجمالي — ${filteredRows.length} سجل`}
 *     cells={[null, { sum: "total", format: fmtMoney }, { sum: "paid", format: fmtMoney }, null]}
 *     trailing={1} // عمود إجراءات
 *   />
 *
 * `cells` يتبع ترتيب أعمدة <th> بالضبط — نفس ضمان «الترويسة مطابقة»:
 *  - { sum: "field" } يجمع الحقل رقمياً على الصفوف الممرَّرة (تتحدث مع الفلاتر)
 *  - string/number يعرض قيمة حرفية في الخلية
 *  - null/undefined يترك الخلية فارغة
 *  - الخلية الأولى (index 0) تُستبدل دائماً بـ `label`
 */

export type TotalCell =
  | string
  | number
  | null
  | undefined
  | { sum: string; format?: (n: number) => string };

/**
 * مجموع عددي لعمود على مجموعة صفوف — يتجاهل القيم غير الرقمية.
 *
 * نفس قاعدة Workbench: `Number("01223456789")` رقم صالح لكنه **هاتف**، وجمعه ينتج
 * مبالغ وهمية بالمليارات في ورقة تُسلَّم للعميل. لذلك تُستثنى المعرّفات: مفاتيح
 * الهاتف/الضريبة/الكود، والأرقام ذات الصفر البادئ، والأعداد الصحيحة العملاقة.
 */
const IDENTIFIER_KEY = /(phone|mobile|tel|fax|whatsapp|tax|national|identity|code|sku|barcode|plate|serial|^no$|number|num$|_no$|date|_at$|id$|uuid)/i;

export function sumOf<T>(rows: T[], key: string): number {
  if (IDENTIFIER_KEY.test(String(key))) return 0;
  return rows.reduce((s, r) => {
    const v = (r as any)?.[key];
    if (typeof v === "number") return s + (Number.isFinite(v) ? v : 0);
    if (typeof v !== "string" || v.trim() === "") return s;
    const t = v.trim();
    if (/^[-+]?0\d/.test(t)) return s;                 // صفر بادئ = رمز لا مبلغ
    const n = Number(t);
    if (!Number.isFinite(n)) return s;
    if (Number.isInteger(n) && Math.abs(n) >= 100_000_000) return s;  // حجم هاتف/مستند
    return s + n;
  }, 0);
}

export function TableTotalsRow<T>({
  rows,
  label,
  cells,
  trailing = 0,
  format = (n) => fmtNum(n, 4),
}: {
  /** الصفوف التي تُحسب عليها المجاميع — عادةً الصفوف المفلترة المعروضة */
  rows: T[];
  /** ما يظهر في أول خلية (مثلاً «الإجمالي — 5 سجل») */
  label?: React.ReactNode;
  /** خلية لكل عمود <th> بالترتيب — انظر types أعلاه */
  cells: TotalCell[];
  /** عدد خلايا فارغة إضافية في النهاية (عمود إجراءات) */
  trailing?: number;
  /** تنسيق افتراضي للمجاميع */
  format?: (n: number) => string;
}) {
  const renderCell = (c: TotalCell, i: number): React.ReactNode => {
    if (i === 0) return label ?? `الإجمالي — ${rows.length.toLocaleString(numLocale())} سجل`;
    if (c == null) return "";
    if (typeof c === "object" && "sum" in c) {
      const f = c.format ?? format;
      return f(sumOf(rows, c.sum));
    }
    return c;
  };
  return (
    <tfoot>
      <tr>
        {cells.map((c, i) => (
          <td key={i} className="font-extrabold whitespace-nowrap">
            {renderCell(c, i)}
          </td>
        ))}
        {Array.from({ length: trailing }, (_, i) => (
          <td key={`t${i}`} />
        ))}
      </tr>
    </tfoot>
  );
}
