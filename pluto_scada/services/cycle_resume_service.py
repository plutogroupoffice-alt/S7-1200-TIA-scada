"""2.11.4 — استكمال الدورة من نقطة التوقف بالضبط (زمن الخلط ثم التفريغ).

**العطل كما وصفه المشغّل على الخط**

الخط يتوقف (كهرباء · إيقاف برنامج · دروب شبكة) في منتصف دورة. عند إعادة التشغيل:

* عدّاد زمن الخلط لا يعود يعدّ، فيبقى الخط واقفاً بلا نهاية.
* زمن الخلط المتبقي والمنقضي للخلاط غير محفوظين بشكل مقروء للمشغّل، فلا يعرف
  أين توقّفت الباتشة.
* لا يوجد زر واحد «استكمال وتفريغ الشحنة العالقة» يبدأ من حيث توقّف الخط.

**ما وجدناه في برنامج وحدة التحكم (لا تعديل عليه)**

* ``MIX_ELAP_S`` و``MIX_REM_S`` و``DISCH_ELAP_S`` و``DISCH_REM_S`` **محفوظة**:
  لا شيء يصفّرها إلا (أ) الشبكة 50 عند تفريغ يدوي كامل، أو (ب) الشبكة 220 عند
  تأكيد غلق بوابة الميزان وبدء باتشة جديدة، أو (ج) شبكة 234 عند انتهاء الخلط.
  الإيقاف العادي وشبكات 137/57 **لا تمسّها** — لذلك تبقى قيمة التوقف صحيحة بعد
  أي انقطاع. هذه هي الميزة التي نبني عليها الاستكمال الدقيق.
* ``MIX_STEP`` **يُصفَّر** عند الإيقاف (شبكة 137)، فوحده لا يكفي للحكم على أن
  الباتشة كانت في مرحلة الخلط أو التفريغ. أما ``MIX_ELAP_S`` مقابل ``MIX_TIME_SP``
  و``DISCH_ELAP_S`` مقابل ``DISCH_TM_SP`` فهي الدليل الحقيقي.
* شبكات ``NEXT_MIX_STP`` لا تُشغَّل إلا داخل ``SYS_RUN = 1``؛ لذلك تشغيل الخط
  بوضع أوتوماتيكي فقط لا يستكمل مرحلة الخلط، بل يعيده إلى الخطوة 0.

**القاعدة التي تحكم هذه الوحدة**

الاستكمال **لا يستأنف الطلبية القديمة** ولا يمسح أي بت ذاكرة. هو يعيد الخط إلى
نفس نقطة التوقف: يعدّ ما تبقّى من زمن الخلط، ثم يفتح بوابة التفريغ ويعدّ زمن
التفريغ، ثم **يفصل الخط** ويعيد القرار للمشغّل (طلبية جديدة أو تكملة العدد).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

# الحالات الثلاث التي يمكن أن تكون عليها الباتشة العالقة
PHASE_MIXING = "MIXING"
PHASE_DISCHARGING = "DISCHARGING"
PHASE_EMPTY = "EMPTY"

PHASE_LABELS_AR: dict[str, str] = {
    PHASE_MIXING: "الشحنة داخل الخلاط وزمن الخلط لم ينته — الاستكمال يعدّ ما تبقّى من الخلط ثم يفرّغ",
    PHASE_DISCHARGING: "زمن الخلط انتهى والشحنة علقت في التفريغ — الاستكمال يشغّل الخلاط والبريمة والبوابة ويعدّ زمن التفريغ",
    PHASE_EMPTY: "لا شحنة عالقة معلنة — لا حاجة لاستكمال",
}


@dataclass(frozen=True)
class ResumePlan:
    """خطة الاستكمال كما تُقرأ من وسوم وحدة التحكم — بلا أي تخمين."""

    phase: str
    mix_elapsed_s: int
    mix_remaining_s: int
    mix_time_sp: int
    disch_elapsed_s: int
    disch_remaining_s: int
    disch_time_sp: int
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
    # تقدير مدة الاستكمال (ثوانٍ) — يُعرض للمشغّل قبل الضغط، لا يُستخدم في القرار
    estimated_s: int

    @property
    def batch_in_memory(self) -> bool:
        """شحنة معلنة في ذاكرة وحدة التحكم (بت الشحنة أو عملية تفريغ جارية)."""
        return self.mix_has_bch or self.dump_in_prog

    @property
    def line_energised(self) -> bool:
        """الخلاط أو البريمة أو ساقية المنتج النهائي شغّالة الآن."""
        return self.mixer_running or self.screw_running or self.final_screw_running

    @property
    def has_stuck_batch(self) -> bool:
        """شحنة **عالقة**: في الذاكرة والخط ليس في دورة أوتوماتيكية سليمة.

        (انظر الشرح الكامل في ``mixer_drain_service.StuckBatchState.has_stuck_batch`` —
        نفس القاعدة، لأن الشاشتين تقرآن نفس الواقع: البت مرفوع طوال الدورة الطبيعية.)
        """
        if not self.batch_in_memory:
            return False
        return not (self.auto_mode and self.sys_run)

    def to_public(self) -> dict[str, Any]:
        return {
            "phase": self.phase,
            "phase_label_ar": PHASE_LABELS_AR.get(self.phase, ""),
            "has_stuck_batch": self.has_stuck_batch,
            "batch_in_memory": self.batch_in_memory,
            "line_energised": self.line_energised,
            "mix_elapsed_s": self.mix_elapsed_s,
            "mix_remaining_s": self.mix_remaining_s,
            "mix_time_sp": self.mix_time_sp,
            "disch_elapsed_s": self.disch_elapsed_s,
            "disch_remaining_s": self.disch_remaining_s,
            "disch_time_sp": self.disch_time_sp,
            "mix_step": self.mix_step,
            "auto_mode": self.auto_mode,
            "sys_run": self.sys_run,
            "gate_open": self.gate_open,
            "mixer_running": self.mixer_running,
            "screw_running": self.screw_running,
            "final_screw_running": self.final_screw_running,
            "estimated_s": self.estimated_s,
        }


def _int(v: Any) -> int:
    try:
        return int(round(float(v)))
    except (TypeError, ValueError):
        return 0


def read_resume_plan(values: dict[str, Any] | None) -> ResumePlan:
    """اشتقاق مرحلة الباتشة من الوسوم المحفوظة في وحدة التحكم.

    الفصل بين مرحلتي الخلط والتفريغ لا يعتمد على ``MIX_STEP`` لأنه يُصفَّر مع
    الإيقاف، بل على الأزمنة نفسها:

    * ``MIX_ELAP_S < MIX_TIME_SP`` ⇒ الخلط لم ينته ⇒ **مرحلة خلط**.
    * ``MIX_ELAP_S ≥ MIX_TIME_SP`` و``DISCH_ELAP_S < DISCH_TM_SP`` ⇒ الخلط انتهى
      والتفريغ لم يكتمل ⇒ **مرحلة تفريغ**.
    * لا شحنة معلنة ⇒ **فارغ**.
    """
    val = values or {}
    mix_elap = _int(val.get("MIX_ELAP_S"))
    mix_sp = _int(val.get("MIX_TIME_SP"))
    disch_elap = _int(val.get("DISCH_ELAP_S"))
    disch_sp = _int(val.get("DISCH_TM_SP"))

    mix_has = bool(val.get("MIX_HAS_BCH"))
    dump = bool(val.get("DUMP_IN_PROG"))
    empty = bool(val.get("MIX_IS_EMPTY"))

    mix_remain_calc = max(0, mix_sp - mix_elap) if mix_sp else 0
    disch_remain_calc = max(0, disch_sp - disch_elap) if disch_sp else 0

    if not (mix_has or dump):
        phase = PHASE_EMPTY
    elif mix_sp and mix_elap < mix_sp:
        phase = PHASE_MIXING
    else:
        phase = PHASE_DISCHARGING

    # المتبقي المعلن من وحدة التحكم أدق من الحساب (فهي تحدّثه كل ثانية)؛
    # يُستعمل إن كان معقولاً، وإلا الحساب من المنقضي.
    mix_remain = _int(val.get("MIX_REM_S"))
    if mix_remain <= 0 or mix_remain > mix_sp:
        mix_remain = mix_remain_calc
    disch_remain = _int(val.get("DISCH_REM_S"))
    if disch_remain <= 0 or disch_remain > disch_sp:
        disch_remain = disch_remain_calc

    estimated = 0
    if phase == PHASE_MIXING:
        estimated = mix_remain + disch_sp
    elif phase == PHASE_DISCHARGING:
        estimated = disch_remain

    return ResumePlan(
        phase=phase,
        mix_elapsed_s=mix_elap,
        mix_remaining_s=mix_remain,
        mix_time_sp=mix_sp,
        disch_elapsed_s=disch_elap,
        disch_remaining_s=disch_remain,
        disch_time_sp=disch_sp,
        mix_has_bch=mix_has,
        dump_in_prog=dump,
        mix_is_empty=empty,
        mix_step=_int(val.get("MIX_STEP")),
        auto_mode=bool(val.get("AUTO_MODE")),
        sys_run=bool(val.get("SYS_RUN")),
        gate_open=bool(val.get("Q_GATE_MIX")),
        mixer_running=bool(val.get("Q_MIXER")),
        screw_running=bool(val.get("Q_SC_MIX")),
        final_screw_running=bool(val.get("Q_SAQ_FIN")),
        estimated_s=estimated,
    )


def prepare_blockers(plan: ResumePlan, *, min_hold_s: float = 5.0) -> list[str]:
    """أسباب رفض بدء الاستكمال — كل سبب جملة واحدة تُنفَّذ."""
    reasons: list[str] = []
    if plan.sys_run:
        reasons.append("الخط يعمل الآن (SYS_RUN=1) — أوقفه قبل الاستكمال؛ الزر مخصّص للخط المتوقف")
    if plan.auto_mode:
        reasons.append("مفتاح الوضع على «أوتوماتيكي» — حوّله إلى «يدوي» لأن الاستكمال يدوي لا سيكونس")
    if not plan.has_stuck_batch:
        reasons.append("لا توجد شحنة عالقة معلنة في الخلاط — لا شيء لاستكماله")
    return reasons


def resume_steps(plan: ResumePlan) -> list[dict[str, str]]:
    """التسلسل المعروض للمشغّل — يختلف باختلاف المرحلة، وهذا هو الفيصل."""
    if plan.phase == PHASE_MIXING:
        return [
            {"key": "stop", "title_ar": "الخط متوقف", "detail_ar": "تأكد أن كل المخارج مطفأة قبل البدء."},
            {"key": "manual", "title_ar": "الوضع يدوي", "detail_ar": "مفتاح الوضع ← يدوي."},
            {
                "key": "mix",
                "title_ar": f"إكمال الخلط ({plan.mix_remaining_s} ث)",
                "detail_ar": "يشغّل ساقية المنتج النهائي والبريمة والخلاط ويعدّ الزمن المتبقي للخلط من حيث توقّف.",
            },
            {
                "key": "disch",
                "title_ar": f"تفريغ الشحنة ({plan.disch_time_sp} ث)",
                "detail_ar": "يفتح بوابة التفريغ ويعدّ زمن التفريغ الكامل حتى تخرج الشحنة.",
            },
            {"key": "stop_end", "title_ar": "فصل الخط", "detail_ar": "يتوقف كل شيء — القرار بعدها للمشغّل."},
        ]
    if plan.phase == PHASE_DISCHARGING:
        return [
            {"key": "stop", "title_ar": "الخط متوقف", "detail_ar": "تأكد أن كل المخارج مطفأة قبل البدء."},
            {"key": "manual", "title_ar": "الوضع يدوي", "detail_ar": "مفتاح الوضع ← يدوي."},
            {
                "key": "mixer_on",
                "title_ar": "تشغيل الخلاط",
                "detail_ar": "الخلاط لا يُفرَّغ وهو ساكن — يُشغّل حتى تخرج الشحنة.",
            },
            {
                "key": "disch",
                "title_ar": f"تفريغ الشحنة ({plan.disch_remaining_s} ث متبقية)",
                "detail_ar": "يشغّل الساقية والبريمة ويفتح البوابة ويعدّ ما تبقّى من زمن التفريغ.",
            },
            {"key": "stop_end", "title_ar": "فصل الخط", "detail_ar": "يتوقف كل شيء — القرار بعدها للمشغّل."},
        ]
    return []


def cycle_finished_note(plan: ResumePlan) -> str:
    """نص الإعلان بعد انتهاء الاستكمال — يوضّح أن القرار للمشغّل."""
    return (
        "تم استكمال الشحنة العالقة وتفريغها. الخط مفصول الآن، والقرار لك: "
        "إصدار أمر شغل جديد، أو استكمال نفس الأمر إن كانت له باتشات متبقية، "
        "أو العودة للوضع الأوتوماتيكي والبدء من جديد."
    )
