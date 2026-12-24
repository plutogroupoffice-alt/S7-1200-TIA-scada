import React, { useEffect, useMemo, useState } from "react";
import { useLiveRefresh } from "../useLiveRefresh";
import {
  BadgeCheck,
  Banknote,
  Briefcase,
  Calculator,
  CalendarDays,
  Layers,
  PiggyBank,
  Plus,
  Receipt,
  RefreshCw,
  Trash2,
  TrendingDown,
  TrendingUp,
  Undo2,
  Users,
  Wallet,
 Wrench,
} from "lucide-react";
import { apiDelete, apiGet, apiPost, apiPut } from "../api";
import { numLocale } from "../format";
import { HelpButton } from "./TodayView";
import { TableTotalsRow } from "./TableTotals";

interface Props {
  notify: (msg: string, kind?: "success" | "error" | "info") => void;
  confirmCmd?: (title: string, desc: string, fn: () => Promise<void>) => void;
  hasPerm?: (code: string) => boolean;
}

interface CategoryRow {
  id: number;
  code: string;
  name_ar: string;
  kind: string;
  account_code: string;
  is_system: boolean;
  is_derived: boolean;
  is_active: boolean;
}

interface ExpenseRow {
  id: number;
  expense_number: string;
  expense_date: string;
  category_name: string;
  kind: string;
  amount: number;
  tax_amount: number;
  deduction_amount: number;
  total: number;
  net_payment: number;
  payment_method: string;
  payment_method_ar: string;
  beneficiary: string | null;
  period_month: string | null;
  reference: string | null;
  description: string | null;
  status: string;
  created_by: string;
}

interface EmployeeRow {
  id: number;
  code: string;
  name_ar: string;
  job_title: string | null;
  department: string | null;
  basic_salary: number;
  allowances: number;
  insurance_deduction: number;
  gross_salary: number;
  net_salary: number;
  is_active: boolean;
}

interface PayrollRow {
  employee_id: number;
  name: string;
  job_title: string | null;
  basic: number;
  allowances: number;
  gross: number;
  net: number;
  insurance: number;
  paid: boolean;
  expense_number: string | null;
}

interface Summary {
  date_from: string;
  date_to: string;
  revenue: number;
  cogs: number;
  gross_profit: number;
  expenses_total: number;
  net_profit: number;
  expense_ratio_pct: number;
  by_category: Array<{
    category_id: number;
    code: string;
    name_ar: string;
    kind: string;
    account_code: string;
    total: number;
    count: number;
    share_pct: number;
    derived?: boolean;
  }>;
  salaries_total: number;
  external_maintenance_total: number;
  spare_parts_total: number;
  spare_parts_count: number;
  manual_expenses_count: number;
  note_ar: string;
}

const money = (v: number | null | undefined) =>
  (Number(v) || 0).toLocaleString(numLocale(), { minimumFractionDigits: 2, maximumFractionDigits: 2 });

const KIND_TONE: Record<string, string> = {
  SALARY: "var(--brand)",
  MAINTENANCE: "var(--warn)",
  SPARE_PARTS: "var(--info)",
  UTILITY: "var(--accent-text)",
  TRANSPORT: "var(--info)",
  RENT: "var(--warn)",
  ADMIN: "var(--text-muted)",
  SALES: "var(--ok)",
  GOV: "var(--err)",
  OTHER: "var(--text-muted)",
};

const currentMonth = () => new Date().toISOString().slice(0, 7);
const monthBounds = (m: string) => {
  const [y, mm] = m.split("-").map(Number);
  const last = new Date(y, mm, 0).getDate();
  return { from: `${m}-01`, to: `${m}-${String(last).padStart(2, "0")}` };
};

export const ExpensesView: React.FC<Props> = ({ notify, confirmCmd, hasPerm }) => {
  const canManage = hasPerm ? hasPerm("expense.manage") : false;

  const [tab, setTab] = useState<"overview" | "expenses" | "payroll" | "spare">("overview");
  // الشهر المختار «فلتر» وحيد في هذه الشاشة — يُحفظ ليفتح المستخدم على نفس الفترة
  const [month, setMonth] = useState<string>(() => {
    try {
      return localStorage.getItem("pluto.expenses.month") || currentMonth();
    } catch {
      return currentMonth();
    }
  });
  useEffect(() => {
    try {
      localStorage.setItem("pluto.expenses.month", month);
    } catch {
      /* تجاهل */
    }
  }, [month]);
  const shiftMonth = (delta: number) => {
    const [y, m] = month.split("-").map(Number);
    const d = new Date(y, (m || 1) - 1 + delta, 1);
    setMonth(`${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}`);
  };
  const [summary, setSummary] = useState<Summary | null>(null);
  const [categories, setCategories] = useState<CategoryRow[]>([]);
  const [expenses, setExpenses] = useState<ExpenseRow[]>([]);
  const [employees, setEmployees] = useState<EmployeeRow[]>([]);
  const [payroll, setPayroll] = useState<any>(null);
  const [spare, setSpare] = useState<any>(null);
  const [busy, setBusy] = useState(false);

  // نموذج مصروف جديد
  const [catId, setCatId] = useState<string>("");
  const [amount, setAmount] = useState("");
  const [tax, setTax] = useState("");
  const [deduction, setDeduction] = useState("");
  const [method, setMethod] = useState<"CASH" | "BANK" | "ACCRUAL">("CASH");
  const [beneficiary, setBeneficiary] = useState("");
  const [expDate, setExpDate] = useState<string>(new Date().toISOString().slice(0, 10));
  const [periodMonth, setPeriodMonth] = useState<string>("");
  const [reference, setReference] = useState("");
  const [desc, setDesc] = useState("");

  // نموذج موظف
  const [empName, setEmpName] = useState("");
  const [empJob, setEmpJob] = useState("");
  const [empBasic, setEmpBasic] = useState("");
  const [empAllow, setEmpAllow] = useState("");
  const [empIns, setEmpIns] = useState("");
  const [editEmp, setEditEmp] = useState<EmployeeRow | null>(null);

  // إلغاء مصروف
  const [cancelTarget, setCancelTarget] = useState<ExpenseRow | null>(null);
  const [cancelReason, setCancelReason] = useState("");

  const bounds = useMemo(() => monthBounds(month), [month]);

  const selectableCats = categories.filter((c) => c.is_active && !c.is_derived);

  const loadAll = async () => {
    try {
      const [sum, cats, exps, emps, pay, sp] = await Promise.all([
        apiGet<Summary>(`/api/expenses/summary?date_from=${bounds.from}&date_to=${bounds.to}`).catch(() => null),
        apiGet<CategoryRow[]>("/api/expenses/categories").catch(() => []),
        apiGet<ExpenseRow[]>(`/api/expenses?date_from=${bounds.from}&date_to=${bounds.to}`).catch(() => []),
        apiGet<EmployeeRow[]>("/api/employees").catch(() => []),
        apiGet<any>(`/api/payroll/status?period_month=${month}`).catch(() => null),
        apiGet<any>(`/api/expenses/spare-parts?date_from=${bounds.from}&date_to=${bounds.to}`).catch(() => null),
      ]);
      setSummary(sum);
      setCategories(cats);
      setExpenses(exps);
      setEmployees(emps);
      setPayroll(pay);
      setSpare(sp);
      if (!catId && cats.length) {
        const first = cats.find((c) => c.code === "EXTERNAL_MAINTENANCE") || cats.find((c) => !c.is_derived);
        if (first) setCatId(String(first.id));
      }
    } catch (e: any) {
      notify(e.message, "error");
    }
  };

  useEffect(() => {
    loadAll();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [month]);

  // تحديث لحظي لكل الأجهزة: أي عملية في «المصروفات» تظهر هنا بلا Refresh
  useLiveRefresh(() => { void loadAll(); }, ["/api/expenses", "/api/treasury"]);

  const submitExpense = async () => {
    if (!catId) return notify("اختر تصنيف المصروف", "error");
    if (!amount || Number(amount) <= 0) return notify("اكتب قيمة المصروف", "error");
    setBusy(true);
    try {
      const res = await apiPost<any>("/api/expenses", {
        category_id: Number(catId),
        amount: Number(amount),
        tax_amount: Number(tax || 0),
        deduction_amount: Number(deduction || 0),
        expense_date: expDate,
        payment_method: method,
        beneficiary: beneficiary || undefined,
        period_month: periodMonth || undefined,
        reference: reference || undefined,
        description: desc || undefined,
      });
      notify(`تم تسجيل المصروف ${res.expense_number} — خُصم من أرباح الفترة فوراً`, "success");
      setAmount("");
      setTax("");
      setDeduction("");
      setBeneficiary("");
      setReference("");
      setDesc("");
      loadAll();
    } catch (e: any) {
      notify(e.message, "error");
    } finally {
      setBusy(false);
    }
  };

  const doCancel = async () => {
    if (!cancelTarget) return;
    if (cancelReason.trim().length < 3) return notify("اكتب سبب الإلغاء", "error");
    setBusy(true);
    try {
      const res = await apiPost<any>(`/api/expenses/${cancelTarget.id}/cancel`, { reason: cancelReason.trim() });
      notify(res.message_ar || "تم الإلغاء بقيد عكسي", "success");
      setCancelTarget(null);
      setCancelReason("");
      loadAll();
    } catch (e: any) {
      notify(e.message, "error");
    } finally {
      setBusy(false);
    }
  };

  const submitEmployee = async () => {
    if (empName.trim().length < 2) return notify("اكتب اسم الموظف", "error");
    setBusy(true);
    try {
      const body = {
        name_ar: empName.trim(),
        job_title: empJob || undefined,
        basic_salary: Number(empBasic || 0),
        allowances: Number(empAllow || 0),
        insurance_deduction: Number(empIns || 0),
        is_active: true,
      };
      if (editEmp) {
        await apiPut(`/api/employees/${editEmp.id}`, body);
        notify("تم تحديث بيانات الموظف", "success");
      } else {
        const res = await apiPost<any>("/api/employees", body);
        notify(`تم إضافة الموظف ${res.code}`, "success");
      }
      setEmpName("");
      setEmpJob("");
      setEmpBasic("");
      setEmpAllow("");
      setEmpIns("");
      setEditEmp(null);
      loadAll();
    } catch (e: any) {
      notify(e.message, "error");
    } finally {
      setBusy(false);
    }
  };

  const runPayroll = async () => {
    const doIt = async () => {
      setBusy(true);
      try {
        const res = await apiPost<any>("/api/payroll/run", { period_month: month, payment_method: "BANK" });
        notify(res.message_ar, "success");
        loadAll();
      } catch (e: any) {
        notify(e.message, "error");
      } finally {
        setBusy(false);
      }
    };
    if (confirmCmd) {
      confirmCmd(
        `تشغيل مسير رواتب ${month}`,
        "سيتم إنشاء مستند مصروف لكل موظف مفعّل (إجمالي الراتب مصروفاً، والتأمينات التزاماً، والصافي على البنك). الموظف المسجَّل راتبه مسبقاً لن يُكرَّر.",
        doIt,
      );
    } else {
      await doIt();
    }
  };

  const reconcileSpare = async () => {
    setBusy(true);
    try {
      const res = await apiPost<any>("/api/expenses/spare-parts/reconcile");
      notify(res.message_ar, "success");
      loadAll();
    } catch (e: any) {
      notify(e.message, "error");
    } finally {
      setBusy(false);
    }
  };

  const toggleEmployee = async (emp: EmployeeRow) => {
    setBusy(true);
    try {
      await apiPut(`/api/employees/${emp.id}`, {
        name_ar: emp.name_ar,
        job_title: emp.job_title || undefined,
        basic_salary: emp.basic_salary,
        allowances: emp.allowances,
        insurance_deduction: emp.insurance_deduction,
        is_active: !emp.is_active,
      });
      notify(emp.is_active ? "تم تعطيل الموظف" : "تم تفعيل الموظف", "success");
      loadAll();
    } catch (e: any) {
      notify(e.message, "error");
    } finally {
      setBusy(false);
    }
  };

  const netProfit = summary?.net_profit ?? 0;
  const kpis = [
    { lbl: "إيرادات الفترة", val: summary?.revenue ?? 0, icon: TrendingUp, tone: "var(--ok)", tip: "إجمالي مبيعات الشهر قبل أي خصم" },
    { lbl: "تكلفة المبيعات", val: summary?.cogs ?? 0, icon: Layers, tone: "var(--info)", tip: "خامات وإنتاج استُهلك في المبيعات" },
    { lbl: "إجمالي المصروفات", val: summary?.expenses_total ?? 0, icon: Receipt, tone: "var(--warn)", tip: "كل المصروفات المُرحَّلة في الدفتر خلال الشهر" },
    {
      lbl: "صافي الربح",
      val: netProfit,
      icon: netProfit >= 0 ? PiggyBank : TrendingDown,
      tone: netProfit >= 0 ? "var(--ok)" : "var(--err)",
      tip: "الإيرادات ناقص تكلفة المبيعات وكل المصروفات",
    },
  ];

  const tabs = [
    { k: "overview" as const, label: "الأرباح والمصروفات", icon: Calculator },
    { k: "expenses" as const, label: "تسجيل المصروفات", icon: Receipt },
    { k: "payroll" as const, label: "الرواتب والموظفون", icon: Users },
    { k: "spare" as const, label: "قطع الغيار المستهلكة", icon: Wrench },
  ];

  // شرح «ماذا أفعل هنا؟» يتغير حسب التبويب المفتوح — للمحاسب المبتدئ
  const helpByTab: Record<typeof tab, string> = {
    overview: "هنا ترى ربح وخسارة الشهر: اختر الشهر أولاً، ثم اقرأ الشريط العلوي (إيرادات · تكلفة · مصروفات · صافي ربح)، وافتح «أين ذهبت إيرادات الشهر؟» لتعرف أكبر بنود الصرف. اضغط أي رقم للتفاصيل.",
    expenses: "خطوات تسجيل مصروف: 1) اختر التصنيف ← 2) اكتب القيمة وطريقة السداد (نقدي من الخزينة / تحويل بنكي / مستحق) ← 3) اضغط «تسجيل المصروف وخصمه من الأرباح». الإلغاء لا يحذف: يُسجَّل قيد عكسي ويُطلب سبب.",
    payroll: "خطوات الرواتب: 1) أضف الموظف وراتبه الأساسي والبدلات والتأمينات ← 2) اضغط «تشغيل مسير الشهر» لإنشاء مستند مصروف لكل موظف ← 3) راقب عمود الحالة: «لم يُسجَّل» يعني لم يُدفع بعد.",
    spare: "قطع الغيار لا تُسجَّل يدوياً: أي صرف من المخزن يتحول تلقائياً إلى مصروف في هذا التبويب. زر «ترحيل أي حركة صرف قديمة» يعالج الحركات التي لم تُقيَّد بعد.",
  };

  return (
    <div className="space-y-3 text-xs">
      {/* شريط الفترة */}
      <div className="scada-panel p-2.5 flex flex-wrap items-end gap-2.5">
        <div className="form-field" style={{ minWidth: 170 }}>
          <span className="form-label">
            <CalendarDays className="inline w-3 h-3" /> شهر المصروفات والأرباح
          </span>
          <input type="month" className="field-input" value={month} onChange={(e) => setMonth(e.target.value)} />
        </div>
        {/* اختصارات سريعة للفترة — نفس فكرة فلاتر التاريخ في باقي الشاشات */}
        <div className="flex items-center gap-1 pb-0.5" title="تنقّل سريع بين الشهور">
          <button type="button" className="hmi-btn hmi-btn-neutral hmi-btn-sm" onClick={() => setMonth(currentMonth())}>
            الحالي
          </button>
          <button type="button" className="hmi-btn hmi-btn-neutral hmi-btn-sm" onClick={() => shiftMonth(-1)}>
            السابق
          </button>
          <button type="button" className="hmi-btn hmi-btn-neutral hmi-btn-sm" onClick={() => shiftMonth(1)}>
            التالي
          </button>
        </div>
        <div className="text-[11px] text-slate-500 dark:text-slate-400 flex-1 min-w-[220px]">
          الفترة {bounds.from} ← {bounds.to} · الإيرادات والمصروفات تُقرأ من الدفتر نفسه: كل مصروف يُخصم من إيرادات
          نفس الشهر ويظهر في صافي الربح.
        </div>
        <button onClick={loadAll} className="hmi-btn hmi-btn-neutral py-1 px-2.5">
          <RefreshCw className="w-3.5 h-3.5" /> تحديث
        </button>
      </div>

      {/* مؤشرات */}
      <div className="grid grid-cols-1 sm:grid-cols-2 xl:grid-cols-4 gap-2">
        {kpis.map((k) => {
          const Icon = k.icon;
          return (
            <div key={k.lbl} className="scada-panel p-2.5" title={k.tip}>
              <div className="flex items-center justify-between text-[10.5px] text-slate-500 dark:text-slate-400">
                <span>{k.lbl}</span>
                <Icon className="w-4 h-4" style={{ color: k.tone }} />
              </div>
              <div className="font-mono font-extrabold text-lg mt-1" style={{ color: k.tone, direction: "ltr", textAlign: "left" }}>
                {money(k.val)}
              </div>
            </div>
          );
        })}
      </div>

      {/* تبويبات */}
      <div className="flex flex-wrap items-center gap-1.5 border-b pb-2" style={{ borderColor: "var(--line)" }}>
        {tabs.map((t) => {
          const Icon = t.icon;
          return (
            <button key={t.k} onClick={() => setTab(t.k)} className={`ui-tab ${tab === t.k ? "ui-tab-active" : ""}`}>
              <Icon className="w-3.5 h-3.5" /> {t.label}
            </button>
          );
        })}
        {/* زر إرشاد للمحاسب المبتدئ — الشرح يتبع التبويب المفتوح */}
        <HelpButton text={helpByTab[tab]} />
        {!canManage && <span className="ui-chip ui-chip-warn ms-auto">عرض فقط — لا تملك صلاحية تسجيل مصروف</span>}
      </div>

      {/* ============================ نظرة عامة ============================ */}
      {tab === "overview" && (
        <div className="grid grid-cols-1 xl:grid-cols-12 gap-3">
          <div className="xl:col-span-7 scada-panel overflow-hidden">
            <div className="scada-panel-header">
              <span>أين ذهبت إيرادات الشهر؟ (مصروفات مُخصومة من الأرباح)</span>
              <span className="ui-chip ui-chip-info">{summary?.by_category?.length ?? 0} تصنيف</span>
            </div>
            <div className="p-3 space-y-2">
              {(summary?.by_category || []).map((c) => (
                <div key={c.category_id} className="space-y-1">
                  <div className="flex items-center justify-between gap-2 text-[11.5px]">
                    <span className="flex items-center gap-1.5 font-bold min-w-0">
                      <span className="w-2 h-2 rounded-full shrink-0" style={{ background: KIND_TONE[c.kind] || "var(--text-muted)" }} />
                      <span className="truncate">{c.name_ar}</span>
                      {c.derived && <span className="ui-chip" style={{ fontSize: 9 }}>آلي</span>}
                    </span>
                    <span className="flex items-center gap-2 shrink-0 font-mono" dir="ltr">
                      <span>{money(c.total)}</span>
                      <span className="text-slate-500">{c.share_pct}%</span>
                    </span>
                  </div>
                  <div className="h-1.5 rounded-full bg-slate-200 dark:bg-[#0B131D] overflow-hidden">
                    <div
                      className="h-full rounded-full"
                      style={{ width: `${Math.min(100, c.share_pct)}%`, background: KIND_TONE[c.kind] || "var(--brand)" }}
                    />
                  </div>
                </div>
              ))}
              {!summary?.by_category?.length && (
                <div className="py-8 text-center text-slate-500">
                  لا مصروفات مسجّلة في هذا الشهر بعد — سجّل أول مصروف من تبويب «تسجيل المصروفات»
                </div>
              )}
            </div>
          </div>

          <div className="xl:col-span-5 space-y-3">
            <div className="scada-panel overflow-hidden">
              <div className="scada-panel-header">
                <span>قائمة الربح والخسارة — {month}</span>
                <span className={`ui-chip ${netProfit >= 0 ? "ui-chip-ok" : "ui-chip-err"}`}>
                  {netProfit >= 0 ? "ربح" : "خسارة"}
                </span>
              </div>
              <div className="p-3 space-y-1.5 text-[11.5px]">
                {[
                  ["إيرادات المبيعات", summary?.revenue ?? 0, "var(--ok)", "إجمالي مبيعات الشهر قبل أي خصم"],
                  ["− تكلفة المبيعات (خامات وإنتاج)", summary?.cogs ?? 0, "var(--info)", "خامات وإنتاج استُهلك لإنتاج المبيعات"],
                  ["= هامش الربح الإجمالي", summary?.gross_profit ?? 0, "var(--accent-text)", "الإيرادات ناقص تكلفة المبيعات فقط — قبل المصروفات"],
                  ["− الرواتب والأجور", summary?.salaries_total ?? 0, "var(--brand)", "مسير رواتب الشهر كاملاً"],
                  ["− صيانة خارجية ومقاولون", summary?.external_maintenance_total ?? 0, "var(--warn)", "مصروفات الصيانة التي سجلها الموردون/المقاولون"],
                  ["− قطع غيار مستهلكة من المخزن", summary?.spare_parts_total ?? 0, "var(--info)", "صرف قطع الغيار من المخزن — يُقاس آلياً"],
                  [
                    "− بقية المصروفات (مرافق · نقل · إيجار · إداري…)",
                    Math.max(0, (summary?.expenses_total ?? 0) - (summary?.salaries_total ?? 0) - (summary?.external_maintenance_total ?? 0) - (summary?.spare_parts_total ?? 0)),
                    "var(--text-muted)",
                    "كل ما تبقى من المصروفات بعد الرواتب والصيانة وقطع الغيار",
                  ],
                ].map(([lbl, val, tone, tip]) => (
                  <div key={String(lbl)} className="flex items-center justify-between gap-2" title={String(tip || "")}>
                    <span className="text-slate-600 dark:text-slate-300">{lbl}</span>
                    <span className="font-mono font-bold" dir="ltr" style={{ color: tone as string }}>
                      {money(val as number)}
                    </span>
                  </div>
                ))}
                <div className="border-t pt-2 mt-1 flex items-center justify-between" style={{ borderColor: "var(--line)" }}>
                  <span className="font-extrabold" title="الإيرادات ناقص تكلفة المبيعات وكل المصروفات المُرحَّلة">
                    صافي الربح بعد كل المصروفات
                  </span>
                  <span
                    className="font-mono font-extrabold text-sm"
                    dir="ltr"
                    style={{ color: netProfit >= 0 ? "var(--ok)" : "var(--err)" }}
                  >
                    {money(netProfit)}
                  </span>
                </div>
                <div className="text-[10.5px] text-slate-500 pt-1">
                  نسبة المصروفات من الإيرادات: <span className="font-mono">{summary?.expense_ratio_pct ?? 0}%</span>
                  {" · "}
                  {summary?.manual_expenses_count ?? 0} مستند مصروف + {summary?.spare_parts_count ?? 0} صرف قطعة غيار
                </div>
              </div>
            </div>

            <div className="scada-panel overflow-hidden">
              <div className="scada-panel-header">
                <span>آخر المصروفات المسجّلة</span>
              </div>
              <div className="p-2 space-y-1 max-h-[210px] overflow-y-auto">
                {expenses.slice(0, 8).map((e) => (
                  <div key={e.id} className="line-row">
                    <span className="cell-grow min-w-0">
                      <span className="font-bold block truncate">{e.category_name}</span>
                      <span className="text-[10px] text-slate-500 truncate block">
                        {e.expense_number} · {e.expense_date} {e.beneficiary ? `· ${e.beneficiary}` : ""}
                      </span>
                    </span>
                    <span className="cell-meta" style={{ color: e.status === "CANCELLED" ? "var(--err)" : "var(--warn)" }}>
                      {e.status === "CANCELLED" ? "ملغى" : money(e.net_payment)}
                    </span>
                  </div>
                ))}
                {!expenses.length && <div className="py-6 text-center text-slate-500">لا مصروفات هذا الشهر</div>}
              </div>
            </div>
          </div>
        </div>
      )}

      {/* ============================ تسجيل المصروفات ============================ */}
      {tab === "expenses" && (
        <div className="grid grid-cols-1 xl:grid-cols-12 gap-3">
          <div className="xl:col-span-5 scada-panel overflow-hidden">
            <div className="scada-panel-header">
              <span>تسجيل مصروف جديد</span>
              <span className="ui-chip">{method === "CASH" ? "خزينة" : method === "BANK" ? "بنك" : "مستحق"}</span>
            </div>
            <div className="p-3 space-y-2.5">
              <div className="form-grid">
                <div className="form-field">
                  <label className="form-label">التصنيف</label>
                  <select
                    className="field-select"
                    value={catId}
                    onChange={(e) => setCatId(e.target.value)}
                    disabled={!canManage}
                  >
                    <option value="">— اختر تصنيف المصروف —</option>
                    {selectableCats.map((c) => (
                      <option key={c.id} value={c.id}>
                        {c.name_ar} · {c.account_code}
                      </option>
                    ))}
                  </select>
                </div>
                <div className="form-field">
                  <label className="form-label" title="المبلغ الأساسي للمصروف قبل الضريبة والاستقطاع">
                    قيمة المصروف
                  </label>
                  <input
                    className="field-input numeric"
                    dir="ltr"
                    placeholder="0.00"
                    value={amount}
                    onChange={(e) => setAmount(e.target.value)}
                    disabled={!canManage}
                  />
                </div>
                <div className="form-field">
                  <label className="form-label" title="ضريبة القيمة المضافة على المصروف إن وُجدت — تُضاف للقيمة">
                    ضريبة مدخلات (اختياري)
                  </label>
                  <input
                    className="field-input numeric"
                    dir="ltr"
                    placeholder="0.00"
                    value={tax}
                    onChange={(e) => setTax(e.target.value)}
                    disabled={!canManage}
                  />
                </div>
                <div className="form-field">
                  <label className="form-label" title="مبلغ يُخصم من المستفيد قبل الدفع (تأمينات أو غرامات) — لا يُصرف للموظف">
                    استقطاع من المدفوع (تأمينات/جزاء)
                  </label>
                  <input
                    className="field-input numeric"
                    dir="ltr"
                    placeholder="0.00"
                    value={deduction}
                    onChange={(e) => setDeduction(e.target.value)}
                    disabled={!canManage}
                  />
                </div>
                <div className="form-field">
                  <label className="form-label">تاريخ المصروف</label>
                  <input
                    type="date"
                    className="field-input"
                    value={expDate}
                    onChange={(e) => setExpDate(e.target.value)}
                    disabled={!canManage}
                  />
                </div>
                <div className="form-field">
                  <label className="form-label" title="نقدي: يُخصم من الخزينة فوراً · تحويل بنكي: من الحساب البنكي · مستحق: قيد فقط ولم يُدفع بعد">
                    طريقة السداد
                  </label>
                  <select
                    className="field-select"
                    value={method}
                    onChange={(e) => setMethod(e.target.value as any)}
                    disabled={!canManage}
                  >
                    <option value="CASH">نقدي من الخزينة</option>
                    <option value="BANK">تحويل بنكي</option>
                    <option value="ACCRUAL">مستحق (لم يُدفع بعد)</option>
                  </select>
                </div>
                <div className="form-field">
                  <label className="form-label">المستفيد (شركة/شخص)</label>
                  <input
                    className="field-input"
                    placeholder="مثال: شركة الصيانة المتحدة"
                    value={beneficiary}
                    onChange={(e) => setBeneficiary(e.target.value)}
                    disabled={!canManage}
                  />
                </div>
                <div className="form-field">
                  <label className="form-label">شهر الاستحقاق (للرواتب والإيجار)</label>
                  <input
                    type="month"
                    className="field-input"
                    value={periodMonth}
                    onChange={(e) => setPeriodMonth(e.target.value)}
                    disabled={!canManage}
                  />
                </div>
                <div className="form-field">
                  <label className="form-label">مرجع (فاتورة/إيصال)</label>
                  <input
                    className="field-input"
                    placeholder="رقم فاتورة المورد"
                    value={reference}
                    onChange={(e) => setReference(e.target.value)}
                    disabled={!canManage}
                  />
                </div>
                <div className="form-field field-wide">
                  <label className="form-label">البيان</label>
                  <textarea
                    className="field-input"
                    rows={2}
                    style={{ height: "auto", paddingTop: 6, paddingBottom: 6 }}
                    placeholder="وصف المصروف كما سيظهر في الدفتر والتقارير"
                    value={desc}
                    onChange={(e) => setDesc(e.target.value)}
                    disabled={!canManage}
                  />
                </div>
              </div>

              <div className="flex items-center justify-between gap-2 pt-1">
                <span
                  className="font-mono text-[11px] text-slate-500"
                  dir="ltr"
                  title="القيمة + الضريبة − الاستقطاع = المبلغ الفعلي المدفوع"
                >
                  الصافي المدفوع: {money(Number(amount || 0) + Number(tax || 0) - Number(deduction || 0))}
                </span>
                <button
                  onClick={submitExpense}
                  disabled={busy || !canManage}
                  className="hmi-btn hmi-btn-amber py-1.5 px-3"
                  title="يسجّل المصروف ويُنشئ قيداً في الدفتر — يُخصم من أرباح الشهر فوراً"
                >
                  <Plus className="w-3.5 h-3.5" /> تسجيل المصروف وخصمه من الأرباح
                </button>
              </div>
            </div>
          </div>

          <div className="xl:col-span-7 scada-panel overflow-hidden">
            <div className="scada-panel-header">
              <span>مصروفات {month}</span>
              <span className="ui-chip ui-chip-info">{expenses.length} مستند</span>
            </div>
            <div className="overflow-x-auto max-h-[430px]">
              <table className="ui-table">
                <thead>
                  <tr>
                    <th>المستند</th>
                    <th>التاريخ</th>
                    <th>التصنيف</th>
                    <th>المستفيد</th>
                    <th>السداد</th>
                    <th title="قيمة المصروف + الضريبة">القيمة</th>
                    <th title="المبلغ الفعلي بعد الاستقطاع">الصافي</th>
                    <th>الحالة</th>
                    <th>إجراء</th>
                  </tr>
                </thead>
                <tbody>
                  {expenses.map((e) => (
                    <tr key={e.id}>
                      <td className="font-mono text-[11px]">{e.expense_number}</td>
                      <td className="font-mono text-[11px]">{e.expense_date}</td>
                      <td className="font-bold">{e.category_name}</td>
                      <td className="max-w-[160px] truncate" title={e.beneficiary || ""}>
                        {e.beneficiary || "—"}
                      </td>
                      <td className="text-[11px]">{e.payment_method_ar}</td>
                      <td className="font-mono" dir="ltr">
                        {money(e.total)}
                      </td>
                      <td className="font-mono" dir="ltr">
                        {money(e.net_payment)}
                      </td>
                      <td>
                        <span className={`ui-chip ${e.status === "CANCELLED" ? "ui-chip-err" : "ui-chip-ok"}`}>
                          {e.status === "CANCELLED" ? "ملغى" : "مُرحَّل"}
                        </span>
                      </td>
                      <td>
                        {e.status !== "CANCELLED" && canManage ? (
                          <button
                            onClick={() => {
                              setCancelTarget(e);
                              setCancelReason("");
                            }}
                            className="btn-icon-sm"
                            title="إلغاء بقيد عكسي — المستند يبقى في التاريخ"
                          >
                            <Undo2 className="w-3.5 h-3.5" />
                          </button>
                        ) : (
                          <span className="text-slate-500">—</span>
                        )}
                      </td>
                    </tr>
                  ))}
                  {!expenses.length && (
                    <tr>
                      <td colSpan={9} className="py-8 text-center text-slate-500">
                        لا مصروفات في هذا الشهر
                      </td>
                    </tr>
                  )}
                </tbody>
                <TableTotalsRow<ExpenseRow>
                  rows={expenses}
                  cells={[
                    null,
                    null,
                    null,
                    null,
                    null,
                    { sum: "total", format: money },
                    { sum: "net_payment", format: money },
                    null,
                  ]}
                  trailing={1}
                />
              </table>
            </div>
          </div>
        </div>
      )}

      {/* ============================ الرواتب ============================ */}
      {tab === "payroll" && (
        <div className="grid grid-cols-1 xl:grid-cols-12 gap-3">
          <div className="xl:col-span-5 scada-panel overflow-hidden">
            <div className="scada-panel-header">
              <span>{editEmp ? `تعديل الموظف ${editEmp.code}` : "إضافة موظف وراتبه"}</span>
              <span className="ui-chip">{employees.length} موظف</span>
            </div>
            <div className="p-3 space-y-2.5">
              <div className="form-grid">
                <div className="form-field">
                  <label className="form-label">اسم الموظف</label>
                  <input className="field-input" value={empName} onChange={(e) => setEmpName(e.target.value)} disabled={!canManage} />
                </div>
                <div className="form-field">
                  <label className="form-label">الوظيفة</label>
                  <input className="field-input" placeholder="مشغّل خط / فني صيانة" value={empJob} onChange={(e) => setEmpJob(e.target.value)} disabled={!canManage} />
                </div>
                <div className="form-field">
                  <label className="form-label">الراتب الأساسي</label>
                  <input className="field-input numeric" dir="ltr" placeholder="0.00" value={empBasic} onChange={(e) => setEmpBasic(e.target.value)} disabled={!canManage} />
                </div>
                <div className="form-field">
                  <label className="form-label">البدلات</label>
                  <input className="field-input numeric" dir="ltr" placeholder="0.00" value={empAllow} onChange={(e) => setEmpAllow(e.target.value)} disabled={!canManage} />
                </div>
                <div className="form-field">
                  <label className="form-label">تأمينات / استقطاع شهري</label>
                  <input className="field-input numeric" dir="ltr" placeholder="0.00" value={empIns} onChange={(e) => setEmpIns(e.target.value)} disabled={!canManage} />
                </div>
              </div>
              <div className="flex items-center gap-2">
                <button onClick={submitEmployee} disabled={busy || !canManage} className="hmi-btn hmi-btn-start py-1.5 px-3">
                  <Plus className="w-3.5 h-3.5" /> {editEmp ? "حفظ التعديل" : "إضافة الموظف"}
                </button>
                {editEmp && (
                  <button
                    onClick={() => {
                      setEditEmp(null);
                      setEmpName("");
                      setEmpJob("");
                      setEmpBasic("");
                      setEmpAllow("");
                      setEmpIns("");
                    }}
                    className="hmi-btn hmi-btn-neutral py-1.5 px-3"
                  >
                    إلغاء التعديل
                  </button>
                )}
              </div>
              <div className="text-[10.5px] text-slate-500">
                الراتب الإجمالي = الأساسي + البدلات، والتأمينات تُقيَّد التزاماً على حساب 2200 وتُخصم من المدفوع.
              </div>
            </div>
          </div>

          <div className="xl:col-span-7 scada-panel overflow-hidden">
            <div className="scada-panel-header">
              <span>مسير رواتب {month}</span>
              <span className={`ui-chip ${(payroll?.pending_count ?? 0) ? "ui-chip-warn" : "ui-chip-ok"}`}>
                {payroll?.paid_count ?? 0} مُسجَّل · {payroll?.pending_count ?? 0} باقي
              </span>
            </div>
            <div className="p-2.5 flex flex-wrap items-center gap-2 border-b" style={{ borderColor: "var(--line)" }}>
              <button
                onClick={runPayroll}
                disabled={busy || !canManage || !employees.length}
                className="hmi-btn hmi-btn-amber py-1.5 px-3"
                title="ينشئ مستند مصروف لكل موظف مفعّل: الإجمالي مصروفاً والتأمينات التزاماً والصافي على البنك"
              >
                <Banknote className="w-3.5 h-3.5" /> تشغيل مسير الشهر (بنك)
              </button>
              <span className="font-mono text-[11px]" dir="ltr">
                إجمالي المستحق: {money(payroll?.total_gross ?? 0)} · الصافي: {money(payroll?.total_net ?? 0)}
              </span>
            </div>
            <div className="overflow-x-auto max-h-[360px]">
              <table className="ui-table">
                <thead>
                  <tr>
                    <th>الموظف</th>
                    <th>الوظيفة</th>
                    <th title="الراتب قبل البدلات">الأساسي</th>
                    <th title="بدلات وإضافات على الراتب">بدلات</th>
                    <th title="تأمينات تُخصم من الموظف وتُقيد التزاماً">تأمينات</th>
                    <th title="ما يُدفع للموظف فعلياً = الإجمالي − التأمينات">الصافي</th>
                    <th>الحالة</th>
                    <th>إجراء</th>
                  </tr>
                </thead>
                <tbody>
                  {(payroll?.rows || []).map((r: PayrollRow) => (
                    <tr key={r.employee_id}>
                      <td className="font-bold">{r.name}</td>
                      <td className="text-[11px] text-slate-500">{r.job_title || "—"}</td>
                      <td className="font-mono" dir="ltr">
                        {money(r.basic)}
                      </td>
                      <td className="font-mono" dir="ltr">
                        {money(r.allowances)}
                      </td>
                      <td className="font-mono" dir="ltr">
                        {money(r.insurance)}
                      </td>
                      <td className="font-mono font-bold" dir="ltr">
                        {money(r.net)}
                      </td>
                      <td>
                        <span className={`ui-chip ${r.paid ? "ui-chip-ok" : "ui-chip-warn"}`}>
                          {r.paid ? r.expense_number : "لم يُسجَّل"}
                        </span>
                      </td>
                      <td>
                        {canManage && (
                          <button
                            onClick={async () => {
                              setBusy(true);
                              try {
                                const emp = employees.find((x) => x.id === r.employee_id);
                                if (!emp) return;
                                await apiDelete(`/api/employees/${emp.id}`);
                                notify("تم تنفيذ الطلب على الموظف", "success");
                                loadAll();
                              } catch (e: any) {
                                notify(e.message, "error");
                              } finally {
                                setBusy(false);
                              }
                            }}
                            className="btn-icon-sm"
                            title="حذف أو تعطيل الموظف"
                          >
                            <Trash2 className="w-3.5 h-3.5" />
                          </button>
                        )}
                      </td>
                    </tr>
                  ))}
                  {!(payroll?.rows || []).length && (
                    <tr>
                      <td colSpan={8} className="py-8 text-center text-slate-500">
                        لا موظفون بعد — أضف الموظف وراتبه من النموذج المجاور
                      </td>
                    </tr>
                  )}
                </tbody>
                <TableTotalsRow<PayrollRow>
                  rows={payroll?.rows || []}
                  cells={[
                    null,
                    null,
                    { sum: "basic", format: money },
                    { sum: "allowances", format: money },
                    { sum: "insurance", format: money },
                    { sum: "net", format: money },
                    null,
                  ]}
                  trailing={1}
                />
              </table>
            </div>
          </div>

          <div className="xl:col-span-12 scada-panel overflow-hidden">
            <div className="scada-panel-header">
              <span>كل الموظفين</span>
              <span className="ui-chip">{employees.filter((e) => e.is_active).length} مُفعَّل</span>
            </div>
            <div className="overflow-x-auto max-h-[260px]">
              <table className="ui-table">
                <thead>
                  <tr>
                    <th>الكود</th>
                    <th>الاسم</th>
                    <th>الوظيفة</th>
                    <th title="الراتب قبل البدلات">الأساسي</th>
                    <th title="بدلات وإضافات على الراتب">البدلات</th>
                    <th title="تأمينات تُخصم من الموظف وتُقيد التزاماً">التأمينات</th>
                    <th title="الأساسي + البدلات">الإجمالي</th>
                    <th title="الإجمالي − التأمينات = ما يُدفع للموظف">الصافي</th>
                    <th>الحالة</th>
                    <th>إجراءات</th>
                  </tr>
                </thead>
                <tbody>
                  {employees.map((e) => (
                    <tr key={e.id}>
                      <td className="font-mono text-[11px]">{e.code}</td>
                      <td className="font-bold">{e.name_ar}</td>
                      <td className="text-[11px] text-slate-500">{e.job_title || "—"}</td>
                      <td className="font-mono" dir="ltr">{money(e.basic_salary)}</td>
                      <td className="font-mono" dir="ltr">{money(e.allowances)}</td>
                      <td className="font-mono" dir="ltr">{money(e.insurance_deduction)}</td>
                      <td className="font-mono" dir="ltr">{money(e.gross_salary)}</td>
                      <td className="font-mono font-bold" dir="ltr">{money(e.net_salary)}</td>
                      <td>
                        <span className={`ui-chip ${e.is_active ? "ui-chip-ok" : "ui-chip-err"}`}>
                          {e.is_active ? "مُفعَّل" : "معطَّل"}
                        </span>
                      </td>
                      <td>
                        <div className="flex items-center gap-1">
                          {canManage && (
                            <>
                              <button
                                onClick={() => {
                                  setEditEmp(e);
                                  setEmpName(e.name_ar);
                                  setEmpJob(e.job_title || "");
                                  setEmpBasic(String(e.basic_salary));
                                  setEmpAllow(String(e.allowances));
                                  setEmpIns(String(e.insurance_deduction));
                                }}
                                className="btn-icon-sm"
                                style={{ borderColor: "var(--line)", color: "var(--accent-text)", background: "transparent" }}
                                title="تعديل بيانات الموظف"
                              >
                                <BadgeCheck className="w-3.5 h-3.5" />
                              </button>
                              <button onClick={() => toggleEmployee(e)} className="btn-icon-sm" title={e.is_active ? "تعطيل" : "تفعيل"}>
                                <Briefcase className="w-3.5 h-3.5" />
                              </button>
                            </>
                          )}
                        </div>
                      </td>
                    </tr>
                  ))}
                  {!employees.length && (
                    <tr>
                      <td colSpan={10} className="py-6 text-center text-slate-500">
                        لا موظفين مسجّلين
                      </td>
                    </tr>
                  )}
                </tbody>
                <TableTotalsRow<EmployeeRow>
                  rows={employees}
                  cells={[
                    null,
                    null,
                    null,
                    { sum: "basic_salary", format: money },
                    { sum: "allowances", format: money },
                    { sum: "insurance_deduction", format: money },
                    { sum: "gross_salary", format: money },
                    { sum: "net_salary", format: money },
                    null,
                  ]}
                  trailing={1}
                />
              </table>
            </div>
          </div>
        </div>
      )}

      {/* ============================ قطع الغيار ============================ */}
      {tab === "spare" && (
        <div className="scada-panel overflow-hidden">
          <div className="scada-panel-header">
            <span>قطع الغيار المصروفة من المخزن — مصروف تلقائي</span>
            <span className="ui-chip ui-chip-warn">{money(spare?.total ?? 0)} · {spare?.count ?? 0} حركة</span>
          </div>
          <div className="p-2.5 flex flex-wrap items-center gap-2 border-b" style={{ borderColor: "var(--line)" }}>
            <button
              onClick={reconcileSpare}
              disabled={busy || !canManage}
              className="hmi-btn hmi-btn-neutral py-1.5 px-3"
              title="يعيد ترحيل حركات صرف القطع القديمة التي لم تُقيَّد كمصروف بعد"
            >
              <RefreshCw className="w-3.5 h-3.5" /> ترحيل أي حركة صرف قديمة لم تُقيَّد
            </button>
            <span className="text-[10.5px] text-slate-500 flex-1 min-w-[240px]">{spare?.note_ar}</span>
          </div>
          <div className="overflow-x-auto max-h-[460px]">
            <table className="ui-table">
              <thead>
                <tr>
                  <th>التاريخ</th>
                  <th>الكود</th>
                  <th>قطعة الغيار</th>
                  <th>الكمية</th>
                  <th>سعر الوحدة</th>
                  <th title="كمية × سعر الوحدة = قيمة الصرف">القيمة (مصروف)</th>
                  <th>المرجع</th>
                  <th title="مُرحَّل: أُنشئ قيد مصروف · بانتظار الترحيل: لم يُقاس بعد">القيد</th>
                </tr>
              </thead>
              <tbody>
                {(spare?.rows || []).map((r: any) => (
                  <tr key={r.movement_id}>
                    <td className="font-mono text-[11px]">{r.date}</td>
                    <td className="font-mono text-[11px]">{r.part_code}</td>
                    <td className="font-bold">{r.part_name}</td>
                    <td className="font-mono" dir="ltr">
                      {r.qty} {r.unit}
                    </td>
                    <td className="font-mono" dir="ltr">
                      {money(r.unit_price)}
                    </td>
                    <td className="font-mono font-bold" dir="ltr" style={{ color: "var(--warn)" }}>
                      {money(r.amount)}
                    </td>
                    <td className="text-[11px] text-slate-500">{r.reference || "—"}</td>
                    <td>
                      <span className={`ui-chip ${r.posted ? "ui-chip-ok" : "ui-chip-warn"}`}>
                        {r.posted ? "مُرحَّل" : "بانتظار الترحيل"}
                      </span>
                    </td>
                  </tr>
                ))}
                {!(spare?.rows || []).length && (
                  <tr>
                    <td colSpan={8} className="py-8 text-center text-slate-500">
                      لا قطع غيار مصروفة في هذا الشهر
                    </td>
                  </tr>
                )}
              </tbody>
              <TableTotalsRow<any>
                rows={spare?.rows || []}
                cells={[null, null, null, null, null, { sum: "amount", format: money }, null, null]}
              />
            </table>
          </div>
        </div>
      )}

      {/* إلغاء مصروف */}
      {cancelTarget && (
        <div className="fixed inset-0 z-50 bg-black/70 flex items-center justify-center p-4" onClick={() => setCancelTarget(null)}>
          <div className="scada-panel w-full max-w-md p-4 space-y-3" onClick={(e) => e.stopPropagation()}>
            <div className="font-extrabold text-sm">إلغاء المصروف {cancelTarget.expense_number}</div>
            <div className="text-[11.5px] text-slate-500">
              الإلغاء لا يحذف المستند: يُسجَّل قيد عكسي كامل باسمك وبالسبب، ويعود أثر المصروف على الأرباح إلى الصفر.
            </div>
            <div className="form-field">
              <label className="form-label">سبب الإلغاء (إلزامي)</label>
              <input className="field-input" value={cancelReason} onChange={(e) => setCancelReason(e.target.value)} autoFocus />
            </div>
            <div className="flex items-center gap-2 justify-end">
              <button onClick={() => setCancelTarget(null)} className="hmi-btn hmi-btn-neutral py-1.5 px-3">
                تراجع
              </button>
              <button onClick={doCancel} disabled={busy} className="hmi-btn hmi-btn-stop py-1.5 px-3">
                <Undo2 className="w-3.5 h-3.5" /> تأكيد الإلغاء
              </button>
            </div>
          </div>
        </div>
      )}

      <div className="flex items-center gap-2 text-[10.5px] text-slate-500">
        <Wallet className="w-3.5 h-3.5" />
        كل مصروف يُرحَّل قيداً مزدوجاً في الدفتر العام — لا حساب أرباح موازٍ. لذلك نفس الأرقام تظهر في شاشة الحسابات
        (ميزان المراجعة وقائمة الأرباح).
      </div>
    </div>
  );
};
