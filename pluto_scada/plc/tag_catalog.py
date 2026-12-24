"""Verified Kinco K606-24DR tag catalog (279 symbols in 2.10.18), R/W safety rules, and 32-bit word-order codec."""

from __future__ import annotations

import csv
import struct
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pluto_scada.config import PLC_VARS_CSV

# Verified Writable PLC Symbols (exact HMI/SCADA command & setpoint interface in MAIN_MAIN.ilp)
WRITABLE_MOMENTARY_COILS: set[str] = {
    "SW_MIXER", "SW_SAQ_MEZ", "SW_SAQ_FIN", "SW_SC_MIX", "SW_GATE_MEZ", "SW_GATE_MIX", "SW_OIL_PMP",
    "START_BTN", "STOP_BTN", "RESUME_BTN", "ACK_ALM_BTN", "MUTE_BTN",
    "RST_CNT_BTN", "RST_INFL_BTN", "RST_DONE_BTN", "ZERO_SCL_BTN",
}

# 2.11.6 — علم استكمال عدّ الزمن من نقطة التوقف (شبكات 384–389 في MAIN_MAIN.ilp).
#
# مبدّل لا زر لحظي: المشغّل يرفعه مرة عند بدء الاستكمال فيبقى العدّ شغّالاً،
# ويصفّره صراحةً عند الانتهاء. والبرنامج يصفّره تلقائياً في كل مسار سلامة
# (الإيقاف الفوري 64 · تبديل الوضع 57 · تحرير الشحنة 50)، فلا يبقى عدّ بلا إشراف.
RESUME_CONTROL_COILS: set[str] = {"RESUME_CONT"}

WRITABLE_TOGGLE_COILS: set[str] = {
    "RESUME_CONT",
    "AUTO_MODE",
    "CFG_ESTOP_NC", "CFG_OV_NC", "CFG_GATE_LS", "CFG_NET_COMP",
    "CFG_SGL_BCH", "DIS_AUT_INFL", "CFG_MAN_SEQ", "CFG_WT_SWAP",
    "CFG_MXG_LS", "CFG_OIL_EN",
}

WRITABLE_SETPOINT_REGISTERS: set[str] = {
    # 32-bit DINT Weight Setpoints (0.01 kg precision)
    "WEIGHT_SP", "MIN_WT_SP", "MAX_CAP_SP", "EMPTY_WT_SP", "TOL_WT_SP", "MAX_OVER_SP",
    "DEF_INFL_SP", "MIN_INFL_SP", "MAX_INFL_SP", "INFL_DIV_SP", "MIN_CORR_SP",
    "STAB_BAND_SP", "MIN_GAIN_SP",
    # 16-bit INT Timer & Batch Setpoints
    "MAX_JOG_SP", "MIX_TIME_SP", "DISCH_TM_SP", "SETTLE_T_SP", "MAX_STL_T_SP",
    "JOG_ON_T_SP", "STAB_CHK_T_SP", "MIX_RDY_T_SP", "GATE_CLS_T_SP", "GATE_CLR_T_SP",
    "SAQ_DLY_SP", "PURGE_T_SP", "FEED_TMO_SP", "DUMP_TMO_SP", "MB_TMO_T_SP",
    "REQ_BATCH_SP", "SCALE_MUL_SP", "SC_CLR_T_SP", "OIL_DLY_SP", "OIL_DUR_SP",
}

CRITICAL_COMMAND_SYMBOLS: set[str] = {
    "START_BTN", "STOP_BTN", "AUTO_MODE", "RESUME_BTN", "ZERO_SCL_BTN",
    "SW_MIXER", "SW_SAQ_MEZ", "SW_SAQ_FIN", "SW_SC_MIX", "SW_GATE_MEZ", "SW_GATE_MIX", "SW_OIL_PMP",
    "RST_CNT_BTN", "RST_DONE_BTN",
}

DINT_NON_SCALED_SYMBOLS: set[str] = {"INFL_DIV_SP"}

# 2.10.18 — زر استكمال فيزيائي (هاردوير) عند الميزان بعد الإضافة اليدوية.
#
# **حالة التحقق: غير مؤكد.** العنوان `%I1.2` هو أول دخل BOOL حر في
# `MIXING_LINE_VARS.CSV` وقت المراجعة، وليس عنواناً موثّقاً من لوحة المصنع.
# وجود الزر فعلياً على اللوحة يجب أن يؤكده الفني قبل التوصيل (أو يُلغى السلك).
# لذلك فهو:
#   * للقراءة فقط (لا يُكتب من الساسكادا أبداً) — لا يظهر في مجموعات الأوامر،
#   * مصنّف `INPUT_FEEDBACK` لا `COMMAND`، لأنه إشارة قادمة من الميدان،
#   * موسوم `HW_UNVERIFIED` لكي تُظهره شاشة الإعدادات كمعلومة تحتاج تأكيداً.
HW_UNVERIFIED_SYMBOLS: set[str] = {"PB_HW_RESUME"}

# Safe bounds for critical PLC setpoints (validated before any write to PLC)
SETPOINT_LIMITS: dict[str, tuple[float, float]] = {
    "WEIGHT_SP": (5.0, 2000.0),
    "MIN_WT_SP": (1.0, 500.0),
    "MAX_CAP_SP": (50.0, 5000.0),
    "EMPTY_WT_SP": (0.1, 50.0),
    "TOL_WT_SP": (0.05, 50.0),
    "MAX_OVER_SP": (0.1, 200.0),
    "MIX_TIME_SP": (5, 3600),
    "DISCH_TM_SP": (3, 1800),
    "REQ_BATCH_SP": (1, 1000),
    "OIL_DLY_SP": (0, 1800),
    "OIL_DUR_SP": (1, 1800),
    "SCALE_MUL_SP": (1, 100),
    "SC_CLR_T_SP": (10, 600),
}

# Verified 13 PLC Alarms mapped to clean industrial descriptions (zero raw PLC addresses exposed)
PLC_ALARM_DEFINITIONS: list[dict[str, str]] = [
    {
        "code": "FLT_ESTOP", "tag": "FLT_ESTOP", "category": "EMERGENCY_STOP", "severity": "CRITICAL",
        "desc": "عطل طوارئ نشط: تم ضغط مفتاح الإيقاف الاضطراري — حرّر المفتاح باللوحة الكهربائية قبل التشغيل",
    },
    {
        "code": "ALM_L_MIX", "tag": "ALM_L_MIX", "category": "OVERLOAD", "severity": "CRITICAL",
        "desc": "فصل الحماية الحرارية لمحرك الخلاط الرئيسي — افحص الحمل الكهربائي وأعد ضبط القاطع باللوحة",
    },
    {
        "code": "ALM_L_SQMZ", "tag": "ALM_L_SQMZ", "category": "OVERLOAD", "severity": "CRITICAL",
        "desc": "فصل الحماية الحرارية لساقية تغذية الميزان — افحص الساقية وأعد ضبط القاطع باللوحة",
    },
    {
        "code": "ALM_L_SQFN", "tag": "ALM_L_SQFN", "category": "OVERLOAD", "severity": "CRITICAL",
        "desc": "فصل الحماية الحرارية لساقية المنتج النهائي — تم تأمين بوابة الخلاط والبريمة تلقائياً لمنع التكدس",
    },
    {
        "code": "ALM_L_SCMX", "tag": "ALM_L_SCMX", "category": "OVERLOAD", "severity": "CRITICAL",
        "desc": "فصل الحماية الحرارية لبريمة التفريغ السفلية — تم إغلاق بوابة الخلاط تلقائياً للتأمين",
    },
    {
        "code": "ALM_L_OIL", "tag": "ALM_L_OIL", "category": "OIL_SYSTEM_FAULT", "severity": "HIGH",
        "desc": "فصل الحماية الحرارية لمحرك مضخة الزيت — تم تعليق إنهاء الخلط لحين فحص المضخة واستكمال جرعة الزيت",
    },
    {
        "code": "ALM_MB_SCALE", "tag": "ALM_MB_SCALE", "category": "SCALE_FAULT", "severity": "CRITICAL",
        "desc": "انقطاع الاتصال مع عداد الميزان الرقمي — افحص توصيلات وكابل عداد الوزن",
    },
    {
        "code": "ALM_MAX_CAP", "tag": "ALM_MAX_CAP", "category": "SCALE_FAULT", "severity": "CRITICAL",
        "desc": "تجاوز حلة الميزان للسعة القصوى الآمنة — تم إيقاف ساقية التغذية فوراً لحماية خلايا الوزن",
    },
    {
        "code": "ALM_OVER_WT", "tag": "ALM_OVER_WT", "category": "WEIGHT_DEVIATION", "severity": "HIGH",
        "desc": "تجاوز الوزن الفعلي للحد الأقصى المسموح به للزيادة — راجع الوزن واضغط إقرار الإنذار",
    },
    {
        "code": "ALM_UNDER_WT", "tag": "ALM_UNDER_WT", "category": "WEIGHT_DEVIATION", "severity": "HIGH",
        "desc": "عدم اكتمال الوزن المطلوب بعد استنفاد نبضات التكميل الدقيق — راجع توفر الخامة بالصومعة",
    },
    {
        "code": "ALM_FEED_TMO", "tag": "ALM_FEED_TMO", "category": "PRODUCTION_TIMEOUT", "severity": "HIGH",
        "desc": "توقف زيادة الوزن أثناء التغذية لانقضاء المهلة المحددة — افحص تدفق الخامة وساقية التغذية",
    },
    {
        "code": "ALM_DUMP_TMO", "tag": "ALM_DUMP_TMO", "category": "GATE_FAULT", "severity": "HIGH",
        "desc": "تأخر تفريغ حلة الميزان بعد فتح البوابة — افحص ضغط الهواء وحركة بوابة الميزان",
    },
    {
        "code": "ALM_BAD_SP", "tag": "ALM_BAD_SP", "category": "SETPOINT_ERROR", "severity": "WARNING",
        "desc": "قيم ضبط الأوزان أو الأزمنة خارج الحدود المسموحة — راجع إعدادات الخلطة قبل بدء التشغيل",
    },
]

AUTO_STEP_LABELS_AR: dict[int, str] = {
    0: "متوقف — جاهز لبدء دورة التشغيل",
    2: "تشغيل وتأكيد ساقية المنتج النهائي",
    4: "تشغيل وتأكيد بريمة التفريغ السفلية",
    6: "تشغيل وتأكيد دوران الخلاط الرئيسي",
    8: "فحص جاهزية وأمان دوائر الخط",
    9: "تصفير تلقائي لحلة الميزان قبل التعبئة",
    10: "تغذية سريعة للميزان عبر ساقية الرفع",
    20: "انتظار استقرار قراءة الميزان",
    25: "تغذية دقيقة لاستكمال الوزن المستهدف",
    26: "مراجعة استقرار الوزن بعد التغذية الدقيقة",
    28: "اعتماد الوزن الصافي للخلطة",
    30: "بانتظار وضع الإضافة اليدوية والضغط على استئناف",
    35: "الخلطة جاهزة بالميزان بانتظار فراغ الخلاط",
    40: "فتح بوابة الميزان وإنزال الشحنة للخلاط",
    45: "إغلاق بوابة الميزان وتسليم الشحنة للخلاط",
    90: "اكتمل وزن جميع خلطات الأمر — بانتظار إنهاء آخر خلطة",
}

MIX_STEP_LABELS_AR: dict[int, str] = {
    0: "الخلاط فارغ وجاهز لاستقبال شحنة",
    50: "جاري الخلط الأوتوماتيكي (وإضافة الزيت الموقوتة)",
    70: "فتح بوابة الخلاط النيوماتيك وتفريغ الخلطة للبريمة",
    75: "غلق بوابة الخلاط واعتماد الباتشة المكتملة",
    78: "تصفية حوض البريمة بعد آخر باتشة بالطلبية",
    80: "تصفية قواديس ساقية النهائي والإيقاف التلقائي",
}


@dataclass(frozen=True)
class TagSpec:
    symbol: str
    plc_address: str
    area: str
    byte_offset: int
    bit_offset: int
    data_type: str
    modbus_function: str
    modbus_address: int
    register_count: int
    scale_factor: float
    unit: str
    access_mode: str
    category: str
    is_critical_command: bool
    description_ar: str


def translate_kinco_address(
    plc_addr: str,
    data_type: str,
    vw_base: int = 100,
    m_base: int = 320,
    q_base: int = 0,
    i_base: int = 0,
) -> tuple[str, int, int, str, int, int]:
    """Translate Kinco native address (%I, %Q, %M, %VW, %VD) to Modbus function & 0-based address."""
    s = plc_addr.strip().upper()
    if s.startswith("%I"):
        b_str, bit_str = s[2:].split(".")
        b, bit = int(b_str), int(bit_str)
        return "I", b, bit, "FC02", i_base + b * 8 + bit, 1
    if s.startswith("%Q"):
        b_str, bit_str = s[2:].split(".")
        b, bit = int(b_str), int(bit_str)
        return "Q", b, bit, "FC01", q_base + b * 8 + bit, 1
    if s.startswith("%M"):
        b_str, bit_str = s[2:].split(".")
        b, bit = int(b_str), int(bit_str)
        return "M", b, bit, "FC01", m_base + b * 8 + bit, 1
    if s.startswith("%VW"):
        off = int(s[3:])
        return "VW", off, 0, "FC03", vw_base + (off // 2), 1
    if s.startswith("%VD"):
        off = int(s[3:])
        return "VD", off, 0, "FC03", vw_base + (off // 2), 2
    raise ValueError(f"Unsupported Kinco PLC address: {plc_addr}")


def classify_tag(symbol: str, area: str, data_type: str) -> tuple[str, str, float, str, bool]:
    is_rw = (
        symbol in WRITABLE_MOMENTARY_COILS
        or symbol in WRITABLE_TOGGLE_COILS
        or symbol in WRITABLE_SETPOINT_REGISTERS
    )
    access = "RW" if is_rw else "R"
    crit = symbol in CRITICAL_COMMAND_SYMBOLS

    scale = 1.0
    unit = ""
    if data_type == "DINT":
        if symbol not in DINT_NON_SCALED_SYMBOLS:
            scale = 0.01
            unit = "kg"
    elif symbol in {"MIX_TIME_SP", "DISCH_TM_SP", "FEED_TMO_SP", "DUMP_TMO_SP",
                    "MIX_ELAP_S", "MIX_REM_S", "DISCH_ELAP_S", "DISCH_REM_S",
                    "OIL_DLY_SP", "OIL_DUR_SP", "OIL_ELAP_S", "OIL_REM_S"}:
        unit = "s"
    elif symbol in {"SETTLE_T_SP", "MAX_STL_T_SP", "MIX_RDY_T_SP", "GATE_CLS_T_SP",
                    "GATE_CLR_T_SP", "SAQ_DLY_SP", "PURGE_T_SP", "MB_TMO_T_SP", "SC_CLR_T_SP"}:
        scale = 0.1
        unit = "s"

    if symbol in HW_UNVERIFIED_SYMBOLS:
        # إشارة ميدانية للقراءة فقط، تحتاج تأكيد الفني — لا تُصنَّف أمراً ولا تُكتب
        cat = "INPUT_FEEDBACK"
    elif area in ("I", "Q"):
        cat = "HARDWARE_IO"
    elif symbol.startswith(("FLT_", "ALM_", "WARN_", "ANY_")):
        cat = "ALARM"
    elif symbol.startswith("EV_"):
        cat = "EVENT"
    elif symbol in WRITABLE_SETPOINT_REGISTERS or symbol in WRITABLE_TOGGLE_COILS:
        # مبدّلات الاستكمال إعداد تشغيلي لا أمر خطر: تُكتب بلا قفل أوامر حرجة
        cat = "SETPOINT_CONFIG"
    elif symbol in WRITABLE_MOMENTARY_COILS:
        cat = "COMMAND"
    elif data_type == "DINT":
        cat = "WEIGHT_TELEMETRY"
    else:
        cat = "PROCESS_STATUS"
    return access, cat, scale, unit, crit


def load_verified_tag_specs(
    csv_path: Path | None = None,
    vw_base: int = 100,
    m_base: int = 320,
    q_base: int = 0,
    i_base: int = 0,
) -> list[TagSpec]:
    target = csv_path or PLC_VARS_CSV
    specs: list[TagSpec] = []
    with open(target, "r", encoding="utf-8-sig") as f:
        for row in csv.DictReader(f):
            sym = row["Symbol"].strip()
            addr = row["Address"].strip()
            dtype = row["Data Type"].strip().upper()
            desc = row["Comment"].strip()
            area, b_off, bit_off, fc, mb_addr, reg_cnt = translate_kinco_address(
                addr, dtype, vw_base=vw_base, m_base=m_base, q_base=q_base, i_base=i_base
            )
            access, cat, scale, unit, crit = classify_tag(sym, area, dtype)
            specs.append(
                TagSpec(
                    symbol=sym,
                    plc_address=addr,
                    area=area,
                    byte_offset=b_off,
                    bit_offset=bit_off,
                    data_type=dtype,
                    modbus_function=fc,
                    modbus_address=mb_addr,
                    register_count=reg_cnt,
                    scale_factor=scale,
                    unit=unit,
                    access_mode=access,
                    category=cat,
                    is_critical_command=crit,
                    description_ar=desc,
                )
            )
    return specs


# ================= 16-bit & 32-bit Word/Byte Order Converters =================

def u16_to_s16(val: int) -> int:
    val &= 0xFFFF
    return val - 0x10000 if val >= 0x8000 else val


def s16_to_u16(val: int) -> int:
    return val & 0xFFFF


def decode_dint32(reg0: int, reg1: int, word_order: str = "CDAB") -> int:
    """
    Decode two 16-bit Modbus Holding Registers into a signed 32-bit DINT.
    - CDAB (Kinco K5/K6 Native Little-Endian Word Order): reg0 = Low Word (%VW200), reg1 = High Word (%VW202)
    - ABCD (Big-Endian): reg0 = High Word, reg1 = Low Word
    - BADC (Byte-Swapped Big-Endian)
    - DCBA (Full Little-Endian Byte Swap)
    """
    r0 = reg0 & 0xFFFF
    r1 = reg1 & 0xFFFF
    wo = (word_order or "CDAB").upper()
    if wo == "CDAB":
        b = struct.pack(">HH", r1, r0)
    elif wo == "ABCD":
        b = struct.pack(">HH", r0, r1)
    elif wo == "BADC":
        b0 = ((r0 & 0xFF) << 8) | (r0 >> 8)
        b1 = ((r1 & 0xFF) << 8) | (r1 >> 8)
        b = struct.pack(">HH", b0, b1)
    elif wo == "DCBA":
        b0 = ((r0 & 0xFF) << 8) | (r0 >> 8)
        b1 = ((r1 & 0xFF) << 8) | (r1 >> 8)
        b = struct.pack(">HH", b1, b0)
    else:
        b = struct.pack(">HH", r1, r0)
    return struct.unpack(">i", b)[0]


def encode_dint32(value: int, word_order: str = "CDAB") -> tuple[int, int]:
    """Encode a signed 32-bit DINT into two 16-bit Modbus Holding Registers (reg0, reg1)."""
    raw = struct.pack(">i", int(value))
    hi, lo = struct.unpack(">HH", raw)
    wo = (word_order or "CDAB").upper()
    if wo == "CDAB":
        return lo, hi
    if wo == "ABCD":
        return hi, lo
    if wo == "BADC":
        hi_s = ((hi & 0xFF) << 8) | (hi >> 8)
        lo_s = ((lo & 0xFF) << 8) | (lo >> 8)
        return hi_s, lo_s
    if wo == "DCBA":
        hi_s = ((hi & 0xFF) << 8) | (hi >> 8)
        lo_s = ((lo & 0xFF) << 8) | (lo >> 8)
        return lo_s, hi_s
    return lo, hi


def decode_float32(reg0: int, reg1: int, word_order: str = "CDAB") -> float:
    i32 = decode_dint32(reg0, reg1, word_order=word_order)
    return struct.unpack(">f", struct.pack(">i", i32))[0]


def format_scaled_value(raw_val: Any, spec: TagSpec) -> Any:
    if spec.data_type == "BOOL":
        return bool(raw_val)
    if spec.scale_factor == 0.01:
        return round(int(raw_val) * 0.01, 2)
    if spec.scale_factor == 0.1:
        return round(int(raw_val) * 0.1, 1)
    return int(raw_val)
