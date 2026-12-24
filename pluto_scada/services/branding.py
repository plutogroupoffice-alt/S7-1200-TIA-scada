"""هوية «بلوتو جروب» الموحّدة — مصدر واحد لرقم التواصل وسطر الحقوق.

كل طبعة في النظام (تقارير الإنتاج، الحسابات، كشوف العملاء، تذاكر الباتشات) تأخذ
ترويسة المصنع من إعدادات النظام، لكن **سطر التطوير** ثابت لا يتغيّر: هو دعاية
بلوتو جروب نفسها. لذلك مكانه هنا مرة واحدة، بدل أن يُكتب بيد في كل قالب.

يُستخدم من: ``report_service`` · ``finance_report_service`` · ``party_statement``
(وبالطبع الشاشات في الواجهة الأمامية لها نفس الثوابت في ``api.ts``).
"""

from __future__ import annotations

#: رقم التواصل/الدعم الظاهر في كل طبعة وشاشة
PLUTO_SALES_PHONE = "01004842551"

#: نفس الرقم متّصلاً كما يُطبع (لا فواصل حتى لا يتبع اتجاه السطر العربي)
PLUTO_SALES_PHONE_DISPLAY = "01004842551"

#: سنة الحقوق المطبوعة
PLUTO_COPYRIGHT_YEAR = "2026"

#: اسم الشركة المطوّرة
PLUTO_COMPANY = "Pluto Group"

#: الشعار الكامل (مونوجرام + اسم + تاجلاين) — للشاشات الكبيرة
PLUTO_LOGO_SRC = "/pluto-group-logo.png"

#: العلامة المفردة (PG) — تُطبع صغيرة في فوتر الورق بدل الحرف P، وتُقرأ عند 14px
PLUTO_LOGO_MARK_SRC = "/pluto-mark.png"

#: السطر الإنجليزي كما يُطبع في الفوتر
CREDIT_LINE = f"Developed by {PLUTO_COMPANY} · {PLUTO_SALES_PHONE} · © {PLUTO_COPYRIGHT_YEAR}"

#: السطر العربي للمستخدم النهائي
CREDIT_LINE_AR = f"تطوير {PLUTO_COMPANY} — للدعم والمبيعات: {PLUTO_SALES_PHONE_DISPLAY}"


#: أيقونة هاتف صغيرة (SVG مضمّن) — تُرسم بجانب الرقم في كل طبعة بدون خطوط أيقونات
PHONE_ICON_SVG = (
    '<svg class="pi" width="9" height="9" viewBox="0 0 24 24" fill="none" stroke="currentColor" '
    'stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">'
    '<path d="M22 16.92v3a2 2 0 0 1-2.18 2 19.79 19.79 0 0 1-8.63-3.07 19.5 19.5 0 0 1-6-6 '
    '19.79 19.79 0 0 1-3.07-8.67A2 2 0 0 1 4.11 2h3a2 2 0 0 1 2 1.72 12.84 12.84 0 0 0 .7 2.81 '
    '2 2 0 0 1-.45 2.11L8.09 9.91a16 16 0 0 0 6 6l1.27-1.27a2 2 0 0 1 2.11-.45 12.84 12.84 0 0 0 '
    '2.81.7A2 2 0 0 1 22 16.92z"/></svg>'
)


def credit_css(accent: str = "#F59E0B") -> str:
    """CSS سطر الحقوق: خطّ صغير على الشاشة، وأصغر منه في الطباعة مع تثبيت أسفل كل صفحة."""
    return f"""
  .pluto-credit {{ margin-top: 16px; padding-top: 7px; border-top: 1px solid #E2E8F0;
                   display: flex; align-items: center; justify-content: space-between; gap: 10px;
                   font-size: 9.5px; color: #94A3B8; }}
  .pluto-credit .mark {{ display: inline-flex; align-items: center; gap: 6px; font-weight: 800; color: #032E47; }}
  .pluto-credit .mark img {{ width: 18px; height: 18px; object-fit: contain; }}
  .pluto-credit .tel {{ font-family: "JetBrains Mono", monospace; unicode-bidi: isolate; color: #032E47;
                        font-weight: 800; letter-spacing: .04em; white-space: nowrap; }}
  .pluto-credit .tel .pi {{ vertical-align: -1px; margin-inline-end: 3px; }}
  @media print {{
    /* هوامش الصفحة = 0 حتى لا يطبع المتصفح عنوان URL أو رقم الصفحة على الورقة */
    body {{ padding-bottom: 20mm; }}
    .pluto-credit {{ position: fixed; left: var(--credit-inset, 10mm); right: var(--credit-inset, 10mm);
                     bottom: 7mm; margin: 0;
                     padding-top: 2mm; background: #fff; border-top: 1px solid #CBD5E1;
                     font-size: 7.5pt; color: #475569; }}
    .pluto-credit .mark img {{ width: 14px; height: 14px; }}
  }}
"""


def credit_html(lang: str = "ar") -> str:
    """سطر الحقوق كـ HTML — يظهر مرة أسفل الصفحة على الشاشة، وأسفل كل صفحة عند الطباعة."""
    ar = (lang or "ar").lower() != "en"
    if ar:
        left = f"<span class='mark'><img src='{PLUTO_LOGO_MARK_SRC}' alt='PLUTO' /> {PLUTO_COMPANY}</span>"
        mid = f"<span>للدعم والمبيعات: <span class='tel'>{PHONE_ICON_SVG}{PLUTO_SALES_PHONE_DISPLAY}</span></span>"
        right = f"<span dir='ltr'>Developed by {PLUTO_COMPANY} · {PLUTO_SALES_PHONE} · © {PLUTO_COPYRIGHT_YEAR}</span>"
    else:
        left = f"<span class='mark'><img src='{PLUTO_LOGO_MARK_SRC}' alt='PLUTO' /> {PLUTO_COMPANY}</span>"
        mid = f"<span>Sales &amp; support: <span class='tel'>{PHONE_ICON_SVG}{PLUTO_SALES_PHONE_DISPLAY}</span></span>"
        right = f"<span>Developed by {PLUTO_COMPANY} · {PLUTO_SALES_PHONE} · © {PLUTO_COPYRIGHT_YEAR}</span>"
    return f"""
<div class="pluto-credit">
  {left}
  {mid}
  {right}
</div>"""
