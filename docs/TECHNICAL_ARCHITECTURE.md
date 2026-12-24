# PLUTO SCADA & FACTORY MANAGEMENT SYSTEM — المعمارية الهندسية والتقنية

**إعداد:** PLUTO INDUSTRIAL SOLUTIONS  
**الإصدار:** `1.0.0`

---

## 1. المعمارية البرمجية ذات الـ 9 طبقات المفصولة (Modular 9-Layer Architecture)

تم تصميم النظام وفق فصل صارم للمسؤوليات لضمان الاعتمادية الصناعية وقابلية التوسع لإضافة خطوط إنتاج مستقبلية (`Production_Line_2`, `Pelleting_Line`, ...):

1. **PLC Communication Driver (`pluto_scada/plc/driver.py`, `tag_catalog.py`)**:
   - يدعم بروتوكولي `Modbus TCP` و`Modbus RTU over TCP` عبر `PyModbus 3.x` غير المتزامن (`AsyncModbusTcpClient`)، مع ماسح شبكة صناعي لاكتشاف وحدات الـ PLC تلقائياً على الشبكة المحلية (`POST /api/plc/scan-network`).
   - يقرأ الـ `278` متغيراً الموثقة في `MIXING_LINE_VARS.CSV` عبر **7 طلبات قراءة مجمّعة (Atomic Block PDUs)**، ويقرأ السرينة الثانية `%Q1.0` بطلب تاسع **اختياري** لا يُسقط الإطار إن لم يكن الخرج موجوداً لضمان عدم تجزئة متغيرات الـ 32-bit (`DINT`/`REAL`) بترتيب الكلمات الصناعي لـ Kinco (`CDAB` افتراضياً مع قابلية الضبط).
   - يتضمن حماية منع تكرار الأوامر (`Anti-Duplicate Command Token Guard`)، والتحقق العكسي بعد الكتابة (`Read-Back Verification`)، واختبار الكتابة غير الحرجة (`%VW600`) قبل فتح صلاحية التحكم الحي (`CONTROL_ENABLED`).
2. **SCADA Runtime Engine (`pluto_scada/runtime/scada_runtime.py`)**:
   - يدير حلقة الاستقصاء الدورية (`Polling Loop`)، وإعادة الاتصال التلقائي، ومؤشر جودة البيانات الصريح (`LIVE`, `STALE`, `CACHED`, `DISCONNECTED`)، ومنحنى الوزن اللحظي المتحرك (`Live Trend`)، وبث الحالة الفورية عبر `WebSocket (/ws/scada)`، والنسخ الاحتياطي الدوري كل ساعة.
3. **Central Alarm & Equipment Tracker (`pluto_scada/runtime/alarm_manager.py`)**:
   - يراقب إنذارات الـ PLC الـ `13` بالإضافة إلى إنذار انقطاع الاتصال وإنذار نقص مخزون الخامات، ويحسب ساعات التشغيل الفعلية لكل معدة (`operating_seconds_live` منفصلة تماماً عن `operating_seconds_sim`).
4. **Automatic Batch Historian (`pluto_scada/runtime/historian.py`)**:
   - يواكب البنية المتوازية الحقيقية لبرنامج الـ PLC (`AUTO_STEP` للميزان بالتوازي مع `MIX_STEP` للخلاط).
   - يلتقط جميع الأحداث (`Weighing Started`, `Scale Zero Verified`, `Target Reached`, `Weighing Completed`, `Discharge Started`, `Mixing Started`, `Oil Dosing Completed`, `Batch Completed`, `Batch Aborted`) مع استرجاع الباتشات المفتوحة عند انقطاع الكهرباء (`Power-Loss Recovery`).
5. **Production & Work Order Engine (`pluto_scada/services/production_service.py`, `recipe_service.py`)**:
   - يدير دورة حياة التركيبات بإصدارات غير قابلة للتلاعب (`Immutable RecipeVersion`) مع فرض مجموع النسب `100.00%`، وحاسبة الخلطات والتكاليف الذكية (`1 / 10 / 100` باتشة أو بالطن)، وتحميل أوامر التشغيل المؤمّن إلى الـ PLC.
6. **Warehouse & Ledger Engine (`pluto_scada/services/inventory_service.py`)**:
   - يدير استلامات الخامات (القائم/الفارغ/الصافي)، والخصم الآلي للخامات والإضافة الآلية لمخزن المنتج التام فور اكتمال كل باتشة فعلية بدون أي تكرار، والقيود العكسية المحاسبية (`Reversing Transactions`)، وأذون التسليم المقيدة بالمتاح.
7. **Analytics & 18-Report Engine (`pluto_scada/services/analytics_service.py`, `report_service.py`)**:
   - مؤشرات أداء حقيقية `100%` محسوبة من `SQLite`، ومحرك تصدير ثنائي اللغة (`العربية RTL` مع تشكيل الحروف عبر `arabic-reshaper` + `python-bidi` و`English LTR`) بصيغ `Excel .xlsx` و`PDF` وطباعة `A4` شاملة **تذكرة وزن الباتشة (`Batch Weight Ticket`)**.
8. **Database & Backup Layer (`pluto_scada/db/engine.py`, `models.py`, `bootstrap.py`, `services/backup_service.py`)**:
   - محرك `SQLite` بوضع `WAL (Write-Ahead Logging)` وفرض المفاتيح الأجنبية `FOREIGN KEYS = ON`، يضم **31 جدولاً علائقياً مطبّعاً**، مع نسخ احتياطي حي عبر `sqlite3.Connection.backup()` وفحص سلامة `SHA-256` و`PRAGMA integrity_check`.
9. **API & Industrial Web UI (`pluto_scada/api/*.py`, `pluto_scada/web/*`)**:
   - واجهة `REST + WebSocket` محمية بنظام صلاحيات `RBAC` من **٥ أدوار وظيفية** وسجل مراجعة `Audit_Logs`، مع واجهة ويب صناعية تعمل `100% Offline` داخل الشبكة المحلية للمصنع دون أي اعتماد على الإنترنت الخارجي.

---

## 2. عدم التعارض مع شاشة Kinco GL100 HMI

- يعمل النظام كعميل `Modbus TCP Master` مستقل عبر منفذ الشبكة (`TCP 502`) بينما تعمل شاشة `Kinco GL100` بالتوازي.
- لا يكتب نظام `PLUTO SCADA` في متغيرات التشغيل إلا عند ضغط المشغل الصريح وتأكيده، وتُحفظ أوامر الأزرار اللحظية كنبضات قصيرة (`350ms`) مطابقة تماماً لسلوك شاشة `GL100`.
