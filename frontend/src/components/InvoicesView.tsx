import React, { useCallback, useEffect, useMemo, useState } from "react";
import {
  BadgeCheck,
  Banknote,
  Boxes,
  ChevronLeft,
  Download,
  FileMinus2,
  Plus,
  Printer,
  RefreshCw,
  Trash2,
  Undo2,
  Wallet,
  X,
} from "lucide-react";
import { apiGet, apiPost, getAuthToken } from "../api";
import { showInAppDocument } from "../inAppDocs";
import { CollectionDialog } from "./hub/CollectionDialog";
import { HelpButton } from "./TodayView";
import { printSheet } from "./workbench/sheet";
import {
  FilterBar,
  loadSavedFilters,
  saveFilters,
  useDebouncedValue,
} from "./workbench/filters";
import type { FilterDef } from "./workbench/filters";
import { TableTotalsRow } from "./TableTotals";
import { numLocale } from "../format";

/**
 * مركز الفواتير (2.10.0) — **شاشة واحدة** بدل أربع شاشات وأربعة جداول.
 *
 * الفكرة: كل مستند مالي للعميل (فاتورة مبيعات · فاتورة أجرة تصنيع · فاتورة خامات
 * تصنيع · مرتجع) صار **صفاً واحداً في جدول واحد**، والتفريق بينها **فلتر يختاره
 * المستخدم** لا شاشة يتنقّل إليها. والإصدار من **نموذج واحد** بأربعة اختيارات:
 * نوع العميل · نوع المستند · نوع الدفع · العميل.
 *
 * حدود مقصودة: هذه الشاشة لا تحسب ربحاً ولا ضريبة ولا رصيداً — تقرأ من
 * `/api/invoices` الذي يقرأ بدوره الجداول القائمة، وتكتب عبر `/api/invoices`
 * الذي يستدعي دوال اليوم نفسها. لا رقم ثانٍ ولا قيد ثانٍ.
 */

interface Props {
  notify: (msg: string, kind?: "success" | "error" | "info") => void;
  hasPerm?: (code: string) => boolean;
  /** فتح كشف الطرف في الشاشة الموحّدة للكشوف */
  onOpenParty?: (customerId: number) => void;
}

interface Row {
  doc_type: "SALES" | "TOLL_FEE" | "TOLL_MATERIAL" | "RETURN";
  doc_type_ar: string;
  id: number;
  number: string;
  date: string;
  due_date?: string | null;
  customer_id: number;
  customer_name: string;
  customer_type: "PLANT" | "TOLL";
  total: number;
  paid: number;
  remaining: number;
  pay_status: string;
  pay_status_ar: string;
  overdue: boolean;
  print_url: string;
  can_pay: boolean;
  can_cancel: boolean;
  is_return: boolean;
  signed_total: number;
  qty_kg?: number;
}

interface Summary {
  count: number;
  invoiced: number;
  returns: number;
  net: number;
  paid: number;
  outstanding: number;
  overdue: number;
  open_count: number;
}

interface CustomerRow {
  id: number;
  name: string;
  code: string;
  customer_type: "PLANT" | "TOLL";
  raw_type: string;
  account_status: string;
}

const STATUS_CLS: Record<string, string> = {
  PAID: "bg-emerald-500/20 text-emerald-300",
  PARTIAL: "bg-amber-500/20 text-amber-300",
  CREDIT: "bg-rose-500/20 text-rose-300",
  CANCELLED: "bg-slate-500/20 text-slate-300",
  RETURNED: "bg-sky-500/20 text-sky-300",
};

// شروح حالات الدفع — تظهر كتلميح (tooltip) على شارة الحالة في الجدول
const STATUS_TIP: Record<string, string> = {
  PAID: "كاش — فاتورة مدفوعة بالكامل فوراً",
  PARTIAL: "جزئي — دُفعت دفعة والباقي آجل على العميل",
  CREDIT: "آجل — فاتورة تُدفع لاحقاً (دين على العميل)",
  CANCELLED: "ملغاة — أُلغيت بقيد عكسي ولم تُحذف من السجل",
  RETURNED: "مرتجع — أُرجعت بضاعة للعميل",
};

// شروح المصطلحات المالية — تظهر كتلميح على عناوين الأعمدة وحقول التفاصيل
const TERM_TIP: Record<string, string> = {
  الإجمالي: "إجمالي قيمة الفاتورة قبل الضريبة",
  المدفوع: "المبلغ الذي دفعه العميل حتى الآن",
  المتبقي: "المبلغ المتبقي على العميل",
};

const DOC_ICON: Record<string, React.FC<{ className?: string }>> = {
  SALES: Banknote,
  TOLL_FEE: Boxes,
  TOLL_MATERIAL: Boxes,
  RETURN: Undo2,
};

const fmt = (v: number | undefined) =>
  (Number(v) || 0).toLocaleString(numLocale(), { minimumFractionDigits: 2, maximumFractionDigits: 2 });

const todayISO = () => new Date().toISOString().slice(0, 10);

interface LineDraft {
  finished_product_id?: number;
  description: string;
  qty_kg: string;
  /** وحدة السطر — الكيلو افتراضاً، وقطعة/لتر/متر للأصناف المعدودة (2.10.8) */
  unit: string;
  unit_price: string;
  discount: string;
}

// الأصناف المعدودة (فلاتر، قطع غيار، زيوت باللتر) لا تُقاس بالكيلو.
// بلا هذا الاختيار كان كل سطر يُطبع تحت عنوان «الكمية (كجم)» ولو كان 12 قطعة.
const UNIT_OPTIONS = [
  { value: "KG", label: "كجم" },
  { value: "PIECE", label: "قطعة" },
  { value: "LITER", label: "لتر" },
  { value: "METER", label: "متر" },
  { value: "TON", label: "طن" },
];

const emptyLine = (): LineDraft => ({
  description: "",
  qty_kg: "",
  unit: "KG",
  unit_price: "",
  discount: "",
});

// The summary and XLSX cover all matches, never just the API's first page.
async function invoiceRegister(query: URLSearchParams, current = () => true) {
  const params = new URLSearchParams(query);
  params.set("limit", "500");
  const fetchPage = () =>
    apiGet<{
      rows: Row[];
      count: number;
      summary: Summary;
      default_sales_vat: number;
      doc_types: { key: string; label: string }[];
    }>(`/api/invoices?${params}`);
  const first = await fetchPage();
  while (current() && first.rows.length < first.count) {
    params.set("offset", String(first.rows.length));
    const next = await fetchPage();
    if (!next.rows.length) break;
    first.rows.push(...next.rows);
  }
  return first;
}

export const InvoicesView: React.FC<Props> = ({ notify, hasPerm, onOpenParty }) => {
  const [rows, setRows] = useState<Row[]>([]);
  const [summary, setSummary] = useState<Summary | null>(null);
  const [docTypes, setDocTypes] = useState<Array<{ key: string; label: string }>>([]);
  const [customers, setCustomers] = useState<CustomerRow[]>([]);
  const [busy, setBusy] = useState(false);
  const [defaultVat, setDefaultVat] = useState(0);
  const [page, setPage] = useState(0);
  const [loading, setLoading] = useState(true);

  // ---- الفلاتر (كلها بيد المستخدم) — تُحفظ آخر قيمتها في localStorage لكل مستخدم ----
  const savedFilters = React.useMemo(() => loadSavedFilters("pluto.invoices.filters"), []);
  const [docType, setDocType] = useState(savedFilters.doc_type || "ALL");
  const [customerType, setCustomerType] = useState(savedFilters.customer_type || "ALL");
  const [customerId, setCustomerId] = useState(savedFilters.customer_id || "");
  const [payStatus, setPayStatus] = useState(savedFilters.pay_status || "ALL");
  const [dateFrom, setDateFrom] = useState(savedFilters.date_from || "");
  const [dateTo, setDateTo] = useState(savedFilters.date_to || "");
  const [qInput, setQInput] = useState(savedFilters.q || "");
  // البحث يُهذَّب 350ms قبل أن يدخل استعلام الخادم — لا جلب مع كل حرف
  const q = useDebouncedValue(qInput, 350);

  const [drawer, setDrawer] = useState<Row | null>(null);
  const [payOpen, setPayOpen] = useState<Row | "ACCOUNT" | null>(null);
  const [formOpen, setFormOpen] = useState(false);

  // ---- النموذج الواحد ----
  const [fCustomerType, setFCustomerType] = useState<"PLANT" | "TOLL">("PLANT");
  const [fDocType, setFDocType] = useState("SALES");
  const [fPayMode, setFPayMode] = useState("CASH");
  const [fCustomerId, setFCustomerId] = useState("");
  const [fDate, setFDate] = useState(todayISO());
  const [fDue, setFDue] = useState("");
  const [fTax, setFTax] = useState("");
  const [fPaidNow, setFPaidNow] = useState("");
  const [method, setMethod] = useState("CASH");
  const [fNote, setFNote] = useState("");
  const [fRestock, setFRestock] = useState(true);
  const [fFeePerKg, setFFeePerKg] = useState("");
  const [fMaterialId, setFMaterialId] = useState("");
  const [fPeriodFrom, setFPeriodFrom] = useState("");
  const [fPeriodTo, setFPeriodTo] = useState("");
  const [lines, setLines] = useState<LineDraft[]>([emptyLine()]);

  const [sourceOptions, setSourceOptions] = useState<any[]>([]),
    [sourceId, setSourceId] = useState("");
  const [materialOptions, setMaterialOptions] = useState<{ id: number; code: string; name: string }[]>([]);
  useEffect(() => {
    let current = true;
    setSourceOptions([]);
    setSourceId("");
    setLines([emptyLine()]);
    setFMaterialId("");
    setMaterialOptions([]);
    if (formOpen && fCustomerId) {
      const path =
        fDocType === "SALES"
          ? "/api/sales-invoices/sellable-work-orders"
          : fDocType === "RETURN"
            ? "/api/invoices?doc_type=SALES"
            : fDocType === "TOLL_FEE"
              ? "/api/toll/work-orders"
              : "/api/toll/unbilled-supplies";
      (fDocType === "RETURN"
        ? invoiceRegister(new URLSearchParams({ doc_type: "SALES", customer_id: fCustomerId }), () => current)
        : apiGet<any>(path + `?customer_id=${fCustomerId}`)
      )
        .then((data) => {
          if (!current) return;
          if (fDocType === "TOLL_MATERIAL")
            setMaterialOptions(
              Array.from(
                new Map<number, { id: number; name: string; code: string }>(
                  data.items.map((r: any) => [
                    r.material_id,
                    { id: r.material_id, name: r.material, code: r.code },
                  ]),
                ).values(),
              ),
            );
          else setSourceOptions(data.rows || data);
        })
        .catch((e) => current && notify(e.message, "error"));
    }
    return () => {
      current = false;
    };
  }, [formOpen, fCustomerId, fDocType, notify]);
  const sourceOrder = sourceOptions.find((o) => String(o.work_order_id) === sourceId);
  useEffect(() => {
    if (fDocType !== "RETURN" || !sourceId) return;
    let active = true;
    apiGet<any>(`/api/sales-invoices/${Number(sourceId)}`)
      .then((inv) => {
        if (active)
          setLines(
            inv.items.map((l: any) => ({
              ...emptyLine(),
              description: l.description,
              finished_product_id: l.finished_product_id || undefined,
              qty_kg: String(l.qty_kg),
              unit: l.unit || "KG",
              unit_price: String(
                inv.subtotal && l.qty_kg
                  ? Number(((l.total / l.qty_kg) * (inv.total / inv.subtotal)).toFixed(8))
                  : l.unit_price,
              ),
            })),
          );
      })
      .catch((e) => active && notify(e.message, "error"));
    return () => {
      active = false;
    };
  }, [sourceId, fDocType, notify]);
  const canManage = !!hasPerm?.("sales.manage") || !!hasPerm?.("toll.invoice");

  const query = useMemo(() => {
    const p = new URLSearchParams();
    if (docType !== "ALL") p.set("doc_type", docType);
    if (customerType !== "ALL") p.set("customer_type", customerType);
    if (customerId) p.set("customer_id", customerId);
    if (payStatus !== "ALL") p.set("pay_status", payStatus);
    if (dateFrom) p.set("date_from", dateFrom);
    if (dateTo) p.set("date_to", dateTo);
    if (q.trim()) p.set("q", q.trim());
    return p;
  }, [docType, customerType, customerId, payStatus, dateFrom, dateTo, q]);

  const sequence = React.useRef(0);
  const load = useCallback(async () => {
    const request = ++sequence.current;
    setBusy(true);
    try {
      const res = await invoiceRegister(query, () => request === sequence.current);
      if (request !== sequence.current) return;
      setRows(res.rows);
      setPage(0);
      setDefaultVat(res.default_sales_vat);
      setSummary(res.summary || null);
      setDocTypes(res.doc_types || []);
    } catch (e: any) {
      if (request === sequence.current) {
        setRows([]);
        setSummary(null);
        notify(e.message, "error");
      }
    } finally {
      if (request === sequence.current) {
        setBusy(false);
        setLoading(false);
      }
    }
  }, [query, notify]);

  useEffect(() => {
    void load();
    return () => {
      sequence.current++;
    };
  }, [load]);

  useEffect(() => {
    apiGet<CustomerRow[]>("/api/invoices/customers")
      .then(setCustomers)
      .catch(() => setCustomers([]));
  }, []);

  const filteredCustomers = useMemo(
    () =>
      customers.filter((c) =>
        customerType === "ALL" ? true : c.customer_type === customerType || c.raw_type === "BOTH",
      ),
    [customers, customerType],
  );

  const formCustomers = useMemo(
    () =>
      customers.filter(
        (c) => (c.customer_type === fCustomerType || c.raw_type === "BOTH") && c.account_status === "ACTIVE",
      ),
    [customers, fCustomerType],
  );

  // عميل محفوظ من جلسة سابقة قد لا يطابق نوع العميل الحالي — يُزال بدل إرجاع جدول فارغ
  useEffect(() => {
    if (!customers.length || !customerId) return;
    if (!filteredCustomers.some((c) => String(c.id) === customerId)) setCustomerId("");
  }, [customers, filteredCustomers, customerId]);

  // تعريفات الفلاتر بالشريط الموحّد — «الكل» تُرسَل كقيمة فارغة
  const invoiceFilters: FilterDef[] = useMemo(
    () => [
      {
        key: "doc_type",
        label: "نوع المستند",
        kind: "select",
        options: docTypes.map((t) => ({ value: t.key, label: t.label })),
      },
      {
        key: "customer_type",
        label: "نوع العميل",
        kind: "select",
        options: [
          { value: "PLANT", label: "عميل مصنع" },
          { value: "TOLL", label: "تصنيع لدى الغير" },
        ],
      },
      {
        key: "customer_id",
        label: "العميل",
        kind: "select",
        width: "w-[190px]",
        options: filteredCustomers.map((c) => ({ value: String(c.id), label: c.name })),
      },
      {
        key: "pay_status",
        label: "حالة الدفع",
        kind: "select",
        width: "w-[170px]",
        hint: "كاش: مدفوعة بالكامل · جزئي: دفعة الآن والباقي آجل · آجل: لا دفع الآن",
        options: [
          { value: "PAID", label: "مدفوعة" },
          { value: "COLLECTED", label: "عليها تحصيل (كامل أو جزئي)" },
          { value: "PARTIAL", label: "مدفوعة جزئياً" },
          { value: "CREDIT", label: "آجلة" },
          { value: "OPEN", label: "غير مسدّدة (آجلة + جزئي)" },
          { value: "OVERDUE", label: "متأخرة" },
          { value: "RETURNED", label: "مرتجع" },
          { value: "CANCELLED", label: "ملغاة" },
        ],
      },
      {
        key: "q",
        label: "بحث",
        kind: "text",
        width: "w-[180px]",
        placeholder: "رقم المستند أو العميل",
      },
      { key: "date_from", label: "من تاريخ", kind: "date" },
      { key: "date_to", label: "إلى تاريخ", kind: "date" },
    ],
    [docTypes, filteredCustomers],
  );

  const filterValues: Record<string, string> = {
    doc_type: docType === "ALL" ? "" : docType,
    customer_type: customerType === "ALL" ? "" : customerType,
    customer_id: customerId,
    pay_status: payStatus === "ALL" ? "" : payStatus,
    date_from: dateFrom,
    date_to: dateTo,
    q: qInput,
  };
  const onFilterChange = (key: string, value: string) => {
    switch (key) {
      case "doc_type":
        setDocType(value || "ALL");
        break;
      case "customer_type":
        setCustomerType(value || "ALL");
        setCustomerId("");
        break;
      case "customer_id":
        setCustomerId(value);
        break;
      case "pay_status":
        setPayStatus(value || "ALL");
        break;
      case "date_from":
        setDateFrom(value);
        break;
      case "date_to":
        setDateTo(value);
        break;
      case "q":
        setQInput(value);
        break;
    }
  };

  const linesTotal = useMemo(
    () =>
      lines.reduce((sum, l) => {
        const gross = (Number(l.qty_kg) || 0) * (Number(l.unit_price) || 0);
        return sum + Math.max(0, gross - (Number(l.discount) || 0));
      }, 0),
    [lines],
  );
  const taxRate =
    fDocType === "RETURN" ? 0 : fTax === "" && fDocType === "SALES" ? defaultVat : Number(fTax) || 0;
  const previewTotal =
    fDocType === "TOLL_MATERIAL"
      ? null
      : Math.round(
          (fDocType === "TOLL_FEE" ? Number(lines[0]?.qty_kg || 0) * Number(fFeePerKg || 0) : linesTotal) *
            (1 + taxRate / 100) *
            100,
        ) / 100;

  const openPrint = (r: Row) =>
    showInAppDocument({
      title: `${r.doc_type_ar} ${r.number}`,
      subtitle: `${r.customer_name} · ${r.date}`,
      url: r.print_url,
      filename: `${r.number}.html`,
    });

  const exportExcel = async () => {
    try {
      const token = getAuthToken();
      const res = await fetch(`/api/invoices/export.xlsx?${query.toString()}`, {
        headers: token ? { "X-Pluto-Token": token } : undefined,
        credentials: "same-origin",
      });
      if (!res.ok) throw new Error(`تعذر التصدير (${res.status})`);
      const blob = await res.blob();
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = `invoices-${todayISO()}.xlsx`;
      document.body.appendChild(a);
      a.click();
      a.remove();
      window.setTimeout(() => URL.revokeObjectURL(url), 30_000);
      notify("تم تصدير الجدول المفلتر إلى إكسل", "success");
    } catch (e: any) {
      notify(e.message, "error");
    }
  };

  const cancelDoc = async (r: Row) => {
    if (!r.can_cancel) return notify("هذا النوع لا يُلغى من هنا", "info");
    const reason = window.prompt(`سبب إلغاء ${r.doc_type_ar} ${r.number}؟ (إلزامي)`, "");
    if (!reason || !reason.trim()) return;
    setBusy(true);
    try {
      const url =
        r.doc_type === "SALES" ? `/api/sales-invoices/${r.id}/cancel` : `/api/sales-returns/${r.id}/cancel`;
      await apiPost(url, { reason });
      notify("أُلغي المستند بقيد عكسي — لم يُحذف شيء من التاريخ", "success");
      setDrawer(null);
      void load();
    } catch (e: any) {
      notify(e.message, "error");
    } finally {
      setBusy(false);
    }
  };

  const resetForm = () => {
    setFCustomerId("");
    setFDate(todayISO());
    setFDue("");
    setFTax("");
    setFPaidNow("");
    setMethod("CASH");
    setFNote("");
    setFRestock(true);
    setFFeePerKg("");
    setFMaterialId("");
    setFPeriodFrom("");
    setFPeriodTo("");
    setLines([emptyLine()]);
  };

  const submitForm = async () => {
    if (busy) return;
    if (!fCustomerId) return notify("اختر العميل", "error");
    const payload: any = {
      customer_id: Number(fCustomerId),
      customer_type: fCustomerType,
      doc_type: fDocType,
      payment_mode: fDocType === "RETURN" ? "CREDIT" : fPayMode,
      payment_method: method,
      invoice_date: fDate || undefined,
      due_date: fDue || undefined,
      tax_rate: fTax === "" ? undefined : Number(fTax),
      notes: fNote || undefined,
    };
    if (fDocType === "SALES" || fDocType === "RETURN") {
      if (
        lines.some(
          (l) =>
            !(Number(l.qty_kg) > 0) ||
            !l.unit_price.trim() ||
            Number(l.unit_price) < 0 ||
            !Number.isFinite(Number(l.unit_price)),
        )
      )
        return notify("راجع كمية وسعر كل بند قبل الإصدار", "error");
      const clean = lines
        .filter((l) => Number(l.qty_kg) > 0)
        .map((l) => ({
          finished_product_id: l.finished_product_id,
          description: l.description || undefined,
          qty_kg: Number(l.qty_kg),
          unit: l.unit || "KG",
          unit_price: Number(l.unit_price) || 0,
          discount: Number(l.discount) || 0,
        }));
      if (fDocType === "SALES" && sourceId && clean.some((l) => !l.finished_product_id))
        return notify("اختر الباتشة لكل بند", "error");
      if (!clean.length) return notify("أضف بنداً واحداً بكمية أكبر من صفر", "error");
      payload.lines = clean;
    }
    if (fDocType === "RETURN") {
      payload.invoice_id = Number(sourceId) || null;
      payload.return_reason = fNote || "مرتجع";
      payload.restock = fRestock;
    }
    if (fDocType === "TOLL_FEE") {
      const qty = Number(lines[0]?.qty_kg) || 0;
      if (!(qty > 0)) return notify("اكتب الكمية المفوترة بالأجرة", "error");
      payload.lines = [{ qty_kg: qty, unit_price: Number(fFeePerKg) || 0 }];
      payload.toll_work_order_id = Number(sourceId) || null;
      payload.fee_per_kg = Number(fFeePerKg) || undefined;
    }
    if (fDocType === "TOLL_MATERIAL") {
      payload.material_id = Number(fMaterialId) || null;
      payload.date_from = fPeriodFrom || undefined;
      payload.date_to = fPeriodTo || undefined;
    }
    if (fPayMode === "PARTIAL" && fDocType !== "RETURN") {
      const amount = Number(fPaidNow) || 0;
      if (!(amount > 0)) return notify("اكتب المبلغ المدفوع الآن (أو اختر آجل)", "error");
      payload.paid_now = amount;
    }

    setBusy(true);
    try {
      const res = await apiPost<any>("/api/invoices", payload);
      notify(res.message_ar || "أُصدر المستند", "success");
      setFormOpen(false);
      resetForm();
      void load();
      if (res.print_url) {
        showInAppDocument({
          title: `${res.doc_type_ar} ${res.number}`,
          subtitle: `الإجمالي ${fmt(res.total)}`,
          url: res.print_url,
          filename: `${res.number}.html`,
        });
      }
    } catch (e: any) {
      notify(e.message, "error");
    } finally {
      setBusy(false);
    }
  };

  // حفظ الفلاتر — القيمة الافتراضية («الكل»/فارغ) لا تُخزَّن
  useEffect(() => {
    saveFilters("pluto.invoices.filters", {
      doc_type: docType === "ALL" ? "" : docType,
      customer_type: customerType === "ALL" ? "" : customerType,
      customer_id: customerId,
      pay_status: payStatus === "ALL" ? "" : payStatus,
      date_from: dateFrom,
      date_to: dateTo,
      q: qInput,
    });
  }, [docType, customerType, customerId, payStatus, dateFrom, dateTo, qInput]);

  const resetFilters = () => {
    setDocType("ALL");
    setCustomerType("ALL");
    setCustomerId("");
    setPayStatus("ALL");
    setDateFrom("");
    setDateTo("");
    setQInput("");
  };

  const kpi = [
    {
      lbl: "المفوتر (بعد المرتجعات)",
      val: summary?.net ?? 0,
      cls: "text-sky-300",
      icon: BadgeCheck,
      onClick: () => {
        setDocType("ALL");
        setPayStatus("ALL");
      },
    },
    {
      lbl: "المُحصَّل",
      val: summary?.paid ?? 0,
      cls: "text-emerald-300",
      icon: Banknote,
      onClick: () => setPayStatus("COLLECTED"),
    },
    {
      lbl: "مستحق على العملاء",
      val: summary?.outstanding ?? 0,
      cls: "text-rose-300",
      icon: Wallet,
      onClick: () => setPayStatus("OPEN"),
    },
    {
      lbl: "مرتجعات",
      val: summary?.returns ?? 0,
      cls: "text-amber-300",
      icon: FileMinus2,
      onClick: () => setDocType("RETURN"),
    },
  ];

  return (
    <div className="space-y-2 text-xs" dir="rtl">
      {/* ---------- المجاميع (كل رقم يفلتر الجدول عند النقر) ---------- */}
      <div className="grid grid-cols-2 lg:grid-cols-4 gap-2">
        {kpi.map((c) => {
          const Icon = c.icon;
          return (
            <button
              key={c.lbl}
              onClick={c.onClick}
              title="اضغط لتضييق الجدول على هذا الرقم"
              className="scada-panel p-2.5 text-right hover:border-sky-400/50"
            >
              <div className="flex items-center justify-between text-[10.5px] text-slate-500">
                <span>{c.lbl}</span>
                <Icon className={`w-3.5 h-3.5 ${c.cls}`} />
              </div>
              <div className={`font-mono font-extrabold text-base mt-1 ${c.cls}`}>{fmt(c.val)}</div>
            </button>
          );
        })}
      </div>

      {/* ---------- شريط الفلاتر (المكوّن الموحّد) ---------- */}
      <div className="scada-panel p-2">
        <FilterBar
          filters={invoiceFilters}
          values={filterValues}
          onChange={onFilterChange}
          onClear={resetFilters}
          resultText={!loading && summary ? `النتائج: ${summary.count}` : undefined}
          headerExtra={
            /* زر إرشاد للمحاسب المبتدئ: يشرح خطوات إصدار الفاتورة */
            <HelpButton
              text="خطوات إصدار فاتورة: 1) اضغط «فاتورة جديدة» ← 2) اختر نوع العميل ونوع المستند ونوع الدفع ← 3) اختر العميل ثم أضف البنود ← 4) اضغط «إصدار». التحصيل من العميل يتم لاحقاً بزر البنك في صف الفاتورة."
            />
          }
          trailing={
            <>

          <div className="flex items-center gap-1">

          <div className="flex items-center gap-1">
            <button onClick={load} className="hmi-btn hmi-btn-neutral py-1 px-2 text-[11px]">
              <RefreshCw className={`w-3 h-3 ${busy ? "animate-spin" : ""}`} /> تحديث
            </button>
            <button
              className="hmi-btn hmi-btn-neutral"
              disabled={busy}
              title="طباعة جدول الفواتير مع الإجماليات — يطبع نفس ما يظهر في الجدول بعد الفلاتر"
              onClick={() => {
                const totals: (string | number)[] = [
                  "الإجمالي",
                  "",
                  "",
                  "",
                  "",
                  summary?.net ?? 0,
                  summary?.paid ?? 0,
                  summary?.outstanding ?? 0,
                  "",
                ];
                void printSheet(
                  "سجل الفواتير",
                  ["المستند", "النوع", "العميل", "نوع العميل", "التاريخ", "الإجمالي", "المدفوع", "المتبقي", "الحالة"],
                  rows.map((r) => [
                    r.number,
                    r.doc_type_ar,
                    r.customer_name,
                    r.customer_type === "TOLL" ? "تصنيع لدى الغير" : "عميل مصنع",
                    r.date,
                    r.signed_total,
                    r.paid,
                    r.remaining,
                    r.pay_status_ar,
                  ]),
                  totals,
                );
              }}
            >
              <Printer className="w-3 h-3" /> طباعة الجدول
            </button>
            {hasPerm?.("toll.invoice") && (
              <button
                className="hmi-btn hmi-btn-neutral"
                title="تسجيل دفعة من العميل على حسابه دون ربطها بفاتورة محددة"
                onClick={() => setPayOpen("ACCOUNT")}
              >
                تحصيل على حساب عميل تصنيع
              </button>
            )}
            <button
              onClick={exportExcel}
              className="hmi-btn hmi-btn-neutral py-1 px-2 text-[11px]"
              title="تنزيل الجدول كملف Excel — نفس الفلاتر المعروضة حالياً"
            >
              <Download className="w-3 h-3" /> تصدير إكسل
            </button>
            {canManage && (
              <button
                onClick={() => {
                  const plant = !!hasPerm?.("sales.manage");
                  resetForm();
                  setFCustomerType(plant ? "PLANT" : "TOLL");
                  setFDocType(plant ? "SALES" : "TOLL_FEE");
                  setFPayMode("CASH");
                  setFormOpen(true);
                }}
                className="hmi-btn hmi-btn-start py-1 px-2.5 text-[11px]"
                title="إنشاء فاتورة جديدة للعميل — يفتح نموذج الإصدار الموحد"
              >
                <Plus className="w-3.5 h-3.5" /> فاتورة جديدة
              </button>
            )}
          </div>
        </div>
            </>
          }
        />
      </div>

      {/* ---------- الجدول الواحد ---------- */}
      <div className="scada-panel overflow-hidden">
        <div className="scada-panel-header">
          <span>جدول الفواتير — كل المستندات</span>
          <span className="text-[10.5px] text-slate-400">
            {summary ? `${summary.count} مستند · ${summary.open_count} غير مسدّد` : ""}
          </span>
        </div>
        <div className="overflow-auto max-h-[58vh]">
          <table className="ui-table w-full">
            <thead className="sticky top-0 z-10">
              <tr>
                <th>المستند</th>
                <th>النوع</th>
                <th>العميل</th>
                <th>نوع العميل</th>
                <th>التاريخ</th>
                <th title={TERM_TIP["الإجمالي"]}>الإجمالي</th>
                <th title={TERM_TIP["المدفوع"]}>المدفوع</th>
                <th title={TERM_TIP["المتبقي"]}>المتبقي</th>
                <th>الحالة</th>
                <th>إجراءات</th>
              </tr>
            </thead>
            <tbody>
              {loading ? (
                <tr>
                  <td colSpan={10} className="text-center py-6 text-slate-500">
                    جارٍ التحميل…
                  </td>
                </tr>
              ) : rows.length === 0 ? (
                <tr>
                  <td colSpan={10} className="text-center py-6 text-slate-500">
                    لا مستندات بهذه الفلاتر — وسّع الفترة أو أزل فلتراً
                  </td>
                </tr>
              ) : (
                rows.slice(page * 100, (page + 1) * 100).map((r) => {
                  const Icon = DOC_ICON[r.doc_type] || Banknote;
                  return (
                    <tr
                      key={`${r.doc_type}-${r.id}`}
                      className={`cursor-pointer hover:bg-sky-500/10 ${r.pay_status === "CANCELLED" ? "opacity-50" : ""}`}
                      onClick={() => setDrawer(r)}
                    >
                      <td className="font-mono text-[11px] text-amber-400">{r.number}</td>
                      <td>
                        <span className="inline-flex items-center gap-1">
                          <Icon className="w-3.5 h-3.5 text-slate-400" /> {r.doc_type_ar}
                        </span>
                      </td>
                      <td className="font-bold">{r.customer_name}</td>
                      <td className="text-[10.5px] text-slate-400">
                        {r.customer_type === "TOLL" ? "تصنيع لدى الغير" : "عميل مصنع"}
                      </td>
                      <td className="font-mono text-[10.5px]">{r.date}</td>
                      <td className={`font-mono ${r.is_return ? "text-amber-300" : ""}`}>
                        {fmt(r.signed_total)}
                      </td>
                      <td className="font-mono text-emerald-300">{fmt(r.paid)}</td>
                      <td className={`font-mono ${r.remaining > 0 ? "text-rose-300" : "text-slate-500"}`}>
                        {fmt(r.remaining)}
                      </td>
                      <td>
                        <span
                          className={`px-1.5 py-0.5 rounded text-[10px] font-bold ${STATUS_CLS[r.pay_status] || ""}`}
                          title={STATUS_TIP[r.pay_status] || "حالة الدفع"}
                        >
                          {r.pay_status_ar}
                          {r.overdue ? " • متأخرة" : ""}
                        </span>
                      </td>
                      <td onClick={(e) => e.stopPropagation()}>
                        <div className="flex items-center gap-1">
                          <button
                            className="hmi-btn hmi-btn-neutral py-0.5 px-1.5 text-[10px]"
                            title="طباعة الفاتورة — تفتح المستند للطباعة أو المعاينة"
                            onClick={() => openPrint(r)}
                          >
                            <Printer className="w-3 h-3" />
                          </button>
                          {r.can_pay &&
                            hasPerm?.(r.doc_type === "SALES" ? "sales.manage" : "toll.invoice") && (
                              <button
                                className="hmi-btn hmi-btn-neutral py-0.5 px-1.5 text-[10px]"
                                title="تسجيل دفعة من العميل — يقبل دفعة كاملة أو جزئية"
                                onClick={() => {
                                  setPayOpen(r);
                                }}
                              >
                                <Banknote className="w-3 h-3" />
                              </button>
                            )}
                          <button
                            className="hmi-btn hmi-btn-neutral py-0.5 px-1.5 text-[10px]"
                            title="تفاصيل"
                            onClick={() => setDrawer(r)}
                          >
                            <ChevronLeft className="w-3 h-3" />
                          </button>
                        </div>
                      </td>
                    </tr>
                  );
                })
              )}
            </tbody>
            <TableTotalsRow<Row>
              rows={rows}
              label={`الإجمالي — ${rows.length.toLocaleString(numLocale())} سجل`}
              cells={[
                null,
                null,
                null,
                null,
                null,
                { sum: "signed_total", format: fmt },
                { sum: "paid", format: fmt },
                { sum: "remaining", format: fmt },
                null,
              ]}
              trailing={1}
            />
          </table>
        </div>
        {rows.length > 100 && (
          <div className="flex gap-2 items-center p-2">
            <button className="hmi-btn hmi-btn-neutral" disabled={!page} onClick={() => setPage(page - 1)}>
              السابق
            </button>
            <span>
              صفحة {page + 1} من {Math.ceil(rows.length / 100)}
            </span>
            <button
              className="hmi-btn hmi-btn-neutral"
              disabled={(page + 1) * 100 >= rows.length}
              onClick={() => setPage(page + 1)}
            >
              التالي
            </button>
          </div>
        )}

        {summary && (
          <div className="flex flex-wrap items-center gap-3 px-2 py-1.5 border-t border-slate-700/50 text-[11px]">
            <span className="text-slate-400">مجاميع الفلتر الحالي:</span>
            <span>
              مفوتر <b className="font-mono text-sky-300">{fmt(summary.invoiced)}</b>
            </span>
            <span>
              مرتجعات <b className="font-mono text-amber-300">{fmt(summary.returns)}</b>
            </span>
            <span>
              صافي <b className="font-mono text-sky-300">{fmt(summary.net)}</b>
            </span>
            <span>
              محصَّل <b className="font-mono text-emerald-300">{fmt(summary.paid)}</b>
            </span>
            <span>
              مستحق <b className="font-mono text-rose-300">{fmt(summary.outstanding)}</b>
            </span>
            <span>
              متأخر <b className="font-mono text-rose-400">{fmt(summary.overdue)}</b>
            </span>
          </div>
        )}
      </div>

      {/* ---------- درج المستند ---------- */}
      {drawer && (
        <div className="fixed inset-0 z-[70] bg-black/60" onClick={() => setDrawer(null)}>
          <div
            className="absolute left-0 top-0 h-full w-full max-w-md bg-[#0B1B2B] border-r border-sky-500/30 p-3 overflow-y-auto space-y-3"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="flex items-start justify-between">
              <div>
                <div className="font-extrabold text-sm">{drawer.doc_type_ar}</div>
                <div className="font-mono text-amber-400 text-xs">{drawer.number}</div>
              </div>
              <button onClick={() => setDrawer(null)} className="hmi-btn hmi-btn-neutral p-1">
                <X className="w-3.5 h-3.5" />
              </button>
            </div>

            <div className="grid grid-cols-2 gap-2 text-[11.5px]">
              {[
                ["العميل", drawer.customer_name],
                ["نوع العميل", drawer.customer_type === "TOLL" ? "تصنيع لدى الغير" : "عميل مصنع"],
                ["التاريخ", drawer.date],
                ["الاستحقاق", drawer.due_date || "—"],
                ["الإجمالي", fmt(drawer.total)],
                ["المدفوع", fmt(drawer.paid)],
                ["المتبقي", fmt(drawer.remaining)],
                ["الحالة", drawer.pay_status_ar + (drawer.overdue ? " • متأخرة" : "")],
              ].map(([k, v]) => (
                <div key={k} className="rounded border border-slate-700/50 p-1.5" title={TERM_TIP[k] || undefined}>
                  <div className="text-[10px] text-slate-500">{k}</div>
                  <div className="font-bold">{v}</div>
                </div>
              ))}
            </div>

            <div className="flex flex-wrap items-center gap-1.5">
              <button
                onClick={() => openPrint(drawer)}
                className="hmi-btn hmi-btn-neutral py-1 px-2 text-[11px]"
                title="طباعة الفاتورة"
              >
                <Printer className="w-3 h-3" /> طباعة
              </button>
              {drawer.can_pay && hasPerm?.(drawer.doc_type === "SALES" ? "sales.manage" : "toll.invoice") && (
                <button
                  onClick={() => {
                    setPayOpen(drawer);
                  }}
                  className="hmi-btn hmi-btn-start py-1 px-2 text-[11px]"
                  title="تسجيل دفعة من العميل على هذه الفاتورة"
                >
                  <Banknote className="w-3 h-3" /> تحصيل
                </button>
              )}
              {drawer.can_cancel && hasPerm?.("sales.manage") && (
                <button
                  onClick={() => cancelDoc(drawer)}
                  className="hmi-btn hmi-btn-stop py-1 px-2 text-[11px]"
                  title="إلغاء الفاتورة بقيد عكسي — لا يُحذف المستند ويبقى في السجل"
                >
                  <Trash2 className="w-3 h-3" /> إلغاء بقيد عكسي
                </button>
              )}
              {onOpenParty && drawer.customer_id && (
                <button
                  onClick={() => {
                    onOpenParty(drawer.customer_id);
                    setDrawer(null);
                  }}
                  className="hmi-btn hmi-btn-neutral py-1 px-2 text-[11px]"
                >
                  <Wallet className="w-3 h-3" /> حساب العميل
                </button>
              )}
            </div>
            <div className="text-[10.5px] text-slate-500">
              الإلغاء لا يحذف: يُسجَّل قيد عكسي كامل باسمك وبالسبب، ويبقى المستند للتتبّع.
            </div>
          </div>
        </div>
      )}

      {/* ---------- تحصيل ---------- */}
      {payOpen && (
        <CollectionDialog
          invoice={payOpen === "ACCOUNT" ? null : payOpen}
          customers={customers.filter((c) => c.customer_type === "TOLL")}
          close={() => setPayOpen(null)}
          saved={() => {
            setPayOpen(null);
            setDrawer(null);
            notify("سُجّل التحصيل", "success");
            void load();
          }}
        />
      )}

      {/* ---------- النموذج الواحد ---------- */}
      {formOpen && (
        <div
          className="fixed inset-0 z-[85] bg-black/70 flex items-start justify-center p-2 sm:p-4 overflow-y-auto"
          onClick={() => setFormOpen(false)}
        >
          <div
            className="scada-panel w-full max-w-3xl p-3 space-y-2.5 my-4"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="flex items-center justify-between">
              <div className="font-extrabold text-sm">إصدار مستند — نموذج واحد</div>
              <button onClick={() => setFormOpen(false)} className="hmi-btn hmi-btn-neutral p-1">
                <X className="w-3.5 h-3.5" />
              </button>
            </div>

            <div className="grid grid-cols-2 md:grid-cols-4 gap-2">
              <label className="form-field">
                <span className="form-label">نوع العميل</span>
                <select
                  className="field-input"
                  value={fCustomerType}
                  onChange={(e) => {
                    setFCustomerType(e.target.value as "PLANT" | "TOLL");
                    setFCustomerId("");
                    setFDocType(e.target.value === "TOLL" ? "TOLL_FEE" : "SALES");
                  }}
                >
                  {hasPerm?.("sales.manage") && <option value="PLANT">عميل مصنع</option>}
                  {hasPerm?.("toll.invoice") && <option value="TOLL">تصنيع لدى الغير</option>}
                </select>
              </label>

              <label className="form-field">
                <span className="form-label">نوع المستند</span>
                <select
                  className="field-input"
                  value={fDocType}
                  onChange={(e) => setFDocType(e.target.value)}
                >
                  {fCustomerType === "PLANT" ? (
                    <>
                      <option value="SALES">فاتورة مبيعات</option>
                      <option value="RETURN">فاتورة مرتجع</option>
                    </>
                  ) : (
                    <>
                      <option value="TOLL_FEE">فاتورة أجرة تصنيع</option>
                      <option value="TOLL_MATERIAL">فاتورة خامات تصنيع</option>
                    </>
                  )}
                </select>
              </label>

              <label className="form-field" title="كاش: مدفوعة بالكامل فوراً · جزئي: دفعة الآن والباقي آجل · آجل: تُدفع لاحقاً (دين على العميل)">
                <span className="form-label">نوع الدفع</span>
                <select
                  className="field-input"
                  value={fPayMode}
                  onChange={(e) => setFPayMode(e.target.value)}
                  disabled={fDocType === "RETURN"}
                >
                  <option value="CASH">كاش (مدفوعة بالكامل)</option>
                  <option value="PARTIAL">جزئي</option>
                  <option value="CREDIT">آجل</option>
                </select>
              </label>

              <label className="form-field">
                <span className="form-label">العميل</span>
                <select
                  className="field-input"
                  value={fCustomerId}
                  onChange={(e) => setFCustomerId(e.target.value)}
                >
                  <option value="">— اختر —</option>
                  {formCustomers.map((c) => (
                    <option key={c.id} value={c.id}>
                      {c.name}
                    </option>
                  ))}
                </select>
              </label>

              <label className="form-field">
                <span className="form-label">التاريخ</span>
                <input
                  type="date"
                  className="field-input"
                  value={fDate}
                  onChange={(e) => setFDate(e.target.value)}
                />
              </label>

              {fDocType === "SALES" && (
                <label className="form-field">
                  <span className="form-label">الاستحقاق</span>
                  <input
                    type="date"
                    className="field-input"
                    value={fDue}
                    onChange={(e) => setFDue(e.target.value)}
                  />
                </label>
              )}

              {fDocType !== "RETURN" && (
                <label className="form-field">
                  <span className="form-label">ضريبة % (فارغ = الافتراضي)</span>
                  <input
                    className="field-input"
                    value={fTax}
                    onChange={(e) => setFTax(e.target.value)}
                    placeholder="14"
                  />
                </label>
              )}

              {fPayMode !== "CREDIT" && fDocType !== "RETURN" && (
                <label className="form-field">
                  <span className="form-label" title="نقدي: من الخزينة · بنك: تحويل/إيداع · شيك: يُحصَّل لاحقاً">
                    طريقة التحصيل
                  </span>
                  <select className="field-input" value={method} onChange={(e) => setMethod(e.target.value)}>
                    <option value="CASH">نقدي</option>
                    <option value="BANK">بنك</option>
                    <option value="CHEQUE">شيك</option>
                  </select>
                </label>
              )}
              {fPayMode === "PARTIAL" && fDocType !== "RETURN" && (
                <label className="form-field">
                  <span className="form-label" title="المبلغ الذي يدفعه العميل الآن — الباقي يصبح آجلاً">
                    المدفوع الآن
                  </span>
                  <input
                    className="field-input"
                    value={fPaidNow}
                    onChange={(e) => setFPaidNow(e.target.value)}
                  />
                </label>
              )}
            </div>

            {/* ---- حقول خاصة بنوع المستند ---- */}
            {fCustomerId && fDocType !== "TOLL_MATERIAL" && (
              <label className="form-field">
                <span className="form-label">
                  {fDocType === "RETURN" ? "فاتورة البيع الأصلية" : "من أمر تشغيل"}
                </span>
                <select
                  className="field-input"
                  value={sourceId}
                  onChange={(e) => {
                    const id = e.target.value;
                    setSourceId(id);
                    setLines([emptyLine()]);
                    if (fDocType === "TOLL_FEE" && id) {
                      const order = sourceOptions.find((o) => String(o.id) === id);
                      setFFeePerKg(String(order.fee_per_kg || ""));
                      setLines([{ ...emptyLine(), qty_kg: String(order.qty_produced_kg || "") }]);
                    }
                  }}
                >
                  <option value="">إدخال يدوي</option>
                  {sourceOptions
                    .filter((o) => o.status !== "CANCELLED" && o.pay_status !== "CANCELLED")
                    .map((o) => (
                      <option key={o.work_order_id ?? o.id} value={o.work_order_id ?? o.id}>
                        {o.order_number || o.number}
                      </option>
                    ))}
                </select>
              </label>
            )}
            {fDocType === "TOLL_MATERIAL" && (
              <div className="grid grid-cols-2 md:grid-cols-3 gap-2 scada-panel p-2">
                <label className="form-field">
                  <span className="form-label">الخامة</span>
                  <select
                    className="field-input"
                    value={fMaterialId}
                    onChange={(e) => setFMaterialId(e.target.value)}
                  >
                    <option value="">كل خامات العميل غير المفوترة</option>
                    {materialOptions.map((m) => (
                      <option key={m.id} value={m.id}>
                        {m.code} · {m.name}
                      </option>
                    ))}
                  </select>
                </label>
                <label className="form-field">
                  <span className="form-label">من تاريخ السحب</span>
                  <input
                    type="date"
                    className="field-input"
                    value={fPeriodFrom}
                    onChange={(e) => setFPeriodFrom(e.target.value)}
                  />
                </label>
                <label className="form-field">
                  <span className="form-label">إلى تاريخ</span>
                  <input
                    type="date"
                    className="field-input"
                    value={fPeriodTo}
                    onChange={(e) => setFPeriodTo(e.target.value)}
                  />
                </label>
                <div className="md:col-span-3 text-[10.5px] text-slate-500">
                  تُجمَّع كل السحوبات غير المفوترة للخامات المختارة في الفترة في فاتورة واحدة.
                </div>
              </div>
            )}

            {fDocType === "RETURN" && (
              <label className="flex items-center gap-2 text-[11.5px]">
                <input type="checkbox" checked={fRestock} onChange={(e) => setFRestock(e.target.checked)} />
                إرجاع الكمية إلى مخزن المنتج التام
              </label>
            )}

            {/* ---- السطور ---- */}
            {(fDocType === "SALES" || fDocType === "RETURN" || fDocType === "TOLL_FEE") && (
              <div className="scada-panel p-2 space-y-1.5">
                <div className="flex items-center justify-between">
                  <span className="font-bold text-[11.5px]">
                    {fDocType === "TOLL_FEE" ? "الكمية والأجرة" : "بنود المستند"}
                  </span>
                  {fDocType !== "TOLL_FEE" && (
                    <button
                      onClick={() => setLines((l) => [...l, emptyLine()])}
                      className="hmi-btn hmi-btn-neutral py-0.5 px-2 text-[10.5px]"
                    >
                      <Plus className="w-3 h-3" /> بند
                    </button>
                  )}
                </div>

                {fDocType === "TOLL_FEE" ? (
                  <div className="grid grid-cols-2 gap-2">
                    <label className="form-field">
                      <span className="form-label">الكمية (كجم)</span>
                      <input
                        className="field-input"
                        value={lines[0]?.qty_kg || ""}
                        onChange={(e) => setLines([{ ...emptyLine(), qty_kg: e.target.value }])}
                      />
                    </label>
                    <label className="form-field">
                      <span className="form-label">أجرة الكيلو</span>
                      <input
                        className="field-input"
                        value={fFeePerKg}
                        onChange={(e) => setFFeePerKg(e.target.value)}
                      />
                    </label>
                  </div>
                ) : (
                  <table className="ui-table w-full">
                    <thead>
                      <tr>
                        <th>البيان</th>
                        <th>الكمية كجم</th>
                        <th>سعر الكيلو</th>
                        <th>خصم</th>
                        <th></th>
                      </tr>
                    </thead>
                    <tbody>
                      {lines.map((l, idx) => (
                        <tr key={idx}>
                          <td>
                            {fDocType === "SALES" && sourceOrder ? (
                              <select
                                aria-label="باتشة أمر التشغيل"
                                className="field-input"
                                value={l.finished_product_id || ""}
                                onChange={(e) => {
                                  const lot = sourceOrder.lots.find(
                                    (b: any) => String(b.finished_product_id) === e.target.value,
                                  );
                                  setLines((prev) =>
                                    prev.map((x, i) =>
                                      i === idx
                                        ? lot
                                          ? {
                                              ...x,
                                              finished_product_id: lot.finished_product_id,
                                              description: `${sourceOrder.order_number} · ${lot.batch_number}`,
                                              qty_kg: String(lot.available_kg),
                                            }
                                          : emptyLine()
                                        : x,
                                    ),
                                  );
                                }}
                              >
                                <option value="">— اختر الباتشة —</option>
                                {sourceOrder.lots
                                  .filter((b: any) => b.available_kg > 0)
                                  .map((b: any) => (
                                    <option key={b.finished_product_id} value={b.finished_product_id}>
                                      {b.batch_number} · {b.available_kg} كجم
                                    </option>
                                  ))}
                              </select>
                            ) : (
                              <input
                                className="field-input py-0.5"
                                value={l.description}
                                placeholder="منتج / وصف"
                                onChange={(e) =>
                                  setLines((prev) =>
                                    prev.map((x, i) =>
                                      i === idx ? { ...x, description: e.target.value } : x,
                                    ),
                                  )
                                }
                              />
                            )}
                          </td>
                          <td>
                            <div className="flex items-center gap-1">
                              <input
                                className="field-input py-0.5 w-[68px]"
                                value={l.qty_kg}
                                onChange={(e) =>
                                  setLines((prev) =>
                                    prev.map((x, i) => (i === idx ? { ...x, qty_kg: e.target.value } : x)),
                                  )
                                }
                              />
                              {/* الوحدة تخص السطر: 12 قطعة فلتر ليست 12 كجم */}
                              <select
                                className="field-input py-0.5 w-[62px] text-[10.5px]"
                                value={l.unit || "KG"}
                                onChange={(e) =>
                                  setLines((prev) =>
                                    prev.map((x, i) => (i === idx ? { ...x, unit: e.target.value } : x)),
                                  )
                                }
                              >
                                {UNIT_OPTIONS.map((o) => (
                                  <option key={o.value} value={o.value}>
                                    {o.label}
                                  </option>
                                ))}
                              </select>
                            </div>
                          </td>
                          <td>
                            <input
                              className="field-input py-0.5 w-[90px]"
                              value={l.unit_price}
                              onChange={(e) =>
                                setLines((prev) =>
                                  prev.map((x, i) => (i === idx ? { ...x, unit_price: e.target.value } : x)),
                                )
                              }
                            />
                          </td>
                          <td>
                            <input
                              className="field-input py-0.5 w-[80px]"
                              value={l.discount}
                              onChange={(e) =>
                                setLines((prev) =>
                                  prev.map((x, i) => (i === idx ? { ...x, discount: e.target.value } : x)),
                                )
                              }
                            />
                          </td>
                          <td>
                            <button
                              onClick={() =>
                                setLines((prev) =>
                                  prev.length === 1 ? [emptyLine()] : prev.filter((_, i) => i !== idx),
                                )
                              }
                              className="hmi-btn hmi-btn-neutral py-0.5 px-1.5"
                            >
                              <Trash2 className="w-3 h-3" />
                            </button>
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                )}
              </div>
            )}

            <label className="form-field">
              <span className="form-label">ملاحظات</span>
              <input className="field-input" value={fNote} onChange={(e) => setFNote(e.target.value)} />
            </label>

            <div className="flex items-center justify-between border-t border-slate-700/50 pt-2">
              <div className="text-[11.5px]">
                <span className="text-slate-400" title="إجمالي قيمة الفاتورة قبل الضريبة">
                  الإجمالي المتوقع:{" "}
                </span>
                <b className="font-mono text-sky-300">
                  {previewTotal === null ? "بحسب السحوبات غير المفوترة" : fmt(previewTotal)}
                </b>
                {previewTotal !== null && fPayMode === "PARTIAL" && fDocType !== "RETURN" && (
                  <span className="text-slate-400">
                    {" "}
                    · متبقٍ{" "}
                    <b className="font-mono text-rose-300">
                      {fmt(Math.max(0, previewTotal - (Number(fPaidNow) || 0)))}
                    </b>
                  </span>
                )}
              </div>
              <div className="flex items-center gap-1.5">
                <button onClick={() => setFormOpen(false)} className="hmi-btn hmi-btn-neutral py-1 px-3">
                  تراجع
                </button>
                <button onClick={submitForm} disabled={busy} className="hmi-btn hmi-btn-start py-1 px-3">
                  إصدار
                </button>
              </div>
            </div>
          </div>
        </div>
      )}
    </div>
  );
};
