import { printMoney, printNumber } from "../../format";
import type { FieldDef } from "./Workbench";
import { showInAppDocument } from "../../inAppDocs";
import {
  apiGet,
  factoryFromSettings,
  PLUTO_CREDIT_LINE,
  PLUTO_SALES_PHONE_DISPLAY,
} from "../../api";

export type Values = Record<string, string>;
export type SheetValue = string | number | boolean | null;

export async function downloadSheet(title: string, headers: string[], rows: SheetValue[][]) {
  const { default: write } = await import("write-excel-file/browser");
  // Strings (including a supplier name starting with '=') are text cells, never formulas.
  await write([headers.map((value) => ({ value, fontWeight: "bold" })), ...rows], {
    rightToLeft: true,
    columns: headers.map((h) => ({ width: Math.max(18, h.length + 4) })),
  }).toFile(`${title}.xlsx`);
}

export interface PrintBranding {
  headerHtml: string;
  footerHtml: string;
}

let brandingPromise: Promise<PrintBranding> | null = null;

/**
 * ترويسة وتذييل الطباعة من إعدادات المدير (نفس هوية المصنع التي تطبعها الشاشة).
 * تُجلب مرة واحدة من /api/settings وتُخزَّن — كل جداول Workbench وprintSheet
 * تطبع بنفس الترويسة والفوتر دون تكرار طلبات.
 */
export function getPrintBranding(): Promise<PrintBranding> {
  if (!brandingPromise) {
    brandingPromise = apiGet<Array<{ key: string; value?: string | null }>>("/api/settings")
      .then((rows) => {
        const f = factoryFromSettings(rows);
        const escH = (v: string) =>
          v.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
        const meta = [f.address, f.phone, f.tax_id ? `الرقم الضريبي: ${f.tax_id}` : "", f.line_code]
          .filter(Boolean)
          .join(" · ");
        const headerHtml = `<div class="phead"><div class="phead-id"><span class="phead-name">${escH(f.name_ar)}</span>${
          f.name_en ? `<span class="phead-en">${escH(f.name_en)}</span>` : ""
        }${meta ? `<span class="phead-meta">${escH(meta)}</span>` : ""}</div></div>`;
        const footerHtml = `<div class="pfoot"><span class="pfoot-credit">${escH(PLUTO_CREDIT_LINE)}</span><span class="pfoot-tel" dir="ltr">${escH(PLUTO_SALES_PHONE_DISPLAY)}</span></div>`;
        return { headerHtml, footerHtml };
      })
      .catch(() => ({ headerHtml: "", footerHtml: "" }));
  }
  return brandingPromise;
}

export async function printSheet(
  title: string,
  headers: string[],
  rows: SheetValue[][],
  totals?: SheetValue[],
  /** أعمدة المال — تُطبع بمنزلتين عشريتين دائماً (2.10.6) */
  moneyCols?: boolean[],
) {
  const branding = await getPrintBranding();
  const esc = (v: SheetValue) =>
    String(v ?? "—")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;");
  // خلية رقمية: المال بمنزلتين دائماً، والكميات بمنازلها الطبيعية.
  const cell = (v: SheetValue, isMoney: boolean): string =>
    esc(typeof v === "number" ? (isMoney ? printMoney(v) : printNumber(v)) : (v as SheetValue));
  const today = new Date().toLocaleDateString("en-US");
  // لا عدّادات صفحات في متن المستند: المتصفحات لا تدعم counter(page) خارج هوامش @page،
  // والفوتر الثابت يتكرر كما هو على كل صفحة — يبقى التاريخ فقط.
  const footerContent = today;
  // العنوان يُحقن داخل سلسلة CSS مقتبسة — نزيل علامات الاقتباس والباكسلاش حتى لا تنكسر القاعدة.
  const titleCss = title.replace(/["\\]/g, "");

  let totalsRow = "";
  if (totals && totals.length > 0) {
    totalsRow = `<tfoot><tr>${totals
      .map((v, i) => `<td style="font-weight:bold;background:#f0f0f0">${cell(v, !!moneyCols?.[i])}</td>`)
      .join("")}</tr></tfoot>`;
  }

  const html = `<!doctype html><html lang="ar" dir="rtl"><meta charset="utf-8"><title>${esc(title)}</title>
    <style>
      @page {
        size: A4 landscape;
        @top-center {
          content: "${titleCss}";
          font-family: Tahoma, sans-serif;
          font-size: 12px;
          color: #102335;
        }
        @bottom-center {
          content: "${footerContent}";
          font-family: Tahoma, sans-serif;
          font-size: 10px;
          color: #666;
        }
      }
      body {
        font: 14px Tahoma, sans-serif;
        color: #102335;
        margin: 20px;
        padding-bottom: 16mm;
      }
      table {
        width: 100%;
        border-collapse: collapse;
        margin-top: 10px;
      }
      th, td {
        border: 1px solid #aebbc3;
        padding: 0.4em;
        text-align: right;
      }
      th {
        background: #ecf2f5;
        font-weight: bold;
      }
      /* ترويسة الجدول تتكرر أعلى كل صفحة مطبوعة */
      thead { display: table-header-group; }
      tr {
        break-inside: avoid;
      }
      /* ترويسة المصنع في أول الورقة + تذييل مكرّر أسفل كل صفحة — نفس سلوك الشاشة */
      .phead {
        border-bottom: 1.2pt solid #023047;
        padding-bottom: 6px;
        margin-bottom: 10px;
      }
      .phead-id { display: flex; flex-direction: column; gap: 1px; }
      .phead-name { font-size: 15px; font-weight: 900; color: #023047; }
      .phead-en { font-size: 10px; letter-spacing: 0.08em; color: #475569; text-transform: uppercase; }
      .phead-meta { font-size: 9px; color: #475569; margin-top: 2px; }
      .pfoot {
        position: fixed;
        bottom: 6mm;
        left: 10mm;
        right: 10mm;
        border-top: 0.5pt solid #cbd5e1;
        padding-top: 4px;
        display: flex;
        justify-content: space-between;
        gap: 8px;
        font-size: 8.5px;
        color: #475569;
        background: #fff;
      }
      .pfoot-credit { unicode-bidi: plaintext; }
    </style>
    ${branding.headerHtml}
    <h2>${esc(title)}</h2>
    <p>عدد الصفوف: ${rows.length}</p>
    <table>
      <thead><tr>${headers.map((h) => `<th>${esc(h)}</th>`).join("")}</tr></thead>
      <tbody>${rows
        .map((r) => `<tr>${r.map((v, i) => `<td>${cell(v, !!moneyCols?.[i])}</td>`).join("")}</tr>`)
        .join("")}</tbody>
      ${totalsRow}
    </table>
    ${branding.footerHtml}
    </html>`;
  showInAppDocument({ title, html, filename: `${title}.html` });
}

function csvRows(text: string): string[][] {
  const rows: string[][] = [];
  let row: string[] = [],
    value = "",
    quoted = false;
  for (let i = 0; i < text.length; i++) {
    const ch = text[i];
    if (ch === '"') {
      if (quoted && text[i + 1] === '"') {
        value += ch;
        i++;
      } else quoted = !quoted;
    } else if (ch === "," && !quoted) {
      row.push(value);
      value = "";
    } else if ((ch === "\n" || ch === "\r") && !quoted) {
      if (ch === "\r" && text[i + 1] === "\n") i++;
      rows.push([...row, value]);
      row = [];
      value = "";
    } else value += ch;
  }
  if (quoted) throw new Error("علامة اقتباس غير مغلقة في ملف CSV");
  return [...rows, [...row, value]];
}

export async function readImport(file: File) {
  if (file.size > 5 * 1024 * 1024) throw new Error("الحد الأقصى للملف 5 ميجابايت");
  const grid = /\.csv$/i.test(file.name)
    ? csvRows((await file.text()).replace(/^\uFEFF/, ""))
    : /\.xlsx$/i.test(file.name)
      ? await (await import("read-excel-file/browser")).readSheet(file, 1)
      : null;
  if (!grid) throw new Error("اختر ملف xlsx أو CSV بترميز UTF-8");
  if (grid.length > 2001) throw new Error("الحد الأقصى 2,000 سطر لكل استيراد");
  return grid.map((row) =>
    row.map((v) => (v instanceof Date ? v.toISOString().slice(0, 10) : String(v ?? "").trim())),
  );
}

export const defaults = (fields: FieldDef[]): Values =>
  Object.fromEntries(fields.map((f) => [f.key, f.defaultValue ?? (f.kind === "checkbox" ? "false" : "")]));
export const available = (f: FieldDef, v: Values, edit: boolean) => !f.visible || f.visible(v, edit);
export const choices = (f: FieldDef, v: Values) => f.choices?.(v) ?? f.options ?? [];

export function validate(fields: FieldDef[], v: Values, editing = false) {
  for (const f of fields.filter((f) => available(f, v, editing))) {
    const value = (v[f.key] || "").trim();
    if (!value) {
      if (f.required) throw new Error(`«${f.label}» مطلوب`);
      continue;
    }
    if (f.kind === "number" && !Number.isFinite(Number(value))) throw new Error(`«${f.label}» ليس رقماً`);
    if (f.kind === "select" && !choices(f, v).some((o) => o.value === value))
      throw new Error(`اختيار غير صالح في «${f.label}»`);
  }
}

export function importColumns(fields: FieldDef[], headers: string[]) {
  const keys = headers.map((h) => {
    const f = fields.find((f) => h === f.key || h === f.label);
    if (!f) throw new Error(`عمود غير معروف: «${h}». استخدم قالب الاستيراد.`);
    return f;
  });
  if (new Set(keys.map((f) => f.key)).size !== keys.length) throw new Error("عنوان عمود مكرر");
  return keys;
}

export function importValues(fields: FieldDef[], columns: FieldDef[], cells: string[]): Values {
  if (cells.slice(columns.length).some(Boolean)) throw new Error("قيم إضافية بلا عنوان عمود");
  const v = defaults(fields);
  // Resolve selectors in form order, so dependent options see their canonical parent IDs.
  for (const f of fields) {
    const input = cells[columns.indexOf(f)];
    if (!input) continue;
    if (f.kind === "checkbox") {
      if (!/^(true|false|1|0|نعم|لا)$/i.test(input)) throw new Error(`«${f.label}»: استخدم نعم أو لا`);
      v[f.key] = String(/^(true|1|نعم)$/i.test(input));
    } else if (f.kind === "select") {
      const opts = choices(f, v);
      const exact = opts.find((o) => o.value === input),
        byLabel = opts.filter((o) => o.label === input);
      if (!exact && byLabel.length !== 1)
        throw new Error(`قيمة غير معروفة أو ملتبسة في «${f.label}»: ${input}`);
      v[f.key] = (exact ?? byLabel[0]).value;
    } else v[f.key] = input;
  }
  for (const [i, f] of columns.entries())
    if (cells[i] && !available(f, v, false)) throw new Error(`«${f.label}» لا ينطبق على هذا السطر`);
  validate(fields, v);
  return v;
}
