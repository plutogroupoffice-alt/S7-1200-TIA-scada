> **Siemens V17 / CHG1:** `DB_SCADA_CW [DB3]` هو واجهة الوزن والتحكم في F1. لا تغيير لرقم البلوك في TIA ولا fallback إلى DB100. [تدقيق الأرشيف](docs/AUDIT_SCADA_TIA_V17_AR.md) و[خريطة REQ2](docs/SIEMENS_V17_AUTHORITATIVE_MAPPING.md) مراجع تاريخية وليسا إعدادات لهذا الإصدار.

**S7-1200 / F1، إصدار 2.11.46:** [مصادر CHG1 الحالية ودليل متابعة الشحن بالنظر](docs/TIA_V17_RECEIVING_AR.md) · [إعدادات الخزانات العلوية](docs/F1_UPPER_TANK_SETTINGS_AR.md). العرض من صورة PLC ولا يثبت حركة أو وضع بوابة. التشغيل مع الأحمال مشروط بمراجعة الموقع؛ لا تُغيّر التعشيقات من أجل العرض.

# Pluto SCADA Studio — نظام الإسكادا وإدارة المصنع (`PLUTO GROUP`)

## مصادر Siemens V17 الحالية — استقبال الخامات

- `plc/current/mapping/IO.csv` هو مصدر العناوين البرمجي الوحيد. تقرأه الواجهة عبر `LineReview.ts` ويستخدمه الخادم ومولد الحزمة. 31 مدخل أوفرلود و49 مخرجًا، بالإضافة إلى دخل السلامة `%I0.0`. لا توجد إثباتات دوران أو موضع مستقلة في خريطة المخارج. لا تُعامل غياب المدخل كإثبات حماية.
- مصادر CHG1 الخمسة في `plc/current/tia_v17/line_control/`؛ ينشئ `python -m tools.package_release` الحزم وجدول `F1_IO` بصيغة استيراد TIA V17. ثابت `SCADA_DB` في `pluto_scada/plc/line_control.py` يربط SCADA بـDB3. لا تعدّل ملفات ZIP المولدة. مولد Shared Dose وملفات المحاكاة ليست حزمة خط التشغيل.
- نُقلت ملفات EL101 ومراجعة التنسيب V15 إلى `plc/legacy/` لعزل الاختبارات التاريخية، لا لتغيير سلوكها. لا توجد شجرة Siemens ثانية. `frontend/src/routing.ts` للسجلات و`App.tsx` لتعريف صلاحيات ووجهات القوائم.
- أدوات التطوير: Python 3.12، `python -m pip install -r requirements.txt jsonschema==4.25.1` ثم `python tools/validate_mapping.py`. هذا فحص أرشيف REQ2 التاريخي ويتطلب وجود commit الأرشيف المثبّت محليًا أو تمرير `--archive` مع مسار الأرشيف. يعرض `--schema` مخطط JSON لسجل الأدلة غير المعتمد للتشغيل، ولا ينشئ عقد تشغيل. يفحص CI نسخة الأرشيف على main ويوقف التحقق عند تغيّرها لحين مراجعة بشرية. `--strict` محظور حاليًا لغياب دليل ميداني مستقل؛ ليس إصداراً إنتاجياً.
- يراجع مسؤول التكامل الأدلة قبل تعديل البصمات. لا تكفي مطابقة المصدر لإثبات إسناد المخارج أو الرقم على CPU. لم يُعتمد `siemens_contract.json` بعد. العقود المستقلة تختبرها `tests/test_batch_contract.py` و`tests/test_line_contract_ci.py` و`tests/test_s7.py`، ولا يقرأ التنفيذ تقارير Markdown.

## المشروع المرجعي Kinco — وصف تاريخي لا يخص Siemens

**الإصدار المرجعي الموصوف أدناه:** `2.10.1` · **وحدة التحكم:** `Kinco CPU K606-24DR` (`KincoBuilder`) · **شاشة التشغيل:** `Kinco GL100` (`Kinco DTools`)

نظام تحكم وتشغيل مصنع أعلاف متكامل يعمل **محلياً بالكامل (Offline / LAN)** على جهاز واحد:
واجهة ويب صناعية عربية + خادم `FastAPI` + قاعدة `SQLite`، تراقب وتتحكم في خط الخلط والتنسيب عبر
`Modbus TCP`، وتُسجّل كل باتشة فعلياً من الميزان، وتستهلك الخامات آلياً، وتُصدر المنتج التام
والفواتير والكشوف وميزان المراجعة — دون أي اعتماد على الإنترنت.

| الجزء | الموضع |
|---|---|
| برنامج الـ PLC (381 شبكة `IL`) | `MAIN_MAIN.ilp` · `VAR_GLOBAL.kgv` |
| شاشات الـ HMI (`Kinco DTools`) | `HMI_*.csv` · `HMI_README.md` · `HMI_SETTINGS_GUIDE.xlsx` |
| الخادم والخدمات | `pluto_scada/` |
| الواجهة (React 19) | `frontend/` |
| الاختبارات | `tests/` |
| التوثيق الكامل | `docs/` |
| التغليف لمثبّت ويندوز | `packaging_win/` · `.github/workflows/build-windows-installer.yml` |

## التشغيل من المصدر

```bash
python -m venv .venv
.venv/bin/pip install -r requirements.txt          # ويندوز: .venv\Scripts\pip
.venv/bin/python run_pluto_scada.py --open-browser # يفتح المتصفح على 127.0.0.1:8000
```

الدخول الأول: `admin` / `Pluto@2026` — **غيّرها من شاشة «إدارة النظام ← المستخدمون والصلاحيات» فوراً**.
لإلغاء بيانات العرض: `PLUTO_DEMO_DATA=0`.

## الأدوار الخمسة (لا يوجد غيرها)

`admin` · `manager` · `accountant` · `warehouse` · `operator` — لكل دور شاشته وصلاحياته،
والخادم هو الحاجز الأمني النهائي. راجع `docs/ROLE_SCREEN_TREES_FIVE_ROLES_AR.md`.

## الاختبارات

```bash
.venv/bin/python -m pytest -q tests
```

## بناء مثبّت ويندوز

يُبنى على GitHub Actions فقط (Windows runner):

شغّل `Windows S7 installer` يدويًا من Actions بعد تحديث `pluto_scada/__init__.py` لإصدار جديد. لا تستبدل إصدارًا منشورًا.

## Siemens S7-1200 — TIA Portal V15

- أرشيف اختبار V15 فقط: [plc/legacy/el101](plc/legacy/el101/). ابدأ بقراءة تعليمات الاختبار ثم استورد 01 و02 و03 بالترتيب. ملف `.db` هنا نص Siemens وليس قاعدة بيانات.
- أنشئ الحزمة من الجذر بالأمر `python tools/package_tia.py`. الملف الناتج في `dist/` للنشر في Releases فقط.
- `MB10` لأوامر الساقية، `Q0.0` للخرج و`I0.0` للأوفرلود. للاختبار المعزول فقط، لم يُعتمد على عتاد فعلي.
- تبقى مراجع Kinco في الجذر لاعتماد أدوات التغليف والاختبارات على مساراتها. قاعدة العرض في `demo_data` عينة لاختبار السجلات وليست قاعدة تشغيل.

## وثائق أساسية

- `README_PROJECT.md` — الدليل الهندسي الكامل للـ PLC وشاشات الـ HMI والمتغيرات.
- `docs/TECHNICAL_ARCHITECTURE.md` — المعمارية التسع طبقية.
- `docs/ARENA_AI_PLUTO_SCADA_PLATFORM_PLAN.md` — خطة تحويل النظام إلى منصة قابلة للتهيئة.
- `docs/AUDIT_SCADA_AR.md` — تقرير التدقيق الأمني وسجل الإصلاحات.
- `docs/RELEASE_2_10_5_AR.md` — ما تغيّر في هذا الإصدار (إصلاح مجاميع الجداول).
- `docs/RELEASE_2_10_4_AR.md` — شعار بلوتو جروب في صفحة الدخول.
- `docs/RELEASE_2_10_3_AR.md` — السرينة الثانية على `%Q1.0` في وحدة التحكم والشاشة.
- `docs/kinco/KINCO_TWO_SIRENS_PACK_AR.md` — تفصيل تعديلات حزمة KincoBuilder وDTools وحدودها.
- `PLC_WIRING_TWO_SIRENS_DRAFT_AR.docx` — مسودة مخطط توصيل السرينتين (أربع صفحات).
- `docs/ARCHIVE_NOTICE_AR.md` — لماذا نُقلت مستندات الإصدارات القديمة إلى `docs/archive/`.

> **حد السلامة:** هذا النظام **ليس دائرة سلامة**. لا يستبدل مفتاح الطوارئ ولا مرحّلات الأمان ولا
> الحماية الحرارية. تبقى منطقية السلامة في الـ PLC والعتاد، ويعمل النظام كمراقب ومنسّق فقط.
