import React from "react";

/**
 * 2.11.2 — حائط أمان للواجهة: شاشة بيضاء قابلة للاسترجاع بدل تطبيق ميت.
 *
 * ما حدث فعلاً: خطأ في تصيير مكوّن واحد (مثلاً مستند أو ورقة تُفتح من زر) كان
 * يُسقط **شجرة React كلها**، فيرى المشغّل صفحة بيضاء لا زر فيها ولا شريط جانبي
 * ولا طريقة للرجوع — على جهاز غرفة تحكم بلا لوحة مفاتيح ظاهرة.
 *
 * هذا الحائط لا يُخفي العطل: يعرض رسالته واسم المكوّن للمراجعة، ويعطي زرّين
 * للخروج بأمان (إعادة تحميل الشاشة، والعودة إلى الجذر `/`).
 *
 * التصميم:
 *   • `componentDidCatch` يُسجّل الخطأ في console فقط — لا طلب شبكة ولا تقارير
 *     خارجية، فالجهاز قد يكون معزولاً عن الإنترنت.
 *   • الرسالة عربية أولاً وبها الرمز التقني أسفلها، لأن من يقرأها مشغّل خط.
 */
interface State {
  error: Error | null;
  info: string | null;
}

export class ErrorBoundary extends React.Component<{ children: React.ReactNode }, State> {
  state: State = { error: null, info: null };

  static getDerivedStateFromError(error: Error): Partial<State> {
    return { error };
  }

  componentDidCatch(error: Error, info: React.ErrorInfo) {
    // المراجعة التقنية: المكدّس الكامل في وحدة تحكم المتصفح (F12) — لا يُرسل لأي جهة.
    // eslint-disable-next-line no-console
    console.error("[PLUTO UI] تصيير فاشل:", error, info?.componentStack || "");
    this.setState({ info: info?.componentStack || null });
  }

  private reload = () => {
    try {
      window.location.reload();
    } catch {
      /* ignore */
    }
  };

  private goHome = () => {
    try {
      // العودة للجذر تُعيد بناء الشجرة من جديد بلا حالة عالقة
      window.location.assign("/");
    } catch {
      /* ignore */
    }
  };

  render() {
    const { error, info } = this.state;
    if (!error) return this.props.children;
    return (
      <div
        dir="rtl"
        style={{
          minHeight: "100vh",
          display: "flex",
          alignItems: "center",
          justifyContent: "center",
          padding: 24,
          background: "#071019",
          color: "#E2E8F0",
          fontFamily: "Cairo, Arial, sans-serif",
        }}
      >
        <div
          style={{
            maxWidth: 720,
            width: "100%",
            border: "2px solid #7C2D12",
            borderRadius: 12,
            background: "#0B1622",
            padding: 20,
          }}
        >
          <div style={{ fontSize: 18, fontWeight: 900, color: "#FDBA74", marginBottom: 8 }}>
            توقف عرض الشاشة — بيانات المصنع سليمة
          </div>
          <p style={{ fontSize: 13, lineHeight: 1.8, margin: "0 0 12px" }}>
            حدث خطأ في عرض هذه النافذة فقط. الخط والـ PLC يعملان، ولم يُرسل أي أمر ولم يُحفظ أي شيء.
            اضغط «إعادة تحميل الشاشة»، وإن تكرر الخطأ فارجع إلى الرئيسية وأبلغ مسؤول النظام بالتفاصيل أدناه.
          </p>
          <div
            style={{
              fontFamily: "JetBrains Mono, monospace",
              fontSize: 11,
              direction: "ltr",
              textAlign: "left",
              background: "#050B12",
              border: "1px solid #1E3146",
              borderRadius: 8,
              padding: 10,
              maxHeight: 220,
              overflow: "auto",
              whiteSpace: "pre-wrap",
              color: "#94A3B8",
            }}
          >
            {String(error?.message || error)}
            {info ? `\n${info.split("\n").slice(0, 8).join("\n")}` : ""}
          </div>
          <div style={{ display: "flex", gap: 8, marginTop: 14 }}>
            <button
              onClick={this.reload}
              style={{
                background: "#0E7490",
                color: "#fff",
                border: 0,
                borderRadius: 8,
                padding: "8px 16px",
                fontWeight: 800,
                cursor: "pointer",
              }}
            >
              إعادة تحميل الشاشة
            </button>
            <button
              onClick={this.goHome}
              style={{
                background: "#1E293B",
                color: "#E2E8F0",
                border: "1px solid #334155",
                borderRadius: 8,
                padding: "8px 16px",
                fontWeight: 800,
                cursor: "pointer",
              }}
            >
              العودة إلى الرئيسية
            </button>
          </div>
        </div>
      </div>
    );
  }
}
