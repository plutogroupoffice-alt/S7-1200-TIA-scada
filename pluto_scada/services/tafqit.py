"""تفقيط المبالغ بالعربية — «خمسة آلاف جنيه مصري فقط لا غير».

سند القبض يُوقّعه العميل بخط يده. رقم واحد (`5,000.00`) قابل للتحريف أو القراءة
الخاطئة؛ النص المكتوب بالمحروف لا يقبل التأويل، ولهذا تشترطه الممارسة المحاسبية
على سندات القبض والصرف.

النطاق: 0 → 999,999,999,999.99 مع الأجزاء (قرش). البنية:
    units  → 1..9
    teens  → 10..19 (عشرات مفردة في العربية الفصحى)
    tens   → 20,30,...90
    hundreds → 100,200,...900
والتركيب: مئات + «و» + عشرات + «و» + آحاد، ثم المقياس ومضاعفاته.
"""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal

_ONCE = (
    "صفر", "واحد", "اثنان", "ثلاثة", "أربعة", "خمسة", "ستة", "سبعة", "ثمانية", "تسعة",
    "عشرة", "أحد عشر", "اثنا عشر", "ثلاثة عشر", "أربعة عشر", "خمسة عشر",
    "ستة عشر", "سبعة عشر", "ثمانية عشر", "تسعة عشر",
)
_TENS = (
    "", "", "عشرون", "ثلاثون", "أربعون", "خمسون", "ستون", "سبعون", "ثمانون", "تسعون",
)
_HUNDREDS = (
    "", "مئة", "مئتان", "ثلاثمئة", "أربعمئة", "خمسمئة", "ستمئة", "سبعمئة", "ثمانمئة", "تسعمئة",
)

# (اسم المفرد، المثنى، جمع 3-10، جمع 11+)
_SCALES = (
    ("", "", "", ""),
    ("ألف", "ألفان", "آلاف", "ألف"),
    ("مليون", "مليونان", "ملايين", "مليون"),
    ("مليار", "ملياران", "مليارات", "مليار"),
)

_CURRENCY_ONE, _CURRENCY_MANY = "جنيه", "جنيه"
_CENT_ONE, _CENT_MANY = "قرش", "قرش"


def _below_1000(n: int) -> str:
    """0..999 بالمحروف، بلا «و» زائدة في البداية."""
    parts: list[str] = []
    hundreds, rest = divmod(n, 100)
    if hundreds:
        parts.append(_HUNDREDS[hundreds])
    if rest:
        if rest < 20:
            parts.append(_ONCE[rest])
        else:
            tens, ones = divmod(rest, 10)
            parts.append(f"{_ONCE[ones]} و{_TENS[tens]}" if ones else _TENS[tens])
    return " و".join(parts)


def _scale_word(count: int, index: int) -> str:
    """اسم المقياس بصيغته الصحيحة: قطع/مثنى/جمع 3-10/جمع 11+."""
    one, two, few, many = _SCALES[index]
    if not one:
        return ""
    if count == 1:
        return one
    if count == 2:
        return two
    if 3 <= count <= 10:
        return few
    return many


def _group_words(n: int, index: int) -> str:
    """مجموعة ثلاثية واحدة (0..999) مع مقياسها."""
    if n == 0:
        return ""
    body = _below_1000(n)
    if index == 0:
        return body
    # العدد واحد أو اثنان يأتي بعده المقياس مباشرة بلا رقم: «ألف» لا «واحد ألف»
    if n == 1:
        return _SCALES[index][0]
    if n == 2:
        return _SCALES[index][1]
    return f"{body} {_scale_word(n, index)}"


def amount_in_words(amount: float | Decimal | int, currency: str = "جنيه") -> str:
    """تفقيط مبلغ مالي بالعربية، مع الأجزاء (قرش) عند وجودها.

    >>> amount_in_words(5000)
    'خمسة آلاف جنيه مصري فقط لا غير'
    >>> amount_in_words(1234.5)
    'ألف ومئتان وأربعة وثلاثون جنيهاً مصرياً وخمسون قرشاً فقط لا غير'
    """
    value = Decimal(str(amount)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    sign = ""
    if value < 0:
        sign = "سالب "
        value = -value

    whole = int(value)
    cents = int((value - whole) * 100)

    if whole == 0 and cents == 0:
        return f"{sign}صفر {currency} فقط لا غير"

    words: list[str] = []
    groups: list[int] = []
    n = whole
    while n > 0:
        groups.append(n % 1000)
        n //= 1000
    if len(groups) > len(_SCALES):
        raise ValueError("المبلغ أكبر من الحد الذي يدعمه التفقيط")

    for index in range(len(groups) - 1, -1, -1):
        # الواحد والاثنان يحملان صيغتهما داخل اسم العملة نفسها
        # («جنيه مصري واحد» / «جنيهان مصريان») — فلا يُكرَّر العدد قبلهما.
        if index == 0 and groups[index] in (1, 2) and len(groups) == 1:
            continue
        chunk = _group_words(groups[index], index)
        if chunk:
            words.append(chunk)

    text = " و".join(words) if words else ""

    if whole > 0:
        text = f"{text} {_currency_phrase(whole, currency)}".strip()

    if cents:
        cent_phrase = _currency_phrase(cents, "قرش")
        text = f"{text} و{cent_phrase}" if text else cent_phrase

    return f"{sign}{text} فقط لا غير"


def _currency_phrase(amount: int, currency: str) -> str:
    """صيغة العملة كما تُكتب على السندات المصرية: «خمسة آلاف جنيه مصري».

    المفرد والمثنى يأخذان صيغتهما الخاصة («جنيه مصري واحد» / «جنيهان مصريان»)،
    وما فوقهما يأتي العدد ثم «جنيه مصري» — وهي الصيغة المتعارف عليها في السندات،
    وليست صيغة العدد المعدود الكاملة.
    """
    if currency == "جنيه":
        if amount == 1:
            return "جنيه مصري واحد"
        if amount == 2:
            return "جنيهان مصريان"
        return "جنيه مصري"
    if currency == "قرش":
        if amount == 1:
            return "قرش واحد"
        if amount == 2:
            return "قرشان"
        return f"{_below_1000(amount)} قرشاً"
    return currency
