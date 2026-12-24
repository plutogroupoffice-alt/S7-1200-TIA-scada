"""ساعة المصنع في بناء بيانات العرض وفي فحصها.

عُرض خطأ حقيقي في CI: بين منتصف الليل والساعة ٢ فجراً بتوقيت القاهرة يكون تاريخ UTC
سابقاً لتاريخ المصنع، فكان باني القالب يختم «تاريخ البناء» بيوم، والمدقّق يقارن بيوم
أسبق فيرى مستندات اليوم نفسه «مستقبلية» ويفشل النشر بلا خلل في البيانات.

هذا الاختبار يبني قالباً صغيراً ثم يدقّقه في **عملية منفصلة** بنفس مسار CI، فيسقط
أي انحراف بين ساعتيهما مهما كان وقت التشغيل.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _run(args: list[str], cwd: Path) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, *args], cwd=str(cwd), capture_output=True, text=True, timeout=600
    )


def test_seed_and_verifier_agree_on_today(tmp_path: Path) -> None:
    db = tmp_path / "demo_small.db"
    built = _run(["scripts/build_demo_seed.py", "--days", "20", "--out", str(db)], ROOT)
    assert built.returncode == 0, built.stderr[-2000:] + built.stdout[-2000:]
    assert db.exists()

    out = _run(["scripts/verify_demo_data.py", "--db", str(db), "--json"], ROOT)
    payload = json.loads(out.stdout[out.stdout.index("{"):]) if "{" in out.stdout else {}
    failures = [c for c in payload.get("checks", []) if not c.get("ok")]
    assert out.returncode == 0, json.dumps(failures, ensure_ascii=False)[:2000]

    dates = [c for c in payload["checks"] if "مستقبلي" in c["check"]]
    assert dates, "فحص التواريخ المستقبلية غائب عن المدقّق"
    assert all(c["ok"] for c in dates)


def test_both_sides_read_the_plant_clock() -> None:
    sys.path.insert(0, str(ROOT))
    from pluto_scada.timeutil import local_today

    import importlib.util

    for script, attr in (
        ("scripts/build_demo_seed.py", "_plant_today"),
        ("scripts/verify_demo_data.py", "local_today"),
    ):
        spec = importlib.util.spec_from_file_location(
            Path(script).stem, ROOT / script
        )
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        value = getattr(module, attr)()
        as_text = value if isinstance(value, str) else value.isoformat()
        assert as_text == local_today(), script
