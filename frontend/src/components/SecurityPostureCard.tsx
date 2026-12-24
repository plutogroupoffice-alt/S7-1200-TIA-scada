import React, { useEffect, useState } from "react";
import { apiGet } from "../api";
import { ShieldCheck, ShieldAlert, RefreshCw } from "lucide-react";

/**
 * بطاقة «حالة أمن كلمات المرور» — أرقام حقيقية من الخادم، لا ادعاءات.
 * كل ما تعرضه يقيس شيئاً موجوداً فعلاً في قاعدة البيانات أو في ملفات التركيب.
 */

type Finding = {
  severity: "critical" | "high" | "medium" | "info" | string;
  code: string;
  message_ar: string;
  action_ar: string;
};

type Status = {
  score: number;
  grade_ar: string;
  users_total: number;
  users_on_scrypt: number;
  users_on_legacy_hash: string[];
  default_password_accounts: string[];
  shared_password_groups: string[][];
  reversible_vault_present: boolean;
  hash_algorithm: string;
  secret_protection: string;
  secret_file_mode: string | null;
  findings: Finding[];
  statement_ar: string;
};

const SEV_STYLE: Record<string, { color: string; label: string }> = {
  critical: { color: "var(--danger)", label: "حرج" },
  high: { color: "var(--warn)", label: "مرتفع" },
  medium: { color: "var(--warn)", label: "متوسط" },
  info: { color: "var(--text-muted)", label: "معلومة" },
};

export const SecurityPostureCard: React.FC<{ notify: (m: string, k?: "success" | "error" | "info") => void }> = ({
  notify,
}) => {
  const [st, setSt] = useState<Status | null>(null);
  const [busy, setBusy] = useState(false);

  const load = async () => {
    setBusy(true);
    try {
      setSt(await apiGet<Status>("/api/system/security-status"));
    } catch {
      setSt(null); // الصلاحية أو الخادم غير متاح — لا نعرض أرقاماً وهمية
    } finally {
      setBusy(false);
    }
  };

  useEffect(() => {
    load();
  }, []);

  // 2.9.3 — شكل غير متوقّع من الخادم (أو استجابة واجهة وسيطة) كان يُسقِط الصفحة كلها
  if (!st || typeof st.score !== "number") {
    return (
      <div className="scada-panel p-3 text-[11px] text-slate-400">
        {busy ? "جارٍ قياس حالة الأمن…" : "حالة الأمن غير متاحة الآن (صلاحية user.manage مطلوبة)."}
      </div>
    );
  }

  const ok = st.score >= 90;
  const color = ok ? "var(--ok)" : st.score >= 70 ? "var(--warn)" : "var(--danger)";

  return (
    <div className="scada-panel overflow-hidden">
      <div className="scada-panel-header">
        <span className="flex items-center gap-1.5">
          {ok ? <ShieldCheck className="w-4 h-4" aria-hidden /> : <ShieldAlert className="w-4 h-4" aria-hidden />}
          حالة أمن كلمات المرور
        </span>
        <button onClick={load} disabled={busy} className="hmi-btn hmi-btn-neutral py-1 px-2.5 text-[11px]">
          <RefreshCw className={`w-3 h-3 ${busy ? "animate-spin" : ""}`} aria-hidden />
          إعادة القياس
        </button>
      </div>

      <div className="p-3 space-y-3">
        <div className="flex flex-wrap items-center gap-3">
          <div
            className="rounded-xl px-3 py-2 font-mono font-extrabold text-[20px]"
            style={{
              color,
              background: `color-mix(in srgb, ${color} 12%, transparent)`,
              border: `1px solid color-mix(in srgb, ${color} 40%, var(--line))`,
            }}
          >
            {st.score}/100
          </div>
          <div className="text-[12px] font-bold" style={{ color }}>
            {st.grade_ar}
          </div>
          <div className="text-[11px] text-slate-400 leading-5">
            {st.users_on_scrypt}/{st.users_total} حساب على scrypt · الخوارزمية: {st.hash_algorithm}
          </div>
        </div>

        <div className="grid grid-cols-1 sm:grid-cols-3 gap-2 text-[11px]">
          <div className="rounded-lg px-2.5 py-2" style={{ border: "1px solid var(--line)" }}>
            <div className="text-slate-400">حماية مفتاح التوقيع</div>
            <div className="font-bold leading-5">{st.secret_protection}</div>
          </div>
          <div className="rounded-lg px-2.5 py-2" style={{ border: "1px solid var(--line)" }}>
            <div className="text-slate-400">خزنة قابلة للفك</div>
            <div className="font-bold" style={{ color: st.reversible_vault_present ? "var(--danger)" : "var(--ok)" }}>
              {st.reversible_vault_present ? "موجودة — يجب حذفها" : "غير موجودة"}
            </div>
          </div>
          <div className="rounded-lg px-2.5 py-2" style={{ border: "1px solid var(--line)" }}>
            <div className="text-slate-400">كلمات افتراضية</div>
            <div
              className="font-bold"
              style={{ color: st.default_password_accounts.length ? "var(--danger)" : "var(--ok)" }}
            >
              {st.default_password_accounts.length
                ? st.default_password_accounts.join("، ")
                : "لا توجد — كل الحسابات بكلمات مخصصة"}
            </div>
          </div>
        </div>

        {st.findings.length === 0 ? (
          <div className="text-[11.5px] leading-6" style={{ color: "var(--ok)" }}>
            لا ملاحظات مفتوحة: كل حساب على بصمة scrypt، لا خزنة، ولا كلمات افتراضية.
          </div>
        ) : (
          <ul className="space-y-1.5">
            {st.findings.map((f) => {
              const sty = SEV_STYLE[f.severity] ?? SEV_STYLE.info;
              return (
                <li key={f.code} className="rounded-lg px-2.5 py-2 text-[11px]" style={{ border: "1px solid var(--line)" }}>
                  <div className="font-bold" style={{ color: sty.color }}>
                    [{sty.label}] {f.message_ar}
                  </div>
                  <div className="text-slate-400 leading-5 mt-0.5">{f.action_ar}</div>
                </li>
              );
            })}
          </ul>
        )}

        <div className="text-[10.5px] leading-6" style={{ color: "var(--text-muted)" }}>
          {st.statement_ar}
        </div>
      </div>
    </div>
  );
};
