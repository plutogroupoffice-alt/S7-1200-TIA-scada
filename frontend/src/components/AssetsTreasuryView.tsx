import React, { useEffect, useState } from "react";
import { useLiveRefresh } from "../useLiveRefresh";
import { Banknote, Building2, CalendarClock, Lock, Printer, Scale, Wallet } from "lucide-react";
import { apiGet, apiPost, getAuthToken } from "../api";
import { showInAppDocument } from "../inAppDocs";
import { numLocale } from "../format";

interface Props {
  hasPerm: (code: string) => boolean;
  notify: (msg: string, kind?: "success" | "error" | "info") => void;
  confirmCmd: (title: string, desc: string, fn: () => Promise<void>) => void;
  /** تبويب يُفتح مباشرة من زر فرعي في الشريط الجانبي */
  forcedSubTab?: string;
}

const money = (v: number | null | undefined) =>
  v === null || v === undefined
    ? "—"
    : Number(v).toLocaleString(numLocale(), { minimumFractionDigits: 2, maximumFractionDigits: 2 });

const CATEGORIES = [
  ["MACHINERY", "آلات ومعدات"],
  ["VEHICLES", "سيارات ومركبات"],
  ["BUILDINGS", "مباني وإنشاءات"],
  ["FURNITURE", "أثاث ومفروشات"],
  ["IT", "حاسبات وشبكات"],
  ["TOOLS", "عدد وأدوات"],
  ["OTHER", "أخرى"],
];

export const AssetsTreasuryView: React.FC<Props> = ({ hasPerm, notify, confirmCmd, forcedSubTab }) => {
  const canWrite = hasPerm("report.financial") || hasPerm("system.settings");
  const [tab, setTab] = useState<"quick" | "assets" | "bank" | "cash">("quick");

  useEffect(() => {
    if (forcedSubTab === "quick" || forcedSubTab === "assets" || forcedSubTab === "bank" || forcedSubTab === "cash") {
      setTab(forcedSubTab);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [forcedSubTab]);
  const [busy, setBusy] = useState(false);

  // assets
  const [register, setRegister] = useState<any>(null);
  const [aName, setAName] = useState("");
  const [aCat, setACat] = useState("MACHINERY");
  const [aCost, setACost] = useState("");
  const [aSalvage, setASalvage] = useState("0");
  const [aLife, setALife] = useState("");
  const [aDate, setADate] = useState("");
  const [depMonth, setDepMonth] = useState(String(new Date().getMonth() + 1));
  const [depYear, setDepYear] = useState(String(new Date().getFullYear()));
  const [depResult, setDepResult] = useState<any>(null);

  // bank
  const [banks, setBanks] = useState<any[]>([]);
  const [bankId, setBankId] = useState("");
  const [recon, setRecon] = useState<any>(null);
  const [stmtText, setStmtText] = useState("");
  const [stmtBalance, setStmtBalance] = useState("");

  // quick treasury movement + one-figure reconciliation
  const [position, setPosition] = useState<any>(null);
  const [categories, setCategories] = useState<any[]>([]);
  const [mDir, setMDir] = useState("RECEIVE");
  const [mMethod, setMMethod] = useState("CASH");
  const [mAmount, setMAmount] = useState("");
  const [mCategory, setMCategory] = useState("CUSTOMER_COLLECTION");
  const [mDesc, setMDesc] = useState("");
  const [lastEntry, setLastEntry] = useState<any>(null);
  const [rBook, setRBook] = useState("");
  const [rStatement, setRStatement] = useState("");
  const [rMonth, setRMonth] = useState("");
  const [rResult, setRResult] = useState<any>(null);

  // cash
  const [cashSession, setCashSession] = useState<any>(null);
  const [cashOpen, setCashOpen] = useState(false);
  const [float, setFloat] = useState("2000");
  const [shift, setShift] = useState("صباحية");
  const [counted, setCounted] = useState("");
  const [cashHistory, setCashHistory] = useState<any[]>([]);

  const reloadAssets = async () => {
    try {
      setRegister(await apiGet<any>("/api/assets"));
    } catch (e: any) {
      notify(e.message, "error");
    }
  };

  const reloadBank = async () => {
    try {
      const rows = await apiGet<any[]>("/api/bank-accounts");
      setBanks(rows);
      const id = bankId || (rows.length ? String(rows[0].id) : "");
      if (id !== bankId) setBankId(id);
      if (id) {
        const r = await apiGet<any>(`/api/bank-accounts/${id}/reconciliation`);
        setRecon(r);
      }
    } catch (e: any) {
      notify(e.message, "error");
    }
  };

  const reloadCash = async () => {
    try {
      const cur = await apiGet<any>("/api/cash/session");
      setCashSession(cur.session);
      setCashOpen(cur.open);
      setCashHistory(await apiGet<any[]>("/api/cash/history"));
    } catch (e: any) {
      notify(e.message, "error");
    }
  };

  const reloadTreasury = async () => {
    try {
      setPosition(await apiGet<any>("/api/treasury/position"));
      setCategories(await apiGet<any[]>("/api/treasury/categories"));
    } catch (e: any) {
      notify(e.message, "error");
    }
  };

  const submitMovement = async () => {
    if (!Number(mAmount) || Number(mAmount) <= 0) {
      notify("اكتب مبلغاً أكبر من صفر", "error");
      return;
    }
    setBusy(true);
    try {
      const res = await apiPost<any>("/api/treasury/movement", {
        direction: mDir,
        method: mMethod,
        amount: Number(mAmount),
        category: mCategory,
        description: mDesc.trim() || null,
      });
      setLastEntry(res);
      setMAmount("");
      setMDesc("");
      notify(`${res.description} — قيد ${res.entry_number}`, "success");
      await reloadTreasury();
    } catch (e: any) {
      notify(e.message, "error");
    } finally {
      setBusy(false);
    }
  };

  const submitReconcile = async (post: boolean) => {
    setBusy(true);
    try {
      const res = await apiPost<any>("/api/treasury/reconcile-month", {
        book_balance: Number(rBook || position?.cash_at_bank || 0),
        statement_balance: Number(rStatement),
        month: rMonth.trim() || null,
        post_variance: post,
      });
      setRResult(res);
      notify(res.verdict_ar, res.matched || post ? "success" : "info");
      await reloadTreasury();
      await reloadBank();
    } catch (e: any) {
      notify(e.message, "error");
    } finally {
      setBusy(false);
    }
  };

  useEffect(() => {
    reloadAssets();
    reloadBank();
    reloadCash();
    reloadTreasury();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);


  // تحديث لحظي: أي حركة نقدية/بنكية/أصل من أي جهاز تظهر هنا فوراً
  useLiveRefresh(
    () => {
      void reloadAssets();
      void reloadBank();
      void reloadCash();
      void reloadTreasury();
    },
    ["/api/assets", "/api/treasury", "/api/bank", "/api/cash", "/api/expenses"],
  );

  const createAsset = async () => {
    if (!aName.trim() || !Number(aCost)) {
      notify("اسم الأصل والتكلفة مطلوبان", "error");
      return;
    }
    setBusy(true);
    try {
      const a = await apiPost<any>("/api/assets", {
        name: aName.trim(),
        category: aCat,
        cost: Number(aCost),
        salvage_value: Number(aSalvage || 0),
        useful_life_months: aLife ? Number(aLife) : null,
        purchase_date: aDate || null,
        depreciation_start: aDate || null,
      });
      notify(
        `سُجّل الأصل ${a.asset_code} — إهلاك شهري ${money(a.monthly_charge)} ج.م (يُرحَّل مع مخزون وموردي الدفاتر)`,
        "success",
      );
      setAName("");
      setACost("");
      setALife("");
      await reloadAssets();
    } catch (e: any) {
      notify(e.message, "error");
    } finally {
      setBusy(false);
    }
  };

  const runDepreciation = async (dry: boolean) => {
    setBusy(true);
    try {
      const res = await apiPost<any>("/api/assets/depreciation-monthly", {
        year: Number(depYear),
        month: Number(depMonth),
        dry_run: dry,
      });
      setDepResult(res);
      notify(res.message_ar, dry ? "info" : "success");
      if (!dry) await reloadAssets();
    } catch (e: any) {
      notify(e.message, "error");
    } finally {
      setBusy(false);
    }
  };

  const dispose = (asset: any) => {
    const proceeds = window.prompt(`بيع/استبعاد «${asset.name}» — القيمة الدفترية ${money(asset.book_value)}\nقيمة البيع المحصلة:`, "0");
    if (proceeds === null) return;
    const reason = window.prompt("سبب الاستبعاد (يُسجَّل في سجل المراجعة):", "استبدال/تخريد");
    if (!reason) return;
    confirmCmd("استبعاد أصل ثابت", `سيُزال الأصل ${asset.asset_code} من الدفاتر ويُسجَّل فرق البيع.`, async () => {
      setBusy(true);
      try {
        const res = await apiPost<any>(`/api/assets/${asset.id}/dispose`, {
          proceeds: Number(proceeds || 0),
          reason,
        });
        notify(
          `${res.result_ar} بمقدار ${money(Math.abs(res.result))} ج.م — قيد ${res.journal_entry || "—"}`,
          "success",
        );
        await reloadAssets();
      } catch (e: any) {
        notify(e.message, "error");
      } finally {
        setBusy(false);
      }
    });
  };

  const importStatement = async () => {
    if (!bankId) {
      notify("اختر الحساب البنكي أولاً", "error");
      return;
    }
    // one line per text row: date, description, deposit|withdrawal
    const lines = stmtText
      .split("\n")
      .map((row) => row.trim())
      .filter(Boolean)
      .map((row) => {
        const parts = row.split(/[,;|\t]/).map((p) => p.trim());
        const [date, description, amount] = parts;
        const value = Number(String(amount || "0").replace(/[^\d.-]/g, ""));
        return {
          statement_date: date,
          description: description || "",
          deposit: value > 0 ? value : 0,
          withdrawal: value < 0 ? Math.abs(value) : 0,
        };
      })
      .filter((l) => l.statement_date && (l.deposit || l.withdrawal));
    if (!lines.length) {
      notify("لم يُقرأ أي سطر صالح — الصيغة: التاريخ, البيان, المبلغ (+إيداع / −سحب)", "error");
      return;
    }
    setBusy(true);
    try {
      const res = await apiPost<any>(`/api/bank-accounts/${bankId}/statement`, { lines });
      notify(res.message_ar, "success");
      setStmtText("");
      await reloadBank();
    } catch (e: any) {
      notify(e.message, "error");
    } finally {
      setBusy(false);
    }
  };

  const autoMatch = async () => {
    setBusy(true);
    try {
      const res = await apiPost<any>(`/api/bank-accounts/${bankId}/auto-match`);
      notify(res.message_ar, "success");
      await reloadBank();
    } catch (e: any) {
      notify(e.message, "error");
    } finally {
      setBusy(false);
    }
  };

  const openCash = async () => {
    setBusy(true);
    try {
      await apiPost("/api/cash/open", { opening_float: Number(float || 0), shift });
      notify("فُتحت الخزينة — كل حركة نقدية تُقرأ من الدفاتر آلياً", "success");
      await reloadCash();
    } catch (e: any) {
      notify(e.message, "error");
    } finally {
      setBusy(false);
    }
  };

  const closeCash = () => {
    if (!cashSession) return;
    const value = Number(counted || 0);
    confirmCmd(
      "إقفال الخزينة اليومية",
      `المتوقع ${money(cashSession.expected_cash)} ج.م · المعدود ${money(value)} ج.م — الفرق يُرحَّل على حساب فروق الخزينة.`,
      async () => {
        setBusy(true);
        try {
          const res = await apiPost<any>(`/api/cash/${cashSession.id}/close`, { counted_cash: value });
          notify(res.message_ar, res.variance === 0 ? "success" : "info");
          setCounted("");
          await reloadCash();
        } catch (e: any) {
          notify(e.message, "error");
        } finally {
          setBusy(false);
        }
      },
    );
  };

  const printDoc = (url: string, title: string, file: string) =>
    showInAppDocument({
      title,
      subtitle: "مستند داخلي من بيانات الدفاتر الفعلية — جاهز للطباعة والتوقيع",
      url: `${url}${url.includes("?") ? "&" : "?"}token=${encodeURIComponent(getAuthToken() || "")}`,
      filename: file,
    });

  return (
    <div className="space-y-3 text-xs">
      <div className="ui-tabs">
        <button onClick={() => setTab("quick")} className={`ui-tab ${tab === "quick" ? "ui-tab-active" : ""}`}>
          <Banknote className="w-3.5 h-3.5" /> حركة خزينة/بنك ومطابقة
        </button>
        <button onClick={() => setTab("assets")} className={`ui-tab ${tab === "assets" ? "ui-tab-active" : ""}`}>
          <Building2 className="w-3.5 h-3.5" /> الأصول الثابتة
        </button>
        <button onClick={() => setTab("bank")} className={`ui-tab ${tab === "bank" ? "ui-tab-active" : ""}`}>
          <Banknote className="w-3.5 h-3.5" /> المطابقة البنكية
        </button>
        <button onClick={() => setTab("cash")} className={`ui-tab ${tab === "cash" ? "ui-tab-active" : ""}`}>
          <Wallet className="w-3.5 h-3.5" /> الخزينة اليومية
        </button>
      </div>

      {/* ---------------- QUICK TREASURY (one receipt / one payment, one-figure reconciliation) ---------------- */}
      {tab === "quick" && (
        <div className="space-y-3">
          <div className="scada-panel p-2.5 grid grid-cols-2 md:grid-cols-4 gap-2">
            {[
              ["النقدية بالخزينة", position?.cash_on_hand],
              ["النقدية بالبنك", position?.cash_at_bank],
              ["الإجمالي المتاح", position?.total],
            ].map(([l, v]) => (
              <div key={String(l)} className="rounded bg-slate-200 dark:bg-[#0B131D] border border-slate-300 dark:border-[#1E3146] px-2 py-1.5">
                <div className="text-[10px] text-slate-500">{l}</div>
                <div className="font-mono font-extrabold text-emerald-400">{money(Number(v || 0))} ج.م</div>
              </div>
            ))}
            <div className="rounded bg-slate-200 dark:bg-[#0B131D] border border-slate-300 dark:border-[#1E3146] px-2 py-1.5">
              <div className="text-[10px] text-slate-500">آخر تحديث</div>
              <div className="font-mono text-[11px]">{position?.generated_at || "—"}</div>
            </div>
          </div>

          <div className="grid grid-cols-1 lg:grid-cols-2 gap-3">
            <div className="scada-panel">
              <div className="scada-panel-header">
                <span>تسجيل استلام أو صرف نقدية — الطرف المقابل يُحدَّد تلقائياً</span>
                <Wallet className="w-3.5 h-3.5 text-amber-400" />
              </div>
              <form
                className="p-2.5 grid grid-cols-2 gap-2"
                onSubmit={(e) => {
                  e.preventDefault();
                  submitMovement();
                }}
              >
                <label className="space-y-1">
                  <span className="text-[10.5px] text-slate-500">نوع الحركة</span>
                  <select value={mDir} onChange={(e) => setMDir(e.target.value)}
                    className="w-full p-1.5 rounded bg-slate-100 dark:bg-[#0B131D] border border-slate-300 dark:border-[#1E3146]">
                    <option value="RECEIVE">استلام نقدية (داخل)</option>
                    <option value="PAY">صرف نقدية (خارج)</option>
                  </select>
                </label>
                <label className="space-y-1">
                  <span className="text-[10.5px] text-slate-500">طريقة الحركة</span>
                  <select value={mMethod} onChange={(e) => setMMethod(e.target.value)}
                    className="w-full p-1.5 rounded bg-slate-100 dark:bg-[#0B131D] border border-slate-300 dark:border-[#1E3146]">
                    <option value="CASH">خزينة نقدية</option>
                    <option value="BANK">بنك</option>
                  </select>
                </label>
                <label className="space-y-1 col-span-2">
                  <span className="text-[10.5px] text-slate-500">بند الحركة (يحدد الحساب المقابل في القيد)</span>
                  <select value={mCategory} onChange={(e) => setMCategory(e.target.value)}
                    className="w-full p-1.5 rounded bg-slate-100 dark:bg-[#0B131D] border border-slate-300 dark:border-[#1E3146]">
                    {categories.map((c) => (
                      <option key={c.code} value={c.code}>
                        {`${c.name_ar} — حساب ${c.counter_account}`}
                      </option>
                    ))}
                  </select>
                </label>
                <label className="space-y-1">
                  <span className="text-[10.5px] text-slate-500">المبلغ (ج.م)</span>
                  <input type="number" value={mAmount} onChange={(e) => setMAmount(e.target.value)}
                    className="w-full p-1.5 rounded bg-slate-100 dark:bg-[#0B131D] border border-slate-300 dark:border-[#1E3146] font-mono" />
                </label>
                <label className="space-y-1">
                  <span className="text-[10.5px] text-slate-500">البيان (يظهر في كشف الحساب)</span>
                  <input value={mDesc} onChange={(e) => setMDesc(e.target.value)}
                    className="w-full p-1.5 rounded bg-slate-100 dark:bg-[#0B131D] border border-slate-300 dark:border-[#1E3146]" />
                </label>
                <button type="submit" disabled={busy || !canWrite} className="hmi-btn hmi-btn-start col-span-2">
                  <Scale className="w-3.5 h-3.5" /> ترحيل الحركة في قيد واحد
                </button>
                {lastEntry && (
                  <div className="col-span-2 px-2 py-1 rounded bg-emerald-500/10 border border-emerald-500/40 text-[11px] text-emerald-400">
                    {lastEntry.description} — قيد {lastEntry.entry_number} · الطرف المقابل {lastEntry.counter_account}
                  </div>
                )}
              </form>
            </div>

            <div className="scada-panel border-t-2 border-t-emerald-500">
              <div className="scada-panel-header">مطابقة بنكية برقم واحد في نهاية الشهر</div>
              <form
                className="p-2.5 grid grid-cols-2 gap-2"
                onSubmit={(e) => {
                  e.preventDefault();
                  submitReconcile(false);
                }}
              >
                <label className="space-y-1">
                  <span className="text-[10.5px] text-slate-500">رصيد الدفاتر (حساب البنك)</span>
                  <input value={rBook} onChange={(e) => setRBook(e.target.value)} placeholder={String(position?.cash_at_bank ?? "")}
                    className="w-full p-1.5 rounded bg-slate-100 dark:bg-[#0B131D] border border-slate-300 dark:border-[#1E3146] font-mono" />
                </label>
                <label className="space-y-1">
                  <span className="text-[10.5px] text-slate-500">رصيد كشف البنك في آخر الشهر</span>
                  <input value={rStatement} onChange={(e) => setRStatement(e.target.value)}
                    className="w-full p-1.5 rounded bg-slate-100 dark:bg-[#0B131D] border border-slate-300 dark:border-[#1E3146] font-mono" />
                </label>
                <label className="space-y-1 col-span-2">
                  <span className="text-[10.5px] text-slate-500">الشهر (YYYY-MM) — للتوثيق في القيد</span>
                  <input value={rMonth} onChange={(e) => setRMonth(e.target.value)} placeholder="2026-11"
                    className="w-full p-1.5 rounded bg-slate-100 dark:bg-[#0B131D] border border-slate-300 dark:border-[#1E3146] font-mono" />
                </label>
                <button type="submit" disabled={busy || !canWrite} className="hmi-btn hmi-btn-neutral">
                  مقارنة فقط
                </button>
                <button type="button" disabled={busy || !canWrite} className="hmi-btn hmi-btn-amber"
                  onClick={() => submitReconcile(true)}>
                  ترحيل الفرق كتسوية
                </button>
                {rResult && (
                  <div className={`col-span-2 px-2 py-1.5 rounded text-[11px] border ${
                    rResult.matched
                      ? "bg-emerald-500/10 border-emerald-500/40 text-emerald-400"
                      : "bg-amber-500/10 border-amber-500/40 text-amber-400"
                  }`}>
                    {rResult.verdict_ar} — فرق {money(rResult.difference)} ج.م
                    {rResult.posted ? ` · رُحّل القيد ${rResult.adjustment_entry}` : " · لم يُرحَّل شيء"}
                  </div>
                )}
                <div className="col-span-2 text-[10.5px] text-slate-500 leading-relaxed">
                  رقم واحد يكفي: اكتب ما يقوله كشف البنك، والفرق أمام الدفاتر يظهر فوراً مع تفسيره.
                  فإن كان الفرق مصاريف بنكية أو فائدة، اضغط «ترحيل الفرق كتسوية» فيصبح الرصيدان متطابقين
                  ولا يتكرر الفرق الشهر القادم.
                </div>
              </form>
            </div>
          </div>
        </div>
      )}

      {/* ---------------- ASSETS ---------------- */}
      {tab === "assets" && (
        <>
          {register && (
            <div className="grid grid-cols-2 md:grid-cols-5 gap-2">
              {[
                { l: "أصول قائمة", v: register.active_count, t: "text-sky-400" },
                { l: "إجمالي التكلفة", v: money(register.total_cost), t: "text-amber-400" },
                { l: "مجمع الإهلاك", v: money(register.total_accumulated), t: "text-rose-400" },
                { l: "القيمة الدفترية", v: money(register.total_book_value), t: "text-emerald-400" },
                { l: "إهلاك هذا العام", v: money(register.depreciation_this_year), t: "text-slate-100" },
              ].map((k) => (
                <div key={k.l} className="scada-panel p-2.5">
                  <div className="text-[10.5px] text-slate-500">{k.l}</div>
                  <div className={`font-mono font-extrabold text-lg ${k.t}`}>{k.v}</div>
                </div>
              ))}
            </div>
          )}

          <div className="scada-panel">
            <div className="scada-panel-header">
              <span>تسجيل أصل ثابت جديد</span>
              <Building2 className="w-3.5 h-3.5 text-amber-400" />
            </div>
            <div className="p-2.5 grid grid-cols-2 md:grid-cols-6 gap-2">
              <input value={aName} onChange={(e) => setAName(e.target.value)} placeholder="اسم الأصل"
                className="col-span-2 p-1.5 rounded bg-slate-100 dark:bg-[#0B131D] border border-slate-300 dark:border-[#1E3146]" />
              <select value={aCat} onChange={(e) => setACat(e.target.value)}
                className="p-1.5 rounded bg-slate-100 dark:bg-[#0B131D] border border-slate-300 dark:border-[#1E3146]">
                {CATEGORIES.map(([k, v]) => <option key={k} value={k}>{v}</option>)}
              </select>
              <input value={aCost} onChange={(e) => setACost(e.target.value)} placeholder="التكلفة"
                className="p-1.5 rounded bg-slate-100 dark:bg-[#0B131D] border border-slate-300 dark:border-[#1E3146] font-mono" />
              <input value={aSalvage} onChange={(e) => setASalvage(e.target.value)} placeholder="قيمة تخريدية"
                className="p-1.5 rounded bg-slate-100 dark:bg-[#0B131D] border border-slate-300 dark:border-[#1E3146] font-mono" />
              <input value={aLife} onChange={(e) => setALife(e.target.value)} placeholder="العمر (شهر)"
                className="p-1.5 rounded bg-slate-100 dark:bg-[#0B131D] border border-slate-300 dark:border-[#1E3146] font-mono" />
              <input type="date" value={aDate} onChange={(e) => setADate(e.target.value)}
                className="p-1.5 rounded bg-slate-100 dark:bg-[#0B131D] border border-slate-300 dark:border-[#1E3146] font-mono" />
              <button disabled={busy || !canWrite} onClick={createAsset} className="col-span-2 hmi-btn hmi-btn-amber py-1.5 px-3">
                <Building2 className="w-3.5 h-3.5" /> رأسملة الأصل
              </button>
              <div className="col-span-4 flex items-center gap-1.5 text-[10.5px] text-slate-500">
                القيمة التخريدية تُستثنى من الإهلاك، والعمر الافتراضي يُقترح حسب التصنيف — القيد: مدين أصول ثابتة / دائن نقدية
              </div>
            </div>
          </div>

          <div className="scada-panel">
            <div className="scada-panel-header">
              <span>تشغيل إهلاك شهر</span>
              <CalendarClock className="w-3.5 h-3.5 text-sky-400" />
            </div>
            <div className="p-2.5 flex flex-wrap items-end gap-2">
              <label className="space-y-1">
                <span className="text-[10.5px] text-slate-500">السنة</span>
                <input value={depYear} onChange={(e) => setDepYear(e.target.value)}
                  className="w-20 p-1.5 rounded bg-slate-100 dark:bg-[#0B131D] border border-slate-300 dark:border-[#1E3146] font-mono" />
              </label>
              <label className="space-y-1">
                <span className="text-[10.5px] text-slate-500">الشهر</span>
                <input value={depMonth} onChange={(e) => setDepMonth(e.target.value)}
                  className="w-16 p-1.5 rounded bg-slate-100 dark:bg-[#0B131D] border border-slate-300 dark:border-[#1E3146] font-mono" />
              </label>
              <button disabled={busy || !canWrite} onClick={() => runDepreciation(true)} className="hmi-btn hmi-btn-neutral py-1.5 px-2">
                معاينة
              </button>
              <button
                disabled={busy || !canWrite}
                onClick={() => {
                  const total = (register?.assets || [])
                    .filter((a: any) => a.status === "IN_SERVICE")
                    .reduce((acc: number, a: any) => acc + a.monthly_charge, 0);
                  confirmCmd(
                    "تحميل إهلاك الشهر",
                    `سيُرحَّل **قيد واحد مجمّع** بقيمة تقديرية ${money(total)} ج.م لكل الأصول القائمة (بدل قيد لكل ماكينة) — والشهر لا يُحمَّل مرتين أبداً.`,
                    () => runDepreciation(false),
                  );
                }}
                className="hmi-btn hmi-btn-amber py-1.5 px-3"
              >
                <CalendarClock className="w-3.5 h-3.5" /> تحميل الإهلاك
              </button>
              <button
                onClick={() => printDoc("/api/assets/register/print", "سجل الأصول الثابتة", "PLUTO_assets.html")}
                className="hmi-btn hmi-btn-neutral py-1.5 px-2"
              >
                <Printer className="w-3.5 h-3.5" /> طباعة السجل
              </button>
              {depResult && (
                <span className="text-[10.5px] text-slate-400">
                  {depResult.message_ar} {depResult.skipped ? `· تجاهل ${depResult.skipped}` : ""}
                </span>
              )}
            </div>
          </div>

          <div className="scada-panel overflow-hidden">
            <div className="scada-panel-header">
              <span>سجل الأصول</span>
              <Scale className="w-3.5 h-3.5 text-emerald-400" />
            </div>
            <table className="w-full text-[11px]">
              <thead className="bg-slate-100 dark:bg-[#0B131D] text-slate-500">
                <tr>
                  <th className="p-1.5 text-right">الكود</th>
                  <th className="p-1.5 text-right">الأصل</th>
                  <th className="p-1.5 text-right">التصنيف</th>
                  <th className="p-1.5 text-right">التكلفة</th>
                  <th className="p-1.5 text-right">إهلاك شهري</th>
                  <th className="p-1.5 text-right">مجمع الإهلاك</th>
                  <th className="p-1.5 text-right">القيمة الدفترية</th>
                  <th className="p-1.5 text-right">الحالة</th>
                  <th className="p-1.5 text-right">إجراء</th>
                </tr>
              </thead>
              <tbody>
                {(register?.assets || []).map((a: any) => (
                  <tr key={a.id} className="border-t border-slate-200 dark:border-[#1E3146]">
                    <td className="p-1.5 font-mono">{a.asset_code}</td>
                    <td className="p-1.5">{a.name}</td>
                    <td className="p-1.5 text-slate-400">{a.category_ar}</td>
                    <td className="p-1.5 font-mono">{money(a.cost)}</td>
                    <td className="p-1.5 font-mono">{money(a.monthly_charge)}</td>
                    <td className="p-1.5 font-mono text-rose-300">{money(a.accumulated_depreciation)}</td>
                    <td className="p-1.5 font-mono text-emerald-300">{money(a.book_value)}</td>
                    <td className="p-1.5">{a.status_ar}</td>
                    <td className="p-1.5">
                      {a.status !== "DISPOSED" && canWrite && (
                        <button disabled={busy} onClick={() => dispose(a)} className="hmi-btn hmi-btn-stop py-0.5 px-1.5">
                          بيع/استبعاد
                        </button>
                      )}
                    </td>
                  </tr>
                ))}
                {(!register || register.assets.length === 0) && (
                  <tr>
                    <td colSpan={9} className="p-3 text-center text-slate-500">لا توجد أصول مسجلة</td>
                  </tr>
                )}
              </tbody>
            </table>
          </div>
        </>
      )}

      {/* ---------------- BANK ---------------- */}
      {tab === "bank" && (
        <>
          <div className="scada-panel">
            <div className="scada-panel-header">
              <span>الحسابات البنكية والمطابقة</span>
              <Banknote className="w-3.5 h-3.5 text-sky-400" />
            </div>
            <div className="p-2.5 space-y-2">
              <div className="flex flex-wrap items-end gap-2">
                <label className="space-y-1">
                  <span className="text-[10.5px] text-slate-500">الحساب</span>
                  <select value={bankId} onChange={(e) => setBankId(e.target.value)}
                    className="p-1.5 rounded bg-slate-100 dark:bg-[#0B131D] border border-slate-300 dark:border-[#1E3146]">
                    {banks.map((b) => <option key={b.id} value={b.id}>{b.name}</option>)}
                  </select>
                </label>
                <button
                  disabled={!bankId}
                  onClick={async () => {
                    const name = window.prompt("اسم الحساب البنكي (مثال: البنك الأهلي — جاري):", "");
                    if (!name) return;
                    try {
                      const a = await apiPost<any>("/api/bank-accounts", { name });
                      notify(`أُنشئ ${a.code} على حساب الدفاتر ${a.gl_code}`, "success");
                      setBankId(String(a.id));
                      await reloadBank();
                    } catch (e: any) {
                      notify(e.message, "error");
                    }
                  }}
                  className="hmi-btn hmi-btn-neutral py-1.5 px-2"
                >
                  + حساب بنكي
                </button>
                <button disabled={busy || !bankId} onClick={autoMatch} className="hmi-btn hmi-btn-amber py-1.5 px-2">
                  مطابقة آلية
                </button>
                <button
                  disabled={!bankId}
                  onClick={() =>
                    printDoc(
                      `/api/bank-accounts/${bankId}/reconciliation/print${stmtBalance ? `?statement_balance=${stmtBalance}` : ""}`,
                      "مطابقة الحساب البنكي",
                      "PLUTO_bank_reconciliation.html",
                    )
                  }
                  className="hmi-btn hmi-btn-neutral py-1.5 px-2"
                >
                  <Printer className="w-3.5 h-3.5" /> طباعة المطابقة
                </button>
              </div>

              {recon && (
                <div className="grid grid-cols-2 md:grid-cols-5 gap-2">
                  {[
                    { l: "رصيد الدفاتر", v: money(recon.book_balance), t: "text-sky-400" },
                    { l: "رصيد الكشف", v: money(recon.bank_statement_balance), t: "text-amber-400" },
                    { l: "الفرق", v: money(recon.difference), t: recon.difference === 0 ? "text-emerald-400" : "text-rose-400" },
                    { l: "بنود غير مطابقة", v: recon.unmatched_count, t: "text-slate-100" },
                    { l: "الحالة", v: recon.reconciled ? "مطابق" : "يحتاج متابعة", t: recon.reconciled ? "text-emerald-400" : "text-rose-400" },
                  ].map((k) => (
                    <div key={k.l} className="scada-panel p-2.5">
                      <div className="text-[10.5px] text-slate-500">{k.l}</div>
                      <div className={`font-mono font-extrabold text-base ${k.t}`}>{k.v}</div>
                    </div>
                  ))}
                </div>
              )}

              <div className="grid grid-cols-1 lg:grid-cols-2 gap-2">
                <div className="space-y-1">
                  <div className="text-[10.5px] text-slate-500">
                    استيراد كشف الحساب — سطر لكل حركة: <span className="font-mono">التاريخ, البيان, المبلغ</span> (موجب إيداع / سالب سحب)
                  </div>
                  <textarea
                    value={stmtText}
                    onChange={(e) => setStmtText(e.target.value)}
                    rows={6}
                    placeholder={"2026-12-01, تحويل عميل, 50000\n2026-12-01, مصاريف بنك, -250"}
                    className="w-full p-1.5 rounded bg-slate-100 dark:bg-[#0B131D] border border-slate-300 dark:border-[#1E3146] font-mono text-[10.5px]"
                  />
                  <div className="flex items-center gap-1.5">
                    <input value={stmtBalance} onChange={(e) => setStmtBalance(e.target.value)} placeholder="رصيد الكشف"
                      className="w-28 p-1.5 rounded bg-slate-100 dark:bg-[#0B131D] border border-slate-300 dark:border-[#1E3146] font-mono" />
                    <button disabled={busy || !bankId} onClick={importStatement} className="hmi-btn hmi-btn-amber py-1 px-2">
                      استيراد الأسطر
                    </button>
                  </div>
                </div>

                <div className="space-y-1">
                  <div className="text-[10.5px] text-slate-500">البنود غير المطابقة (سبب الفرق)</div>
                  <table className="w-full text-[10.5px]">
                    <thead className="text-slate-500">
                      <tr>
                        <th className="text-right p-1">التاريخ</th>
                        <th className="text-right p-1">البيان</th>
                        <th className="text-right p-1">إيداع</th>
                        <th className="text-right p-1">سحب</th>
                      </tr>
                    </thead>
                    <tbody>
                      {(recon?.unmatched_lines || []).map((l: any) => (
                        <tr key={l.id} className="border-t border-slate-200 dark:border-[#1E3146]">
                          <td className="p-1 font-mono">{l.statement_date}</td>
                          <td className="p-1">{l.description || l.reference || "—"}</td>
                          <td className="p-1 font-mono">{l.deposit ? money(l.deposit) : "—"}</td>
                          <td className="p-1 font-mono">{l.withdrawal ? money(l.withdrawal) : "—"}</td>
                        </tr>
                      ))}
                      {(!recon || recon.unmatched_lines.length === 0) && (
                        <tr>
                          <td colSpan={4} className="p-2 text-center text-emerald-400">
                            لا توجد بنود معلقة — الكشف مطابق للدفاتر
                          </td>
                        </tr>
                      )}
                    </tbody>
                  </table>
                </div>
              </div>
            </div>
          </div>
        </>
      )}

      {/* ---------------- CASH ---------------- */}
      {tab === "cash" && (
        <>
          <div className="scada-panel">
            <div className="scada-panel-header">
              <span>{cashOpen ? "الخزينة المفتوحة" : "فتح خزينة يومية"}</span>
              <Wallet className="w-3.5 h-3.5 text-emerald-400" />
            </div>
            <div className="p-2.5 space-y-2">
              {!cashOpen || !cashSession ? (
                <div className="flex flex-wrap items-end gap-2">
                  <label className="space-y-1">
                    <span className="text-[10.5px] text-slate-500">الرصيد الافتتاحي (عُهدة)</span>
                    <input value={float} onChange={(e) => setFloat(e.target.value)}
                      className="w-28 p-1.5 rounded bg-slate-100 dark:bg-[#0B131D] border border-slate-300 dark:border-[#1E3146] font-mono" />
                  </label>
                  <label className="space-y-1">
                    <span className="text-[10.5px] text-slate-500">الوردية</span>
                    <input value={shift} onChange={(e) => setShift(e.target.value)}
                      className="w-28 p-1.5 rounded bg-slate-100 dark:bg-[#0B131D] border border-slate-300 dark:border-[#1E3146]" />
                  </label>
                  <button disabled={busy || !canWrite} onClick={openCash} className="hmi-btn hmi-btn-amber py-1.5 px-3">
                    <Wallet className="w-3.5 h-3.5" /> فتح الخزينة
                  </button>
                  <span className="text-[10.5px] text-slate-500">
                    تُقرأ الحركات النقدية آلياً من قيود الدفاتر — لا إدخال مزدوج
                  </span>
                </div>
              ) : (
                <>
                  <div className="grid grid-cols-2 md:grid-cols-5 gap-2">
                    {[
                      { l: "عُهدة افتتاحية", v: money(cashSession.opening_float), t: "text-slate-200" },
                      { l: "وارد نقدي", v: money(cashSession.inflow), t: "text-emerald-400" },
                      { l: "منصرف نقدي", v: money(cashSession.outflow), t: "text-rose-400" },
                      { l: "المتوقع بالدرج", v: money(cashSession.expected_cash), t: "text-amber-400" },
                      { l: "الوردية", v: cashSession.shift || "—", t: "text-sky-400" },
                    ].map((k) => (
                      <div key={k.l} className="scada-panel p-2.5">
                        <div className="text-[10.5px] text-slate-500">{k.l}</div>
                        <div className={`font-mono font-extrabold text-base ${k.t}`}>{k.v}</div>
                      </div>
                    ))}
                  </div>
                  <div className="flex flex-wrap items-end gap-2">
                    <label className="space-y-1">
                      <span className="text-[10.5px] text-slate-500">النقدية المعدودة فعلياً</span>
                      <input value={counted} onChange={(e) => setCounted(e.target.value)} placeholder={money(cashSession.expected_cash)}
                        className="w-32 p-1.5 rounded bg-slate-100 dark:bg-[#0B131D] border border-slate-300 dark:border-[#1E3146] font-mono" />
                    </label>
                    <button disabled={busy || !canWrite || counted === ""} onClick={closeCash} className="hmi-btn hmi-btn-amber py-1.5 px-3">
                      <Lock className="w-3.5 h-3.5" /> إقفال الخزينة
                    </button>
                    <button
                      onClick={() => printDoc(`/api/cash/${cashSession.id}/print`, "تقرير الخزينة اليومية", "PLUTO_cash_session.html")}
                      className="hmi-btn hmi-btn-neutral py-1.5 px-2"
                    >
                      <Printer className="w-3.5 h-3.5" /> طباعة الجلسة
                    </button>
                    <span className="text-[10.5px] text-slate-500">
                      الفرق يُرحَّل على حساب 5900 «فروق وعجز الخزينة» — لا يُخفى أبداً
                    </span>
                  </div>
                  <div className="max-h-56 overflow-auto">
                    <table className="w-full text-[10.5px]">
                      <thead className="text-slate-500">
                        <tr>
                          <th className="text-right p-1">القيد</th>
                          <th className="text-right p-1">التاريخ</th>
                          <th className="text-right p-1">البيان</th>
                          <th className="text-right p-1">وارد</th>
                          <th className="text-right p-1">منصرف</th>
                        </tr>
                      </thead>
                      <tbody>
                        {(cashSession.movements || []).map((m: any) => (
                          <tr key={m.id} className="border-t border-slate-200 dark:border-[#1E3146]">
                            <td className="p-1 font-mono">{m.entry_number}</td>
                            <td className="p-1 font-mono">{m.entry_date}</td>
                            <td className="p-1">{m.description}</td>
                            <td className="p-1 font-mono text-emerald-300">{m.in ? money(m.in) : "—"}</td>
                            <td className="p-1 font-mono text-rose-300">{m.out ? money(m.out) : "—"}</td>
                          </tr>
                        ))}
                        {(!cashSession.movements || cashSession.movements.length === 0) && (
                          <tr>
                            <td colSpan={5} className="p-2 text-center text-slate-500">لا حركات نقدية بعد</td>
                          </tr>
                        )}
                      </tbody>
                    </table>
                  </div>
                </>
              )}
            </div>
          </div>

          <div className="scada-panel overflow-hidden">
            <div className="scada-panel-header">
              <span>سجل جلسات الخزينة</span>
              <Scale className="w-3.5 h-3.5 text-sky-400" />
            </div>
            <table className="w-full text-[11px]">
              <thead className="bg-slate-100 dark:bg-[#0B131D] text-slate-500">
                <tr>
                  <th className="p-1.5 text-right">الجلسة</th>
                  <th className="p-1.5 text-right">التاريخ</th>
                  <th className="p-1.5 text-right">الوردية</th>
                  <th className="p-1.5 text-right">متوقع</th>
                  <th className="p-1.5 text-right">معدود</th>
                  <th className="p-1.5 text-right">الفرق</th>
                  <th className="p-1.5 text-right">الحالة</th>
                </tr>
              </thead>
              <tbody>
                {cashHistory.map((c: any) => (
                  <tr key={c.id} className="border-t border-slate-200 dark:border-[#1E3146]">
                    <td className="p-1.5 font-mono">{c.session_number}</td>
                    <td className="p-1.5 font-mono">{c.session_date}</td>
                    <td className="p-1.5">{c.shift || "—"}</td>
                    <td className="p-1.5 font-mono">{money(c.expected_cash)}</td>
                    <td className="p-1.5 font-mono">{money(c.counted_cash)}</td>
                    <td className={`p-1.5 font-mono ${c.variance ? "text-rose-300" : "text-emerald-300"}`}>
                      {money(c.variance)}
                    </td>
                    <td className="p-1.5">{c.status === "OPEN" ? "مفتوحة" : "مقفلة"}</td>
                  </tr>
                ))}
                {cashHistory.length === 0 && (
                  <tr>
                    <td colSpan={7} className="p-3 text-center text-slate-500">لا جلسات سابقة</td>
                  </tr>
                )}
              </tbody>
            </table>
          </div>
        </>
      )}
    </div>
  );
};
