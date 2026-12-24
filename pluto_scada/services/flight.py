"""Offline dose review. All quantities are net grams, times in ms; no PLC writes."""
from typing import Annotated
from pydantic import BaseModel, ConfigDict, Field, model_validator

Mass = Annotated[int, Field(ge=0, le=1500000)]


class Record(BaseModel):
    model_config = ConfigDict(strict=True, extra='forbid')
    bin: int = Field(ge=1, le=10)
    material: int = Field(gt=0)


class Settings(Record):
    enabled: bool
    medium: Mass
    slow: Mass
    initial: Mass
    lower: Mass
    upper: Mass
    settle: int = Field(gt=0, le=600000)
    division: int = Field(gt=0, le=1500000)

    @model_validator(mode='after')
    def limits(self):
        if not (self.medium > self.slow > self.initial and self.slow >= self.division
                and min(self.lower, self.upper) >= self.division):
            raise ValueError('راجع ترتيب مراحل السرعة والسماحية مقارنة بتقسيمة الميزان')
        return self


class Dose(Record):
    sequence: int = Field(gt=0)
    target: Mass
    used: Mass
    cut_ms: int = Field(gt=0)
    samples: list[list[int]] = Field(min_length=5, max_length=3000)
    stable: bool
    slowCut: bool
    automatic: bool
    calibrated: bool
    uninterrupted: bool
    faults: list[str]


def fresh(config, sequence=0):
    return dict(config=config.model_dump(), sequence=sequence, estimate=config.initial,
                count=0, absolute=0, last=None)


def learn(state, dose):
    cfg = Settings(**state['config'])
    if (dose.bin, dose.material) != (cfg.bin, cfg.material) or not cfg.enabled:
        raise ValueError('التعلم معطل أو الخامة لا تطابق الخزان')
    if dose.sequence <= state['sequence'] or dose.used != state['estimate']:
        raise ValueError('سجل مكرر أو قديم أو تعويض مختلف')
    if not (dose.stable and dose.slowCut and dose.automatic and dose.calibrated and dose.uninterrupted) or dose.faults:
        raise ValueError('لا تعلم من دورة غير مستقرة أو غير مكتملة أو بها أعطال')
    if dose.target <= max(dose.used, cfg.lower, cfg.upper) or dose.target + cfg.upper > 1500000:
        raise ValueError('الهدف خارج مجال المراجعة')
    previous = -1
    cut = None
    stable = []
    for point in dose.samples:
        if len(point) != 2:
            raise ValueError('كل عينة تتكون من الزمن والوزن')
        t, weight = point
        if not (previous < t <= 86400000 and 0 <= weight <= 1500000) or weight % cfg.division:
            raise ValueError('راجع ترتيب العينات وتقسيمة الميزان')
        previous = t
        if t == dose.cut_ms:
            cut = weight
        if t >= dose.cut_ms + cfg.settle:
            stable.append(weight)
    if (dose.samples[0] != [0, 0] or cut is None or cut < dose.target-dose.used or len(stable)<3
            or max(stable)-min(stable)>cfg.division):
        raise ValueError('يلزم صفر ابتدائي وعينة قطع وثلاث قراءات مستقرة بعد الاستقرار')
    actual = stable[-1]
    error = actual - dose.target
    if not -cfg.lower <= error <= cfg.upper or actual < cut:
        raise ValueError('الجرعة خارج السماحية أو الوزن النهائي أقل من وزن القطع')
    # Quarter-error integral correction, bounded to one division per accepted dose.
    step = min(cfg.division, abs(error)//4)
    estimate = max(0, min(cfg.slow-1, dose.target-1, dose.used + (step if error > 0 else -step)))
    return dict(state, sequence=dose.sequence, count=state['count']+1, estimate=estimate,
                absolute=state['absolute']+abs(error),
                last=dict(actual=actual, observed=actual-cut, error=error, target=dose.target,
                          cut_ms=dose.cut_ms, used=dose.used, samples=dose.samples))
