"""الإعدادات المتقدمة لشاشة الخط الحية — نفس مفاتيح شاشة الـ HMI بلا تكرار.

السبب: شاشة الـ HMI (Kinco) فيها كل مفاتيح الكنترول (قطبية الحمايات، الوزن التكراري،
نظام الباتشات، تفعيل الزيت، عدادات، تصفير، حساسات...)، وكانت شاشة الخط الحية تعرض
جزءاً منها فقط وبأسماء مختلفة. هذه الوحدة هي **مصدر واحد** لكتالوج إعدادات المشغّل:
اسم عربي، شرح، وحدة، حدود، ونوع العنصر (مفتاح / رقم / زر لحظي / عرض / حساس).

الواجهة ترسم هذا الكتالوج كما هو، والقيم الحية تأتي من `plcState.values` — فلا يُكتب
اسم إعداد في الواجهة ولا يتكرر سوى في مكان واحد.
"""

from __future__ import annotations

from typing import Any

# نوع العنصر:
#   toggle — مفتاح ثابت محفوظ (BOOL RW) بوضعين
#   number — إعداد رقمي (DINT/INT RW) يُكتب ويُقرأ للتأكيد
#   action — زر لحظي (BOOL RW) يُطلق نبضة واحدة
#   stat   — عرض للقراءة فقط (عداد/حالة)
#   sensor — دخل مادي للقراءة فقط، ويمكن ربطه بخيار تفعيل

OPERATOR_SETTINGS_GROUPS: list[dict[str, Any]] = [
    {
        "key": "batch",
        "title_ar": "نظام الباتشات",
        "hint_ar": "عدّاد الباتشات والتفعيل التكميلي وتتابع التشغيل اليدوي — نفس مفاتيح شاشة الـ HMI.",
        "items": [
            {
                "kind": "toggle",
                "symbol": "CFG_SGL_BCH",
                "label_ar": "نظام الباتشات",
                "off_ar": "تشغيل مستمر",
                "on_ar": "بعدد محدد",
                "hint_ar": "عند التفعيل يتوقف الخط تلقائياً بعد تنفيذ العدد المطلوب.",
            },
            {
                "kind": "number",
                "symbol": "REQ_BATCH_SP",
                "label_ar": "عدد الباتشات المطلوب",
                "unit": "باتشة",
                "min": 1,
                "max": 1000,
                "step": 1,
                "hint_ar": "يُستخدم فقط عند تفعيل «بعدد محدد».",
            },
            {"kind": "stat", "symbol": "DONE_BCH_CNT", "label_ar": "الباتشات المنفذة من الطلبية", "unit": "باتشة"},
            {"kind": "stat", "symbol": "BATCH_COUNT", "label_ar": "إجمالي الإنتاج التراكمي", "unit": "باتشة"},
            {"kind": "stat", "symbol": "BCH_TGT_DONE", "label_ar": "اكتمال العدد المطلوب", "format": "lamp"},
            {"kind": "action", "symbol": "RST_DONE_BTN", "label_ar": "تصفير عداد المنفذ"},
            {"kind": "action", "symbol": "RST_CNT_BTN", "label_ar": "تصفير عداد الإنتاج"},
            {
                "kind": "toggle",
                "symbol": "CFG_NET_COMP",
                "label_ar": "التفعيل التكميلي",
                "off_ar": "بدون خصم",
                "on_ar": "خصم الزيادة تلقائياً",
                "hint_ar": "يخصم أي زيادة طفيفة من هدف الباتشة التالية لحفظ دقة إجمالي الخام.",
            },
            {
                "kind": "toggle",
                "symbol": "CFG_MAN_SEQ",
                "label_ar": "تتابع التشغيل اليدوي",
                "off_ar": "يدوي حر",
                "on_ar": "تتابع إلزامي",
                "hint_ar": "الإلزامي يشترط الخلاط قبل البوابة، والساقية النهائية قبل البريمة.",
            },
            {
                "kind": "action",
                "symbol": "RESUME_BTN",
                "label_ar": "استئناف بعد الإضافة اليدوية",
                "hint_ar": "يكمل الدورة بعد إضافة الخامات يدوياً في الميزان.",
            },
        ],
    },
    {
        "key": "weights",
        "title_ar": "الأوزان المستهدفة",
        "hint_ar": "أوزان الباتشة وحدود السعة والسماحية — تُكتب على وحدة التحكم وتُقرأ للتأكيد.",
        "items": [
            {"kind": "number", "symbol": "WEIGHT_SP", "label_ar": "وزن الباتشة المستهدف", "unit": "كجم", "min": 5, "max": 2000, "step": 0.01},
            {"kind": "number", "symbol": "MIN_WT_SP", "label_ar": "أقل وزن مقبول", "unit": "كجم", "min": 1, "max": 500, "step": 0.01},
            {"kind": "number", "symbol": "MAX_CAP_SP", "label_ar": "سعة الميزان القصوى", "unit": "كجم", "min": 50, "max": 5000, "step": 0.01},
            {"kind": "number", "symbol": "EMPTY_WT_SP", "label_ar": "حد فراغ الميزان", "unit": "كجم", "min": 0.1, "max": 50, "step": 0.01},
            {"kind": "number", "symbol": "TOL_WT_SP", "label_ar": "تسامح الوزن", "unit": "كجم", "min": 0.05, "max": 50, "step": 0.01},
            {"kind": "number", "symbol": "MAX_OVER_SP", "label_ar": "أقصى زيادة مسموحة", "unit": "كجم", "min": 0.1, "max": 200, "step": 0.01},
            {"kind": "number", "symbol": "SCALE_MUL_SP", "label_ar": "معامل مواءمة الميزان", "unit": "×", "min": 1, "max": 100, "step": 1},
            {"kind": "stat", "symbol": "ACT_WEIGHT", "label_ar": "الوزن الحالي", "unit": "كجم"},
            {"kind": "action", "symbol": "ZERO_SCL_BTN", "label_ar": "تصفير الميزان", "hint_ar": "يشترط تمام الفراغ وغلق البوابة."},
        ],
    },
    {
        "key": "inflight",
        "title_ar": "الوزن الطائر والتغذية الدقيقة",
        "hint_ar": "تعويض الخامة الساقطة أثناء التغذية، ونبضات التكميل الدقيق.",
        "items": [
            {
                "kind": "toggle",
                "symbol": "DIS_AUT_INFL",
                "label_ar": "التعلم الذاتي للوزن الطائر",
                "off_ar": "مفعّل (تعلّم ذاتي)",
                "on_ar": "معطّل (قيمة ثابتة)",
                "hint_ar": "تعطيله يثبّت الوزن الطائر على المرجع DEF_INFL_SP بدل التعلم الذاتي.",
            },
            {"kind": "number", "symbol": "DEF_INFL_SP", "label_ar": "مرجع الوزن الطائر", "unit": "كجم", "min": 0, "max": 100, "step": 0.01},
            {"kind": "action", "symbol": "RST_INFL_BTN", "label_ar": "استعادة الوزن الطائر من المرجع"},
            {"kind": "number", "symbol": "MIN_INFL_SP", "label_ar": "أدنى وزن طائر", "unit": "كجم", "min": 0, "max": 100, "step": 0.01},
            {"kind": "number", "symbol": "MAX_INFL_SP", "label_ar": "أقصى وزن طائر", "unit": "كجم", "min": 0, "max": 200, "step": 0.01},
            {"kind": "number", "symbol": "INFL_DIV_SP", "label_ar": "مقسّم التصحيح", "unit": "×", "min": 1, "max": 100, "step": 1},
            {"kind": "number", "symbol": "MIN_CORR_SP", "label_ar": "أدنى خطوة تصحيح", "unit": "كجم", "min": 0, "max": 20, "step": 0.01},
            {"kind": "number", "symbol": "STAB_BAND_SP", "label_ar": "نطاق ثبات القراءة", "unit": "كجم", "min": 0, "max": 20, "step": 0.01},
            {"kind": "number", "symbol": "MIN_GAIN_SP", "label_ar": "أدنى زيادة تثبت التدفق", "unit": "كجم", "min": 0, "max": 20, "step": 0.01},
            {"kind": "number", "symbol": "MAX_JOG_SP", "label_ar": "أقصى عدد نبضات تكميل", "unit": "نبضة", "min": 0, "max": 200, "step": 1},
        ],
    },
    {
        "key": "timers",
        "title_ar": "الأزمنة والمهل",
        "hint_ar": "أزمنة الخلط والتفريغ والاستقرار ومهل الإنذار — بالثواني كما في شاشة الـ HMI.",
        "items": [
            {"kind": "number", "symbol": "MIX_TIME_SP", "label_ar": "زمن الخلط", "unit": "ث", "min": 5, "max": 3600, "step": 1},
            {"kind": "number", "symbol": "DISCH_TM_SP", "label_ar": "زمن تفريغ الخلاط", "unit": "ث", "min": 3, "max": 1800, "step": 1},
            {"kind": "number", "symbol": "SETTLE_T_SP", "label_ar": "أدنى زمن استقرار الميزان", "unit": "ث", "min": 0, "max": 100, "step": 0.1},
            {"kind": "number", "symbol": "MAX_STL_T_SP", "label_ar": "أقصى زمن استقرار", "unit": "ث", "min": 0, "max": 300, "step": 0.1},
            {"kind": "number", "symbol": "STAB_CHK_T_SP", "label_ar": "زمن فحص الثبات الدوري", "unit": "10 م.ث", "min": 1, "max": 500, "step": 1},
            {"kind": "number", "symbol": "JOG_ON_T_SP", "label_ar": "زمن نبضة التكميل", "unit": "10 م.ث", "min": 1, "max": 500, "step": 1},
            {"kind": "number", "symbol": "MIX_RDY_T_SP", "label_ar": "تأكيد دوران الخلاط", "unit": "ث", "min": 0, "max": 100, "step": 0.1},
            {"kind": "number", "symbol": "GATE_CLS_T_SP", "label_ar": "تأكيد غلق بوابة الميزان", "unit": "ث", "min": 0, "max": 100, "step": 0.1},
            {"kind": "number", "symbol": "GATE_CLR_T_SP", "label_ar": "تصفية بوابة الميزان", "unit": "ث", "min": 0, "max": 100, "step": 0.1},
            {"kind": "number", "symbol": "SAQ_DLY_SP", "label_ar": "تأخير البريمة بعد الساقية", "unit": "ث", "min": 0, "max": 300, "step": 0.1},
            {"kind": "number", "symbol": "PURGE_T_SP", "label_ar": "تصفية قواديس الساقية", "unit": "ث", "min": 0, "max": 600, "step": 0.1},
            {"kind": "number", "symbol": "SC_CLR_T_SP", "label_ar": "تصفية حوض البريمة", "unit": "ث", "min": 10, "max": 600, "step": 0.1},
            {"kind": "number", "symbol": "FEED_TMO_SP", "label_ar": "مهلة انقطاع التغذية", "unit": "ث", "min": 1, "max": 1800, "step": 1},
            {"kind": "number", "symbol": "DUMP_TMO_SP", "label_ar": "مهلة تأخر التفريغ", "unit": "ث", "min": 1, "max": 1800, "step": 1},
            {"kind": "number", "symbol": "MB_TMO_T_SP", "label_ar": "مهلة انقطاع الميزان", "unit": "ث", "min": 0, "max": 300, "step": 0.1},
        ],
    },
    {
        "key": "protection",
        "title_ar": "الحساسات والحمايات",
        "hint_ar": "قطبية مفاتيح الأمان ووجود الحساسات الميدانية — تُضبط حسب توصيل اللوحة الفعلي.",
        "items": [
            {
                "kind": "toggle",
                "symbol": "CFG_ESTOP_NC",
                "label_ar": "قطبية مفتاح الطوارئ",
                "off_ar": "نقطة مفتوحة NO",
                "on_ar": "نقطة مغلقة NC",
                "hint_ar": "حسب توصيل مفتاح الطوارئ في اللوحة.",
            },
            {
                "kind": "toggle",
                "symbol": "CFG_OV_NC",
                "label_ar": "قطبية الأوفرلود",
                "off_ar": "نقاط مفتوحة NO",
                "on_ar": "نقاط مغلقة NC",
                "hint_ar": "حسب نوع نقاط الحمايات الحرارية الأربعة.",
            },
            {
                "kind": "toggle",
                "symbol": "CFG_GATE_LS",
                "label_ar": "حساس غلق بوابة الميزان",
                "off_ar": "بدون حساس (تأكيد زمني)",
                "on_ar": "حساس مطلوب",
            },
            {
                "kind": "toggle",
                "symbol": "CFG_MXG_LS",
                "label_ar": "حساس غلق بوابة الخلاط",
                "off_ar": "بدون حساس (تأكيد زمني)",
                "on_ar": "حساس مطلوب",
            },
            {
                "kind": "toggle",
                "symbol": "CFG_WT_SWAP",
                "label_ar": "ترتيب كلمات عداد الميزان",
                "off_ar": "قياسي + محاذاة تلقائية",
                "on_ar": "معكوس Big-Endian",
                "hint_ar": "يُستخدم فقط إذا أرسل العداد الكلمة العليا أولاً.",
            },
            {"kind": "sensor", "symbol": "I_ESTOP", "label_ar": "دخل مفتاح الطوارئ", "active_low_ar": "طبيعي"},
            {"kind": "sensor", "symbol": "OV_MIXER", "label_ar": "أوفرلود الخلاط"},
            {"kind": "sensor", "symbol": "OV_SAQ_MEZ", "label_ar": "أوفرلود ساقية الميزان"},
            {"kind": "sensor", "symbol": "OV_SAQ_FIN", "label_ar": "أوفرلود الساقية النهائية"},
            {"kind": "sensor", "symbol": "OV_SC_MIX", "label_ar": "أوفرلود بريمة التفريغ"},
            {"kind": "sensor", "symbol": "S_GATE_CLS", "label_ar": "حساس غلق بوابة الميزان", "requires": "CFG_GATE_LS"},
            {"kind": "sensor", "symbol": "S_GATE_OPN", "label_ar": "حساس فتح بوابة الميزان", "requires": "CFG_GATE_LS"},
            {"kind": "sensor", "symbol": "S_MXG_CLS", "label_ar": "حساس غلق بوابة الخلاط", "requires": "CFG_MXG_LS"},
            {"kind": "stat", "symbol": "RAW_MB_W0", "label_ar": "كلمة الميزان الخام 1"},
            {"kind": "stat", "symbol": "RAW_MB_W1", "label_ar": "كلمة الميزان الخام 2"},
        ],
    },
    {
        "key": "oil",
        "title_ar": "إضافة الزيت",
        "hint_ar": "تفعيل ضخ الزيت وتوقيته. معدل الطلمبة والكثافة أرقام معايرة هندسية لا يعدّلها المشغّل.",
        "items": [
            {
                "kind": "toggle",
                "symbol": "CFG_OIL_EN",
                "label_ar": "إضافة الزيت",
                "off_ar": "بدون زيت",
                "on_ar": "زيت مفعّل",
                "hint_ar": "يوقف/يفعّل ضخ الزيت الموقوت داخل الخلاط لكل الباتشات.",
            },
            {"kind": "number", "symbol": "OIL_DLY_SP", "label_ar": "تأخير بدء الرش", "unit": "ث", "min": 0, "max": 1800, "step": 1},
            {"kind": "number", "symbol": "OIL_DUR_SP", "label_ar": "مدة ضخ الزيت", "unit": "ث", "min": 1, "max": 1800, "step": 1},
        ],
    },
]

# الرموز التي يحق للواجهة كتابتها من هذه الشاشة (تُستخدم في الاختبار الحارس)
WRITABLE_SYMBOLS: set[str] = {
    item["symbol"]
    for g in OPERATOR_SETTINGS_GROUPS
    for item in g["items"]
    if item["kind"] in {"toggle", "number", "action"}
}

READ_ONLY_SYMBOLS: set[str] = {
    item["symbol"]
    for g in OPERATOR_SETTINGS_GROUPS
    for item in g["items"]
    if item["kind"] in {"stat", "sensor"}
}

ALL_SYMBOLS: set[str] = WRITABLE_SYMBOLS | READ_ONLY_SYMBOLS


def catalog() -> dict[str, Any]:
    """الكتالوج كما تستهلكه الواجهة (بلا أي عناوين PLC خام)."""
    return {
        "groups": OPERATOR_SETTINGS_GROUPS,
        "writable": sorted(WRITABLE_SYMBOLS),
        "read_only": sorted(READ_ONLY_SYMBOLS),
        "note_ar": (
            "هذه هي نفس مفاتيح شاشة الـ HMI: تغييرها يغيّر سلوك برنامج وحدة التحكم. "
            "لا تُعدّل قطبية الحمايات أو الحساسات إلا بعد مطابقتها مع توصيل اللوحة الفعلي."
        ),
    }
