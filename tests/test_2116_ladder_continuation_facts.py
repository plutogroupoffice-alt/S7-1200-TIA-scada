# -*- coding: utf-8 -*-
"""2.11.6 — حراسة حقائق برنامج وحدة التحكم التي بُنيت عليها إصلاحات هذه النسخة.

هذه الاختبارات لا تختبر الساسكادا؛ تختبر **ملف البرنامج نفسه** (`MAIN_MAIN.ilp`)
لأن جوهر شكوى المشغّل — «العدّاد واقف على قيمته القديمة حتى في الاتش إم آي» —
سببه برمجي في الوحدة لا في الشاشة. ربط الشكوى بسطور البرنامج يمنع أن يُعاد
تشخيصها لاحقاً على أنها عطل شبكة أو مقياس أو شاشة.

القاعدة: لو تغيّر البرنامج بحيث صارت هذه الحقائق غير صحيحة، تسقط هذه الاختبارات
ويعرف من عدّله أن على الساسكادا أن تتغيّر معه.
"""
from __future__ import annotations

import pathlib
import re

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
ILP = ROOT / "MAIN_MAIN.ilp"


def _text() -> str:
    """نص البرنامج بترميزه الحقيقي (cp1256 كما يقرأه KincoBuilder)."""
    raw = ILP.read_bytes()
    return raw.decode("cp1256").replace("\r\n", "\n")


def _network(no: int) -> list[str]:
    """أسطر شبكة واحدة بلا تعليقات — للفحص البنيوي على التعليمات فقط."""
    lines = _text().split("\n")
    out: list[str] = []
    inside = False
    for line in lines:
        s = line.strip()
        if re.fullmatch(r"\(\* Network (\d+) \*\)", s):
            inside = int(re.fullmatch(r"\(\* Network (\d+) \*\)", s).group(1)) == no
            continue
        if inside and s and not s.startswith("(*"):
            out.append(s)
    return out


def _instructions(no: int) -> list[str]:
    return [ln.split()[0].upper() for ln in _network(no) if ln.split()]


# --------------------------------------------------------------------------- #
# 1) لماذا لا يعدّ الخلاط في الوضع اليدوي
# --------------------------------------------------------------------------- #
def test_mix_counter_requires_auto_mode_and_sys_run() -> None:
    """الشبكة 226: عدّاد الخلط لا يعمل إلا داخل دورة أوتوماتيكية شغّالة.

    هذا هو سبب «التايمر واقف على قيمته القديمة»: التفريغ/الاستكمال يدوي
    (`AUTO_MODE=0` أو `SYS_RUN=0`) ⇒ `ADD 1, MIX_ELAP_S` لا يُنفَّذ أبداً.
    """
    lines = _network(226)
    operands = [ln for ln in lines if ln.startswith(("LD ", "AND ", "ANDN ", "OR ", "ORN "))]
    assert any("AUTO_MODE" in ln for ln in operands), "الشبكة 226 لم تعد تشترط AUTO_MODE"
    assert any("SYS_RUN" in ln for ln in operands), "الشبكة 226 لم تعد تشترط SYS_RUN"
    assert any("ADD" in ln and "MIX_ELAP_S" in ln for ln in lines), "عدّاد الخلط لم يبقَ في الشبكة 226"


def test_discharge_counter_requires_auto_mode_and_sys_run() -> None:
    """الشبكة 237: نفس القاعدة لعدّاد التفريغ."""
    lines = _network(237)
    operands = [ln for ln in lines if ln.startswith(("LD ", "AND ", "ANDN ", "OR ", "ORN "))]
    assert any("AUTO_MODE" in ln for ln in operands), "الشبكة 237 لم تعد تشترط AUTO_MODE"
    assert any("SYS_RUN" in ln for ln in operands), "الشبكة 237 لم تعد تشترط SYS_RUN"
    assert any("ADD" in ln and "DISCH_ELAP_S" in ln for ln in lines), "عدّاد التفريغ لم يبقَ في الشبكة 237"


# --------------------------------------------------------------------------- #
# 2) لماذا تحرير الذاكرة لا يعني «انتهى التفريغ»
# --------------------------------------------------------------------------- #
def test_manual_drain_clears_memory_and_timers_after_three_seconds() -> None:
    """الشبكة 49/50: فتح البوابة يدوياً 3 ثوانٍ (T37, 30 × 100 مللي) يحرّر الشحنة.

    المقصود أن نُثبّت أن التحرير يحدث **قبل** نهاية التفريغ الميكانيكي: لهذا
    يبقى `drain` محتفظاً بالبوابة مفتوحة النافذة كاملة بدل الخروج عند أول تحرير.
    """
    assert any("Q_GATE_MIX" in ln for ln in _network(49))
    assert any("TON" in ln and "T37" in ln and "30" in ln for ln in _network(49))
    clear = _network(50)
    assert any("MAN_CLR_DN" in ln for ln in clear)
    assert any("MIX_ELAP_S" in ln and ln.startswith("MOVE") for ln in clear)
    assert any(ln.startswith("R ") and "MIX_HAS_BCH" in ln for ln in clear), (
        "تحرير ذاكرة الشحنة لم يبقَ في الشبكة 50"
    )


# --------------------------------------------------------------------------- #
# 3) لماذا كانت كتابة «إغلاق البوابة» تعيد فتحها
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    "net,pulse,aux",
    [
        (118, "SW_GATE_MIX", "AUX_MAN_MXG"),
        (106, "SW_SC_MIX", "AUX_MAN_SCMX"),
        (100, "SW_SAQ_FIN", "AUX_MAN_SQFN"),
    ],
)
def test_manual_buttons_are_toggles_not_level_coils(net: int, pulse: str, aux: str) -> None:
    """أزرار المعدّات في الوضع اليدوي **مبدّلات**: كل لمسة تعكس النقطة المساعدة.

    لهذا فإن الأمر الثاني في تسلسل التفريغ (الغلق/الإيقاف) لا يجوز أن يُرسل
    كأنه «تشغيل»؛ البرنامج يقرأ الحافة لا القيمة، والساسكادا كانت تكتب `True`
    في خطوة الإغلاق — أي تعيد الفتح. الشبكة 118 تفرّغ الأمر فور التقاطه،
    والشبكات التالية تُقلب النقطة المساعدة عند اللمسة الثانية.
    """
    release = _network(net)
    assert any(ln.startswith("LD ") and pulse in ln for ln in release)
    assert any(ln.startswith("R ") and pulse in ln for ln in release), (
        f"الشبكة {net}: {pulse} لم يبقَ ملفاً لحظياً يُفرَّغ تلقائياً"
    )
    # شبكة اللمسة الثانية: S عند الإيقاف و R عند التشغيل — أي تبديل
    toggle = _network(net + 2)
    assert any(ln.startswith("S ") and aux in ln for ln in toggle), f"الشبكة {net + 2}: لا توجد لمسة تشغيل"
    assert not any(ln.startswith("MOVE") for ln in toggle)


# --------------------------------------------------------------------------- #
# 4) لماذا لا يستطيع «الاستكمال» أن يُكمل العدّ من الشاشة
# --------------------------------------------------------------------------- #
def test_stop_network_zeroes_the_sequence_but_keeps_the_timers() -> None:
    """الشبكات 137/64/57 تصفّر الخطوات ولا تمسّ الأزمنة — ولهذا تبقى صحيحة.

    هذا ما بُني عليه وعد «القيم محفوظة»: `MIX_ELAP_S` تبقى، `MIX_STEP` يُصفَّر.
    وهو أيضاً سبب عجز الشبكتين 226/237 عن العدّ بعد التوقف (لا خطوة خلط).
    """
    for net in (57, 64, 137):
        lines = _network(net)
        assert any(ln.startswith("MOVE") and "MIX_STEP" in ln for ln in lines), (
            f"الشبكة {net} لم تعد تصفّر MIX_STEP"
        )
        assert not any(ln.startswith("MOVE") and "MIX_ELAP_S" in ln for ln in lines), (
            f"الشبكة {net} بدأت تصفّر MIX_ELAP_S — وعدُ حفظ الزمن لم يبقَ صحيحاً"
        )


def test_only_auto_cycle_networks_zero_the_elapsed_timers() -> None:
    """لا شيء يصفّر زمن الخلط/التفريغ إلا التفريغ اليدوي المكتمل أو بداية دورة أوتوماتيكية.

    الثلاث المسموحة، وكلها لحظات مشروعة:
      • 50  — تفريغ يدوي مكتمل (تحرير الذاكرة مع الأزمنة)
      • 220 — تأكيد غلق بوابة الميزان وبدء دورة خلط جديدة
      • 234 — انتقال سيكونس الخلاط من 50 إلى 70 (بداية التفريغ، لا نهاية الدورة)

    إن ظهر تصفير رابع في أي شبكة أخرى فإن «القيم محفوظة بعد التوقف» تصبح غير
    صحيحة ويجب مراجعة تقرير الاستكمال قبل شحنه.
    """
    allowed = {50, 220, 234}
    found: set[int] = set()
    current = None
    for line in _text().split("\n"):
        s = line.strip()
        m = re.fullmatch(r"\(\* Network (\d+) \*\)", s)
        if m:
            current = int(m.group(1))
            continue
        if current and s.startswith("MOVE") and ("0, MIX_ELAP_S" in s or "0, DISCH_ELAP_S" in s):
            found.add(current)
    assert found <= allowed, f"تصفير جديد لأزمنة الدورة في الشبكات {sorted(found - allowed)} — راجع الاستكمال"
