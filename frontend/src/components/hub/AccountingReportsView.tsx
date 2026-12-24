import React, { useState } from "react";
import { Banknote, LockKeyhole, Printer, FileText } from "lucide-react";
import { apiPost } from "../../api";
import { showInAppDocument } from "../../inAppDocs";
import { fmtMoney } from "../../format";
import { ColumnDef, Workbench } from "../workbench/Workbench";

// Changing the report changes the rows/columns of the same register; there are no entry tabs here.
const reports = [
  ["ميزان المراجعة", "/api/accounting/trial-balance"],
  ["قائمة الدخل", "/api/accounting/profit-loss"],
  ["ربحية الفواتير", "/api/sales/profitability"],
  ["أعمار ديون الموردين", "/api/accounting/ap-aging"],
  ["الفترات المالية", "/api/accounting/periods"],
];
// التقارير الأساسية المعروضة للمحاسب المبتدئ في الوضع السهل.
// (لم يعد هناك وضع سهل/متقدم — كل التقارير معروضة بشكل بسيط)
// شرح مختصر لكل تقرير، مع صياغة أبسط عند تفعيل الوضع السهل.
const reportDescriptions = [
  "قائمة بكل حساباتك وأرصدتها الحالية",
  "يعرض الإيرادات والمصروفات وصافي الربح للفترة",
  "يعرض هامش الربح لكل فاتورة مبيعات",
  "يعرض أعمار الفواتير المستحقة للموردين",
  "إدارة فترات الإقفال المحاسبي",
];
const easyDescriptions = [
  "",
  "يعرض لك الإيرادات والمصروفات والصافي",
  "يعرض لك كم ربحت من كل فاتورة",
  "يعرض لك كم تدين للموردين ومتى تستحق",
  "",
];
// خطوات استخدام مختصرة تظهر أعلى التقرير مباشرة.
const reportSteps = [
  ["اختر ميزان المراجعة", "حدد الفترة إذا أردت ثم اضغط تحديث", "راجع الأرصدة أو افتح حركة أي حساب"],
  ["اختر قائمة الدخل", "حدد الفترة ثم اضغط تحديث", "راجع الإيرادات والمصروفات وصافي الربح"],
  ["اختر ربحية الفواتير", "حدد فترة المبيعات ثم اضغط تحديث", "راجع المكسب وهامش الربح لكل فاتورة"],
  ["اختر أعمار ديون الموردين", "اضغط تحديث لعرض المستحقات", "راجع المستحق والأعمار ثم سدّد عند الحاجة"],
  ["اختر الفترات المالية", "اضغط تحديث لعرض حالة الفترات", "استخدم إقفال أو إعادة فتح حسب الصلاحية"],
];
const cols = (pairs: string[][]): ColumnDef<any>[] => pairs.map(([key, label]) => ({ key, label }));
const accounts = cols([
  ["account_code", "الكود"],
  ["account_name", "الحساب"],
  ["debit", "مدين"],
  ["credit", "دائن"],
  ["balance", "الرصيد"],
]);
const columns = [
  accounts,
  accounts,
  cols([
    ["invoice_number", "الفاتورة"],
    ["customer_name", "العميل"],
    ["revenue", "بيع"],
    ["cost", "التكلفة"],
    ["gross_profit", "المكسب"],
    ["margin_pct", "هامش %"],
  ]),
  [
    ...cols([
      ["supplier_name", "المورد"],
      ["received_total", "قيمة الوارد"],
      ["paid_total", "مسدّد"],
      ["outstanding", "المستحق"],
    ]),
    ...["0-30", "31-60", "61-90", "90+"].map((key) => ({
      key,
      label: `${key} يوم`,
      render: (r: any) => fmtMoney(r.aging[key]),
      sheetValue: (r: any) => r.aging[key],
    })),
  ],
  cols([
    ["label", "الفترة"],
    ["status", "الحالة"],
    ["closed_by", "أقفلها"],
    ["closed_at", "تاريخ الإقفال"],
    ["note", "ملاحظة"],
  ]),
];
export function AccountingReportsView({
  hasPerm,
  notify,
}: {
  hasPerm: (p: string) => boolean;
  notify: (msg: string, kind?: "success" | "error") => void;
}) {
  // كل التقارير معروضة بشكل بسيط — لا يوجد وضع متقدم.
  const [report, setReport] = useState(1),
    [data, setData] = useState<any>(null),
    [start, setStart] = useState(""),
    [end, setEnd] = useState("");
  const period = report < 3,
    qs = new URLSearchParams();
  if (start) qs.set("date_from", start);
  if (end) qs.set("date_to", end);
  // جميع التقارير معروضة دائماً — كل شيء سهل.
  const visibleReports = reports.map((item, index) => ({ item, index }));
  const reportDescription = easyDescriptions[report] || reportDescriptions[report];
  const openDoc = (title: string, url: string) => showInAppDocument({ title, url });
  const applyPreset = (kind: "month" | "quarter" | "year" | "clear") => {
    const today = new Date();
    const iso = (d: Date) => d.toISOString().slice(0, 10);
    if (kind === "clear") {
      setStart("");
      setEnd("");
      return;
    }
    const endDate = iso(today);
    const startDate =
      kind === "year"
        ? iso(new Date(today.getFullYear(), 0, 1))
        : kind === "quarter"
          ? iso(new Date(today.getFullYear(), Math.floor(today.getMonth() / 3) * 3, 1))
          : iso(new Date(today.getFullYear(), today.getMonth(), 1));
    setStart(startDate);
    setEnd(endDate);
  };
  const [account, setAccount] = useState("");
  const [accountData, setAccountData] = useState<{ opening_balance: number; closing_balance: number } | null>(
    null,
  );
  if (account)
    return (
      <Workbench
        title={`دفتر حساب ${account}`}
        endpoint={`/api/accounting/ledger/${account}?${qs}`}
        idKey="row_id"
        onResponse={setAccountData}
        totalLine={() =>
          accountData &&
          `رصيد افتتاحي: ${fmtMoney(accountData.opening_balance)} · رصيد ختامي: ${fmtMoney(accountData.closing_balance)}`
        }
        tools={
          <button className="hmi-btn hmi-btn-neutral" onClick={() => setAccount("")}>
            رجوع للتقرير
          </button>
        }
        columns={cols([
          ["entry_date", "التاريخ"],
          ["entry_number", "القيد"],
          ["description", "البيان"],
          ["debit", "مدين"],
          ["credit", "دائن"],
          ["balance", "الرصيد بعدها"],
        ])}
      />
    );
  return (
    <div className="space-y-2" dir="rtl">
      <div className="scada-panel p-3">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div>
            <div className="text-sm font-extrabold flex items-center gap-2">
              <FileText className="w-4 h-4 text-sky-400" />
              مركز التقارير المالية
            </div>
            <div className="text-[11px] text-slate-400 mt-1">
              اختر التقرير والفترة، ثم راجع النتيجة المشروحة.
            </div>
          </div>
          <div className="flex flex-col items-end gap-2">
            <span className="ui-chip ui-chip-info">{reports[report][0]}</span>
          </div>
        </div>
      </div>
      <div className="scada-panel flex flex-wrap items-end gap-2 p-2 text-xs">
        <label className="flex flex-col gap-0.5" title="اختر التقرير الذي تريد عرضه">
          <span className="text-[10px] text-slate-500">البيان المحاسبي</span>
          <select
            className="field-input py-1 w-[190px]"
            value={report}
            onChange={(e) => {
              setData(null);
              setReport(Number(e.target.value));
            }}
          >
            {visibleReports.map(({ item: [t], index }) => (
              <option key={t} value={index}>
                {t}
              </option>
            ))}
          </select>
        </label>
        {period && (
          <>
            <label className="flex flex-col gap-0.5">
              <span className="text-[10px] text-slate-500">من تاريخ</span>
              <input
                type="date"
                className="field-input py-1 w-[140px]"
                value={start}
                onChange={(e) => setStart(e.target.value)}
              />
            </label>
            <label className="flex flex-col gap-0.5">
              <span className="text-[10px] text-slate-500">إلى تاريخ</span>
              <input
                type="date"
                className="field-input py-1 w-[140px]"
                value={end}
                onChange={(e) => setEnd(e.target.value)}
              />
            </label>
            {(start || end) && (
              <span className="ui-chip ui-chip-info self-center" title="الفترة مفعّلة — التقرير مقتصر على هذه التواريخ">
                فترة مفعّلة
              </span>
            )}
            <div className="flex items-end gap-1 pb-0.5">
              <button type="button" className="hmi-btn hmi-btn-neutral hmi-btn-sm" onClick={() => applyPreset("month")}>
                الشهر الحالي
              </button>
              <button type="button" className="hmi-btn hmi-btn-neutral hmi-btn-sm" onClick={() => applyPreset("quarter")}>
                الربع الحالي
              </button>
              <button type="button" className="hmi-btn hmi-btn-neutral hmi-btn-sm" onClick={() => applyPreset("year")}>
                السنة الحالية
              </button>
              <button type="button" className="hmi-btn hmi-btn-neutral hmi-btn-sm" onClick={() => applyPreset("clear")}>
                كل الفترات
              </button>
            </div>
            <button
              className="hmi-btn hmi-btn-neutral"
              onClick={() => openDoc("بيان الضريبة", `/api/accounting/vat-report/print?${qs}`)}
            >
              بيان الضريبة للفترة
            </button>
          </>
        )}
      </div>
      {/* دليل سريع ثابت أعلى كل تقرير لمساعدة المحاسب على إكمال الخطوات بالترتيب */}
      <div className="scada-panel p-2.5 text-xs">
        <div className="flex flex-wrap items-start justify-between gap-2">
          <div>
            <div className="font-extrabold text-sky-300">كيف أستخدم هذا التقرير؟</div>
            <p className="mt-1 text-slate-300">{reportDescription}</p>
          </div>
          <span className="ui-chip ui-chip-info">شرح مبسط</span>
        </div>
        <ol className="mt-2 grid gap-1.5 sm:grid-cols-3">
          {reportSteps[report].map((step, i) => (
            <li
              key={step}
              className="flex items-start gap-1.5 rounded border border-slate-700/60 bg-slate-900/40 px-2 py-1.5"
            >
              <span className="mt-0.5 flex h-4 w-4 shrink-0 items-center justify-center rounded-full bg-sky-500/20 text-[10px] font-bold text-sky-300">
                {i + 1}
              </span>
              <span>{step}</span>
            </li>
          ))}
        </ol>
      </div>
      <Workbench
        key={report}
        title={reports[report][0]}
        endpoint={reports[report][1] + (period ? `?${qs}` : "")}
        columns={columns[report]}
        onResponse={setData}
        idKey={["account_code", "account_code", "invoice_id", "supplier_id", "label"][report]}
        rowsKey={report === 2 ? "invoices" : "rows"}
        filters={[{ key: "q", label: "بحث داخل البيان", kind: "text" }]}
        clientFilter={(r, v) =>
          !v.q ||
          columns[report].some((c) =>
            String(r[c.key] ?? "")
              .toLowerCase()
              .includes(v.q.trim().toLowerCase()),
          )
        }
        rowActions={
          report <= 1
            ? [
                {
                  key: "ledger",
                  icon: FileText,
                  label: "حركة الحساب في الفترة",
                  onClick: (r) => setAccount(r.account_code),
                },
              ]
            : report === 4
              ? [
                  {
                    key: "closing",
                    label: "تقرير إقفال الفترة",
                    icon: Printer,
                    onClick: (r) =>
                      openDoc(
                        `إقفال ${r.label}`,
                        `/api/accounting/closing-report/print?year=${r.year}&month=${r.month}`,
                      ),
                  },
                  {
                    key: "toggle",
                    label: "إقفال / إعادة فتح",
                    icon: LockKeyhole,
                    visible: () => hasPerm("system.settings"),
                    onClick: async (r, a) => {
                      if (!confirm(`${r.status === "CLOSED" ? "إعادة فتح" : "إقفال"} الفترة ${r.label}؟`))
                        return;
                      try {
                        await apiPost(
                          `/api/accounting/periods/${r.year}/${r.month}/${r.status === "CLOSED" ? "reopen" : "close"}`,
                          {},
                        );
                        await a.reload();
                      } catch (e: any) {
                        notify(e.message, "error");
                      }
                    },
                  },
                ]
              : report === 3
                ? [
                    {
                      key: "payment",
                      icon: Banknote,
                      label: "سداد للمورد",
                      visible: (r) => hasPerm("purchase.manage") && r.outstanding > 0,
                      onClick: (r, a) => a.create({ supplier_id: String(r.supplier_id) }),
                    },
                  ]
                : []
        }
        createEndpoint={report === 3 && hasPerm("purchase.manage") ? "/api/supplier-payments" : undefined}
        createLabel="سداد مورد"
        fields={
          report === 3
            ? [
                {
                  key: "supplier_id",
                  label: "المورد",
                  kind: "select",
                  required: true,
                  options: (data?.rows || [])
                    .filter((r: any) => r.outstanding > 0)
                    .map((r: any) => ({ value: String(r.supplier_id), label: r.supplier_name })),
                },
                { key: "amount", label: "مبلغ السداد", kind: "number", required: true },
                {
                  key: "method",
                  label: "طريقة السداد",
                  kind: "select",
                  defaultValue: "CASH",
                  options: [
                    { value: "CASH", label: "نقدي" },
                    { value: "BANK", label: "بنك" },
                    { value: "CHEQUE", label: "شيك" },
                  ],
                },
                { key: "reference", label: "المرجع", kind: "text" },
              ]
            : []
        }
        totalLine={(rows) =>
          report === 1
            ? `صافي دخل الفترة: ${fmtMoney(data?.net_profit)}`
            : report === 3
              ? `المستحق للصفوف الظاهرة: ${fmtMoney(rows.reduce((s, r) => s + r.outstanding, 0))}`
              : `عدد الصفوف: ${rows.length}`
        }
      />
    </div>
  );
}
