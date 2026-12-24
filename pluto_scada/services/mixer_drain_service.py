"""2.11.3 — تفريغ الشحنة العالقة في الخلاط ثم تحميل طلبية جديدة (بلا استئناف الطلبية القديمة).

**المشكلة الميدانية التي بُنيت لها هذه الوحدة**

توقف الخط أثناء الخلط، فبقيت شحنة محتجزة داخل الخلاط والبرنامج المحفوظ في وحدة
التحكم يحمل ذاكرة `MIX_HAS_BCH = 1` وزمن خلط مجمَّد. محاولة تحميل طلبية جديدة
تُرفض من الساسكادا («توجد شحنة عالقة داخل الخلاط») وهذا **سلوك صحيح**: البت هو
سجلّ وحدة التحكم لباتشة مادية موجودة فعلاً في الحلة، ومسحه برمجياً دون تفريغ
يجعل الوحدة «تنسى» منتجاً حقيقياً ويزيد إنتاجاً وهمياً في العدادات.

**ما وجدناه في برنامج وحدة التحكم (لا تعديل عليه)**

الشبكة 49/50 في `MAIN_MAIN.ilp` تفعل بالضبط ما يحتاجه المشغّل:

    Network 49: LDN AUTO_MODE / AND Q_GATE_MIX / TON T37, 30  → MAN_CLR_DN
    Network 50: LD MAN_CLR_DN → تصفير MIX_ELAP_S و DISCH_ELAP_S و OIL_*
                              → R MIX_HAS_BCH / R OIL_DONE_BCH / R DUMP_IN_PROG

أي أن **فتح بوابة تفريغ الخلاط في الوضع اليدوي لمدة ≥ 3 ثوان** يُعلن الخلاط
فارغاً ويحرّر الذاكرة. هذا هو المسار الميكانيكي الصحيح الوحيد للخروج من الحالة،
ولا يحتاج أي تغيير في برنامج وحدة التحكم ولا مسحاً قسرياً لأي بت.

النقص كان في الساسكادا فقط: لا يوجد مكان واحد يشرح للمشغّل التسلسل ولا يتحقق من
نتيجته قبل السماح بالطلبية الجديدة.

**قاعدة الأمان التي تحكم هذه الوحدة**

لا يُعاد إرسال الطلبية القديمة ولا تُستأنف دورتها إطلاقاً. الشحنة العالقة تُفرَّغ
عبر البريمة والساقية (منتج نهائي فعلي يُحتسب في السجل بوسم «تفريغ يدوي»)، ثم
تُغلق الطلبية القديمة إن كانت مفتوحة، ثم تُحمَّل طلبية جديدة من الصفر.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

# مدة بقاء البوابة مفتوحة لاعتماد الفراغ على وحدة التحكم.
# 3 ثوانٍ هي زمن المؤقت T37 داخل البرنامج (Network 49)؛ نطلب 5 ثوانٍ كهامش أمان
# فوق زمن المسح وزمن استجابة الكتابة عبر الشبكة.
DRAIN_HOLD_MIN_S = 5.0
PLC_EMPTY_CONFIRM_S = 3.0

# خطوات ومفاتيح يمنع التشغيل اليدوي أثناءها — احتياط إضافي فوق إنترلوك AUTO_MODE.
AUTO_STEPS_BLOCKING = {9, 10, 20, 25, 26, 28, 30, 35, 40, 45, 90}


@dataclass(frozen=True)
class StuckBatchState:
    """لقطة حكم على الخلاط كما تُقرأ من وحدة التحكم الآن (بلا أي افتراض)."""

    mix_has_bch: bool
    dump_in_prog: bool
    mix_is_empty: bool
    mix_step: int
    auto_mode: bool
    sys_run: bool
    gate_open: bool
    mixer_running: bool
    screw_running: bool
    final_screw_running: bool
    manual_permit: bool

    @property
    def batch_in_memory(self) -> bool:
        """هل تحمل وحدة التحكم فعلاً شحنة في ذاكرتها (بت أو عملية تفريغ)؟"""
        return self.mix_has_bch or self.dump_in_prog

    @property
    def line_energised(self) -> bool:
        """هل الخلاط أو البريمة أو ساقية المنتج النهائي شغّالة الآن؟

        هذه الثلاثة هي سلسلة التفريغ نفسها. وجود أي منها شغّالاً يعني أن الخط
        **يعمل** لا أنه توقف بشحنة عالقة.
        """
        return self.mixer_running or self.screw_running or self.final_screw_running

    @property
    def has_stuck_batch(self) -> bool:
        """هل توجد شحنة **عالقة** فعلاً — أي شحنة في الذاكرة والخط متوقف؟

        **لماذا هذا التغيير (2.11.5)**

        التشغيل الطبيعي يمرّ بمرحلة خلط تُعلن فيها وحدة التحكم ``MIX_HAS_BCH = 1``
        منذ لحظة تفريغ الميزان (شبكة 220) حتى نهاية التفريغ (شبكة 239). أي أن البت
        مرفوع **أثناء التشغيل السليم أيضاً**. الحكم القديم كان يعتبره «شحنة عالقة»
        فيظهر شريط «شحنة عالقة في الخلاط» وزرا الاستكمال والتفريغ والخط يعمل
        أوتوماتيكياً بمعداته، وهذا ما رصده المشغّل على الشاشة: «رغم أن الخط في حالة
        تشغيل أوتوماتيك والمعدات تعمل تظهر العبارة والزر».

        الفرق الجوهري بين الحالتين هو **حالة المعدات** لا حالة البت:
        شحنة عالقة = شحنة في الذاكرة **و** الخط ليس في دورة تشغيل سليمة.
        """
        if not self.batch_in_memory:
            return False
        # دورة أوتوماتيكية شغّالة بمعداتها = تشغيل طبيعي، والبت هنا سجل لا عُلوق
        return not (self.auto_mode and self.sys_run)

    @property
    def is_released(self) -> bool:
        """تحرّرت الذاكرة وأعلنت وحدة التحكم فراغ الخلاط؟"""
        return not self.has_stuck_batch and self.mix_is_empty

    def to_public(self) -> dict[str, Any]:
        return {
            "has_stuck_batch": self.has_stuck_batch,
            "batch_in_memory": self.batch_in_memory,
            "line_energised": self.line_energised,
            "is_released": self.is_released,
            "mix_has_bch": self.mix_has_bch,
            "dump_in_prog": self.dump_in_prog,
            "mix_is_empty": self.mix_is_empty,
            "mix_step": self.mix_step,
            "auto_mode": self.auto_mode,
            "sys_run": self.sys_run,
            "gate_open": self.gate_open,
            "mixer_running": self.mixer_running,
            "screw_running": self.screw_running,
            "final_screw_running": self.final_screw_running,
            "manual_permit": self.manual_permit,
        }


def read_stuck_batch_state(values: dict[str, Any] | None) -> StuckBatchState:
    """قراءة الحكم من لقطة الوسوم الحية — كل حقل بلا تخمين."""
    v = values or {}

    def _b(sym: str) -> bool:
        return bool(v.get(sym))

    return StuckBatchState(
        mix_has_bch=_b("MIX_HAS_BCH"),
        dump_in_prog=_b("DUMP_IN_PROG"),
        mix_is_empty=_b("MIX_IS_EMPTY"),
        mix_step=int(v.get("MIX_STEP") or 0),
        auto_mode=_b("AUTO_MODE"),
        sys_run=_b("SYS_RUN"),
        gate_open=_b("Q_GATE_MIX"),
        mixer_running=_b("Q_MIXER"),
        screw_running=_b("Q_SC_MIX"),
        final_screw_running=_b("Q_SAQ_FIN"),
        manual_permit=_b("MAN_OK_MXG"),
    )


def prepare_blockers(st: StuckBatchState) -> list[str]:
    """أسباب رفض بدء التفريغ — كل سبب جملة واحدة يفهمها المشغّل."""
    reasons: list[str] = []
    if st.sys_run:
        reasons.append(
            "الخط في وضع التشغيل الأوتوماتيكي (SYS_RUN=1) — اضغط «إيقاف فوري» وانتظر توقف المخارج قبل التفريغ"
        )
    if st.auto_mode:
        reasons.append(
            "مفتاح الوضع على «أوتوماتيكي» — حوّله إلى «يدوي» لأن البوابة لا تُفتح يدوياً إلا في الوضع اليدوي"
        )
    if not st.has_stuck_batch:
        reasons.append(
            "لا توجد شحنة عالقة معلنة في الخلاط — لا حاجة لتفريغ؛ إن كان هناك خام فعلي في الحلة فالسبب ميكانيكي وليس برمجياً"
        )
    return reasons


def describe_next_manual_step(st: StuckBatchState) -> str:
    """الخطوة التالية الواحدة — لا قائمة طويلة أمام مشغّل واقف عند الخط."""
    if st.sys_run:
        return "اضغط «إيقاف فوري» أولاً"
    if st.auto_mode:
        return "حوّل مفتاح الوضع إلى «يدوي»"
    if not st.has_stuck_batch:
        return "الخلاط محرَّر — يمكن تحميل الطلبية الجديدة"
    if not st.is_released and not st.gate_open:
        return f"ابدأ التفريغ: يفتح البوابة ويُشغّل البريمة والساقية ويبقيها مفتوحة {int(DRAIN_HOLD_MIN_S)} ثوانٍ"
    if st.gate_open:
        return f"أغلق البوابة الآن ({int(DRAIN_HOLD_MIN_S)} ثوانٍ انقضت) وانتظر إعلان الفراغ"
    return "انتظر إعلان فراغ الخلاط من وحدة التحكم"


def drain_sequence(*, hold_s: float = DRAIN_HOLD_MIN_S) -> list[str]:
    """تسلسل التشغيل اليدوي المطلوب: نهاية الخط أولاً ثم البوابة، ثم الغلق.

    الترتيب مقصود: البريمة والساقية تدوران **قبل** فتح البوابة حتى لا تسقط الشحنة
    على بريمة ساكنة. الساقية النهائية أولاً لأن الإنترلوك اليدوي يشترطها قبل البريمة
    (Network 82: MAN_OK_SCMX يتطلب Q_SAQ_FIN و OK_SAQ_FIN).
    """
    if hold_s < DRAIN_HOLD_MIN_S:
        raise ValueError(f"زمن فتح البوابة لأقل من {int(DRAIN_HOLD_MIN_S)} ثوانٍ لا يعتمده برنامج وحدة التحكم")
    return [
        "SW_SAQ_FIN",  # ساقية المنتج النهائي
        "SW_SC_MIX",  # بريمة التفريغ تحت الخلاط
        "SW_GATE_MIX",  # فتح بوابة تفريغ الخلاط
        "WAIT_HOLD",  # إبقاء البوابة مفتوحة حتى T37 = MAN_CLR_DN
        "SW_GATE_MIX",  # إغلاق البوابة
    ]


DRAIN_STEPS_AR: list[dict[str, str]] = [
    {
        "key": "stop",
        "title_ar": "أوقف الخط",
        "detail_ar": "«إيقاف فوري» ثم انتظر توقف الخلاط والبريمة والساقية (كل المخارج OFF).",
    },
    {
        "key": "manual",
        "title_ar": "حوّل إلى يدوي",
        "detail_ar": "مفتاح الوضع ← «يدوي». التحويل يصفّر الخطوات ويحرّر كل النقاط المساعدة تلقائياً.",
    },
    {
        "key": "release",
        "title_ar": "فرّغ الشحنة العالقة",
        "detail_ar": (
            f"يُشغّل الساقية ثم البريمة ثم يفتح البوابة ويبقيها مفتوحة {int(DRAIN_HOLD_MIN_S)} ثوانٍ "
            f"(وحدة التحكم تعلن الفراغ بعد {int(PLC_EMPTY_CONFIRM_S)} ثوانٍ) ثم يغلق البوابة ويوقف المعدات."
        ),
    },
    {
        "key": "verify",
        "title_ar": "تحقّق من الفراغ",
        "detail_ar": "يُقرأ من وحدة التحكم: ذاكرة الشحنة محرَّرة و«الخلاط فارغ» مؤكَّد. لا يُقبل أي افتراض.",
    },
    {
        "key": "close",
        "title_ar": "أغلق الطلبية القديمة",
        "detail_ar": "الطلبية القديمة لا تُستأنف ولا تُعاد — تُغلق بوسم «موقوفة/ملغاة» حتى لا تُنسب إليها باتشات الطلبية الجديدة.",
    },
    {
        "key": "dispatch",
        "title_ar": "حمّل الطلبية الجديدة",
        "detail_ar": "تركيبة جديدة تُعتمد وتُرسل إلى الخط من الصفر: وزن وباتشات وزيت بلا أي أثر للطلبية السابقة.",
    },
]
