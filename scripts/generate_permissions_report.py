"""
Generate the Arabic Word document «دليل صلاحيات المستخدمين ونطاق الرؤية والطباعة».

The document is data-driven: it is built from the live RBAC tables
(pluto_scada/security.py) and the report scopes (pluto_scada/api/report_routes.py),
so it can be regenerated whenever a permission is added or moved between roles:

    .venv/bin/python scripts/generate_permissions_report.py
"""

from __future__ import annotations

import sys
from datetime import date
from pathlib import Path

from docx import Document
from docx.enum.section import WD_ORIENT
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt, RGBColor

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from pluto_scada.api.report_routes import PRINT_PERMISSION_SCOPE, REPORT_PERMISSION_SCOPE  # noqa: E402
from pluto_scada.security import PERMISSIONS, ROLE_DEFINITIONS  # noqa: E402
from pluto_scada.services.report_service import REPORT_CATALOG  # noqa: E402

OUT_PATH = REPO_ROOT / "docs" / "PLUTO_USER_PERMISSIONS_AR.docx"

NAVY = RGBColor(0x03, 0x2E, 0x47)
AMBER = RGBColor(0xB4, 0x53, 0x09)
GREY = RGBColor(0x55, 0x5F, 0x6B)

SHEETS = [
    ("F1", "شاشة الخط الحية P&ID"),
    ("F2", "الإنتاج وسجل الباتشات"),
    ("F3", "التركيبات والحاسبة"),
    ("F4", "المخازن والبسكول والتسليم"),
    ("F5", "الإنذارات والتقارير"),
    ("F6", "هندسة الـ PLC وإدارة النظام"),
]

PERM_LABEL = {code: ar for code, ar, _en in PERMISSIONS}

# What each role actually sees / never sees, in operator language.
VISIBILITY: dict[str, dict[str, str]] = {
    "admin": {
        "sees": "إدارة النظام والمستخدمين والصلاحيات وإعداد اتصال الـ PLC والنسخ الاحتياطي وسجل المراجعة، وكل التقارير للقراءة.",
        "hides": "لا ينفّذ أعمال المصنع بيده: لا يحرّك مخزوناً ولا يُسعّر خامة ولا يُصدر أمر تشغيل ولا يُدخل مالاً — وهذا مقصود (فصل الصلاحيات).",
    },
    "manager": {
        "sees": "كل شاشات المصنع للقراءة، والتركيبات وأوامر التشغيل والإشراف على التنفيذ والتقارير المالية والإنتاجية والطباعة الكاملة.",
        "hides": "لا يدخل مالاً بيده (لا فواتير بيع ولا مصروفات) ولا يحرّك المخزون فعلياً ولا يعدّل إعدادات النظام أو الحسابات.",
    },
    "accountant": {
        "sees": "العملاء والموردون، الفواتير والتحصيل والمرتجعات، المشتريات وتسعير الخامات، الخزينة والأصول، التقارير والإقفال المالي.",
        "hides": "لا يلمس الإسكادا ولا يضبط نقاط التشغيل ولا يحرّك المخزون ولا يُفرج أمراً للخط.",
    },
    "warehouse": {
        "sees": "الخامات والجرد والاستلام والصرف، المنتج النهائي والتسليم، قطع الغيار، كشوف حركة الخامات وتقارير المخزون.",
        "hides": "لا يسعّر الخامات ولا يرى المصروفات ولا الأرباح ولا يلمس الإسكادا أو إعدادات النظام.",
    },
    "operator": {
        "sees": "شاشة الخط الحية، الباتشات وتذاكر الوزن، الإنذارات، الإضافات اليدوية، وتنفيذ الأمر المعتمد وإفراجه للخط.",
        "hides": "لا يُصدر أمر تشغيل ولا يعدّل تركيبة ولا يرى مالاً ولا مخزوناً إدارياً ولا إعدادات النظام.",
    },
}


def _rtl(paragraph):
    p_pr = paragraph._p.get_or_add_pPr()
    bidi = OxmlElement("w:bidi")
    p_pr.append(bidi)
    return paragraph


def _style_run(run, size=10, bold=False, color=None, font="Arial"):
    run.font.size = Pt(size)
    run.font.bold = bold
    run.font.name = font
    if color is not None:
        run.font.color.rgb = color
    r_pr = run._element.get_or_add_rPr()
    r_fonts = r_pr.find(qn("w:rFonts"))
    if r_fonts is None:
        r_fonts = OxmlElement("w:rFonts")
        r_pr.append(r_fonts)
    r_fonts.set(qn("w:cs"), font)
    r_fonts.set(qn("w:ascii"), font)
    r_fonts.set(qn("w:hAnsi"), font)
    rtl = OxmlElement("w:rtl")
    r_pr.append(rtl)
    sz_cs = OxmlElement("w:szCs")
    sz_cs.set(qn("w:val"), str(int(size * 2)))
    r_pr.append(sz_cs)
    return run


def para(doc, text="", size=10, bold=False, color=None, align=WD_ALIGN_PARAGRAPH.RIGHT, space_after=2):
    p = doc.add_paragraph()
    _rtl(p)
    p.alignment = align
    p.paragraph_format.space_after = Pt(space_after)
    p.paragraph_format.space_before = Pt(0)
    if text:
        _style_run(p.add_run(text), size=size, bold=bold, color=color)
    return p


def heading(doc, text, size=13):
    p = para(doc, text, size=size, bold=True, color=NAVY, space_after=3)
    p.paragraph_format.space_before = Pt(6)
    return p


def bullet(doc, text, size=9.5):
    p = doc.add_paragraph(style="List Bullet")
    _rtl(p)
    p.alignment = WD_ALIGN_PARAGRAPH.RIGHT
    p.paragraph_format.space_after = Pt(1)
    p.paragraph_format.right_indent = Cm(0.3)
    _style_run(p.add_run(text), size=size)
    return p


def _shade(cell, hex_color):
    tc_pr = cell._tc.get_or_add_tcPr()
    shd = OxmlElement("w:shd")
    shd.set(qn("w:val"), "clear")
    shd.set(qn("w:fill"), hex_color)
    tc_pr.append(shd)


def table(doc, headers, rows, widths=None, size=9, header_fill="032E47"):
    t = doc.add_table(rows=1, cols=len(headers))
    t.style = "Table Grid"
    t.alignment = WD_TABLE_ALIGNMENT.CENTER
    tbl_pr = t._tbl.tblPr
    bidi = OxmlElement("w:bidiVisual")
    tbl_pr.append(bidi)

    hdr = t.rows[0].cells
    for i, h in enumerate(headers):
        hdr[i].text = ""
        p = hdr[i].paragraphs[0]
        _rtl(p)
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        p.paragraph_format.space_after = Pt(0)
        _style_run(p.add_run(h), size=size, bold=True, color=RGBColor(0xFF, 0xFF, 0xFF))
        _shade(hdr[i], header_fill)

    for r in rows:
        cells = t.add_row().cells
        for i, val in enumerate(r):
            cells[i].text = ""
            p = cells[i].paragraphs[0]
            _rtl(p)
            p.alignment = WD_ALIGN_PARAGRAPH.CENTER if i else WD_ALIGN_PARAGRAPH.RIGHT
            p.paragraph_format.space_after = Pt(0)
            _style_run(p.add_run(str(val)), size=size)

    if widths:
        for row in t.rows:
            for idx, w in enumerate(widths):
                row.cells[idx].width = Cm(w)
    return t


def build() -> Path:
    doc = Document()

    section = doc.sections[0]
    section.orientation = WD_ORIENT.PORTRAIT
    section.page_width, section.page_height = Cm(21.0), Cm(29.7)
    section.left_margin = section.right_margin = Cm(1.4)
    section.top_margin = section.bottom_margin = Cm(1.3)

    style = doc.styles["Normal"]
    style.font.name = "Arial"
    style.font.size = Pt(10)
    style.paragraph_format.space_after = Pt(2)

    # ------------------------------------------------------------------ cover
    para(doc, "مصنع بلوتو للأعلاف والمركزات — PLUTO FEED MILL", size=9, color=GREY)
    para(doc, "دليل صلاحيات المستخدمين ونطاق الرؤية والطباعة", size=18, bold=True, color=NAVY, space_after=2)
    para(
        doc,
        "وثيقة مرجعية تشغيلية · نظام PLUTO SCADA & MES · خط الخلط والتنسيب LINE-01 (Siemens S7-1200)",
        size=9.5,
        color=GREY,
    )
    para(doc, f"تاريخ الإصدار: {date.today().isoformat()}   |   عدد الأدوار: {len(ROLE_DEFINITIONS)}   |   عدد الصلاحيات: {len(PERMISSIONS)}", size=9, color=GREY)

    heading(doc, "1) كيف يعمل النظام — من الدخول إلى الطباعة")
    for i, step in enumerate(
        [
            "كل موظف يدخل باسم مستخدم وكلمة مرور خاصة به؛ لا توجد حسابات مشتركة.",
            "كل حساب مرتبط بدور وظيفي واحد فقط من الأدوار الخمسة المعتمدة.",
            "الدور يحدد الصلاحيات: أي شاشة تُفتح، وأي زر يعمل، وأي بيانات مالية تظهر.",
            "الشاشات التي لا يملك صاحبها صلاحيتها لا تظهر له في شريط التبويبات أصلاً، ولو طلبها من الرابط ترفضها الخدمة.",
            "داخل كل شاشة تُفلتر البيانات: الحقول المالية تُخفى لمن لا يملك صلاحيتها، والقراءات تظهر «---» عند فقد الاتصال بوحدة التحكم.",
            "الطباعة صلاحية مستقلة عن العرض: يمكن أن يرى الموظف التقرير على الشاشة ولا يستطيع طباعته أو تصديره Excel/PDF.",
            "كل إجراء حسّاس (تغيير صلاحية، عرض كلمة مرور، تغيير وزن باتشة، كتابة على الـ PLC) يُسجَّل في سجل مراجعة غير قابل للتعديل باسم المنفذ ووقت التنفيذ.",
        ],
        start=1,
    ):
        bullet(doc, f"{i}. {step}")

    para(doc, "دليل الرموز:  ✔ = متاح بالكامل   |   ◐ = عرض فقط بدون تعديل   |   ✖ = محجوب تماماً   |   — = لا ينطبق", size=9, color=GREY, space_after=4)

    # ------------------------------------------------------- module matrix
    heading(doc, "2) مصفوفة الأدوار × الشاشات × صلاحية الطباعة")
    rows = []
    for r in ROLE_DEFINITIONS:
        perms = set(r["permissions"])
        cells = [r["name_ar"]]
        for key, _title in SHEETS:
            if key == "F1":
                cells.append("✔" if "scada.control" in perms else ("◐" if "scada.view" in perms else "✖"))
            elif key == "F2":
                cells.append("✔" if ("workorder.dispatch" in perms) else ("◐" if ("batch.view" in perms or "workorder.view" in perms) else "✖"))
            elif key == "F3":
                cells.append("◐" if ("recipe.view" in perms and "recipe.manage" not in perms) else ("✔" if "recipe.manage" in perms else "✖"))
            elif key == "F4":
                cells.append("✔" if "inventory.manage" in perms else ("◐" if "inventory.view" in perms else "✖"))
            elif key == "F5":
                cells.append("✔" if "report.view" in perms else ("◐" if "alarm.view" in perms else "✖"))
            else:
                cells.append("✔" if ({"plc.configure", "user.manage", "system.settings"} & perms) else ("◐" if "equipment.manage" in perms else "✖"))
        prints = sorted({p.split(".")[1] for p in perms if p.startswith("print.")})
        labels = {"production": "إنتاج", "inventory": "مخازن", "financial": "مالية", "batch_ticket": "تذاكر وزن"}
        cells.append("كاملة" if len(prints) == 4 else ("، ".join(labels.get(x, x) for x in prints) if prints else "✖"))
        rows.append(cells)

    table(doc, ["الدور الوظيفي"] + [f"{k}" for k, _ in SHEETS] + ["الطباعة"], rows, widths=[3.4, 1.1, 1.1, 1.1, 1.1, 1.1, 1.1, 4.4], size=8.5)
    para(doc, "F1 شاشة الخط الحية · F2 الإنتاج والباتشات · F3 التركيبات · F4 المخازن · F5 الإنذارات والتقارير · F6 هندسة PLC والإدارة", size=8, color=GREY, space_after=5)

    # --------------------------------------------------- per-role visibility
    heading(doc, "3) ماذا يرى كل دور — وماذا لا يرى")
    table(
        doc,
        ["الدور", "ما يراه ويستطيع عمله", "ما لا يظهر له"],
        [[r["name_ar"], VISIBILITY[r["code"]]["sees"], VISIBILITY[r["code"]]["hides"]] for r in ROLE_DEFINITIONS],
        widths=[3.6, 8.2, 6.4],
        size=8,
    )

    # --------------------------------------------------------- print rights
    heading(doc, "4) صلاحيات الطباعة والتصدير (Excel / PDF / طباعة A4)")
    table(
        doc,
        ["الصلاحية", "معناها", "من يملكها"],
        [
            [
                "print.production",
                "طباعة وتصدير تقارير الإنتاج والجودة والأعطال",
                "، ".join(r["name_ar"].split(" (")[0] for r in ROLE_DEFINITIONS if "print.production" in r["permissions"]) or "لا أحد",
            ],
            [
                "print.inventory",
                "طباعة وتصدير تقارير المخازن والتوريد والتسليم",
                "، ".join(r["name_ar"].split(" (")[0] for r in ROLE_DEFINITIONS if "print.inventory" in r["permissions"]) or "لا أحد",
            ],
            [
                "print.financial",
                "طباعة وتصدير التقارير المالية والتكاليف",
                "، ".join(r["name_ar"].split(" (")[0] for r in ROLE_DEFINITIONS if "print.financial" in r["permissions"]) or "لا أحد",
            ],
            [
                "print.batch_ticket",
                "طباعة تذكرة وزن الباتشة من شاشة الإنتاج",
                "، ".join(r["name_ar"].split(" (")[0] for r in ROLE_DEFINITIONS if "print.batch_ticket" in r["permissions"]) or "لا أحد",
            ],
        ],
        widths=[3.6, 6.6, 8.0],
        size=8.5,
    )
    para(doc, "قاعدة الحماية: أي محاولة تصدير خارج هذه الصلاحيات تُرفض من الخدمة نفسها برسالة عربية، وليس بإخفاء الزر فقط.", size=8.5, color=GREY, space_after=4)

    # ------------------------------------------------------- reports matrix
    heading(doc, "5) التقارير الـ 18 — من يعرضها ومن يطبعها")
    role_short = {r["code"]: r["name_ar"].split(" (")[0] for r in ROLE_DEFINITIONS}
    rows = []
    for rep in REPORT_CATALOG:
        code = rep["code"]
        viewers = [role_short[r["code"]] for r in ROLE_DEFINITIONS if any(p in r["permissions"] for p in REPORT_PERMISSION_SCOPE.get(code, ()))]
        printers = [role_short[r["code"]] for r in ROLE_DEFINITIONS if any(p in r["permissions"] for p in PRINT_PERMISSION_SCOPE.get(code, ()))]
        rows.append([rep["ar"], "، ".join(viewers) or "لا أحد", "، ".join(printers) or "لا أحد"])
    table(doc, ["التقرير", "يعرضه", "يطبعه / يصدّره"], rows, widths=[5.2, 6.4, 6.6], size=7.8)

    heading(doc, "6) تعديل الصلاحيات لاحقاً")
    for t in [
        "طلب إضافة صلاحية أو نقلها بين الأدوار يُنفَّذ بتعديل جدول الأدوار في النظام، ثم إعادة توليد هذا الملف تلقائياً من نفس الجداول حتى يبقى مطابقاً للواقع.",
        "لا تُمنح الصلاحيات لحساب فردي، بل للدور الوظيفي؛ تغيير دور المستخدم يسحب صلاحياته القديمة فوراً عند أول دخول.",
        "أي تعديل يُسجَّل في سجل المراجعة (من عدّل، من إلى، ومتى) للحفاظ على أثر تدقيقي كامل.",
        "نسخة PDF/طباعة من هذه الوثيقة متاحة من مركز التقارير بعد اعتماد التعديلات.",
    ]:
        bullet(doc, t, size=9)

    OUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    doc.save(OUT_PATH)
    return OUT_PATH


if __name__ == "__main__":
    path = build()
    print(f"written: {path}")
