# متابعة تقرير تدقيق SCADA مع TIA V17 — commissioning

> **مرجع أرشيفي لـREQ2.** قرار رقم الواجهة أدناه يخص الأرشيف فقط؛ إصدار CHG1 الحالي يستخدم `DB_SCADA_CW [DB3]`. [دليل التشغيل الحالي](TIA_V17_RECEIVING_AR.md).

> Status: offline review only · Owner: Integration · Evidence revision: `cc4ef41` ([contract](../plc/legacy/commissioning_v17/siemens_contract.json), `tools/validate_mapping.py`). Verified: source projection and offline call references. Unverified: online DB layout and event-to-Q execution. Required: isolated FAT and signed site SAT. Last document commit: `git log -1 -- docs/AUDIT_SCADA_TIA_V17_AR.md`.

أساس المتابعة نص تدقيق 17 ديسمبر المرسل في المحادثة (P0–P2). لم يوجد هذا المسار في تاريخ الفرعين؛ AUDIT_SCADA_AR.md تدقيق آخر. لا نعتبر هذا النص نسخة حرفية من ملف مفقود.

المصدر: `origin/main:f4b70bc:feed control.zap17` SHA256 `b3aaaefa47502058b5dcd604aa7569c926ee03d726934c5fda4afbe41ec00e6e`. نجح CRC. فحص ساكن لا يستبدل TIA Online. لم يضف الأرشيف للفرع.

|العنصر|GitHub|feed control.zap17|OB1/Compile Evidence|النتيجة|
|---|---|---|---|---|
|CPU / FW|S7-1200|PEData.plf: CPU 1214C AC/DC/Rly 6ES7 214-1BG40-0XB0 V4.2|إفادة سابقة V4.2.1|نسخة الجهاز غير مؤكدة|
|IP / rack / slot|192.168.0.1:102 / 0 / 1 افتراضيات|نص IP مطابق؛ rack/slot غير مثبتين|—|مطابقة Online مطلوبة|
|DB_SCADA_CW|DB100 Standard|100، علامة 0|DB3 في سجل 11:20:43|تضارب نسختين، لا fallback ولا إثبات للـCPU|
|DB_BST106|رمزي|2، علامة 1|DB2|متسق مع optimized|
|DB_DoseSim / DoseInstance / BSTPoll|رمزي|1 / 6 / 7، علامة 1|1 / 6 / 7|متسق|
|Main → FC_DoseSim → FC_ManualRequests|مولد 05 يستدعي FC الطلبات|XRef 279 → 1127 → 1108|OB1، FC3، FC2 compiled|دليل مرجعي قوي لا يثبت التنفيذ الدوري|
|REQ2 / StartEvent / StopEvent|قرار وأحداث لدورة|فهرس بلوكات لا يكفي لاعتماد offsets|لا شهادة تحميل|لا مستهلك Q مثبت|
|Q2.0..Q8.0|49 قراءة|لا مراجع خرج مطلقة في addrs|—|فجوة تنفيذ محتملة، لا نستبعد العنونة غير المباشرة|
|I2.0..I5.7 / I0.0|32 حمل زائد وطوارئ|1108 bits 16..47 و1127 bit 0|—|متسق|
|polling|100ms مستهدف|ليس إعداد PLC|—|ليس ضمان زمن حقيقي|

قراءة استدلالية لسجلات PLF: بعد نهاية اسم البلوك مباشرة عند اللاحقة 21 20، الإزاحة +66 little-endian DWORD للأرقام و+37 لعلامة التحسين. DB_SCADA_CW يبدأ عند 704838 وDB_BST106 عند 702922. تمت مقارنة نمط الأرقام ببلوكات أخرى؛ ليست مواصفة Siemens. XRef.db: ربط objs.primaryObject بـ parts.id ثم مطابقة binary بعد OG داخل PLF. 279 يطابق OB_PCYCLE ومرجع FC_DoseSim في LAD. rels تربط 1127 كذلك بـ1063 و1079 و1107. addrs به 33 صفاً فقط. لا يمكن إثبات كل الشبكات أو النسخة المحملة من الفهرس. سجل التجميع السابق به أربعة تحذيرات FB1 وليس تجميعاً للمصدر الأحدث.

P0/P1: مسار F1 → manual-request → submit_manual → DB100 → FC2 → Decision وأحداث فقط. لم نجد إسناداً للمخارج في مصدر V17. استنتاج ذلك الأرشيف لا يغيّر عقد CHG1 الحالي، ولا يبيح كتابة Q مباشرة من SCADA. P2: راجع قيود الاتصالات والملاحة. [جدول القنوات](SIEMENS_V17_AUTHORITATIVE_MAPPING.md).
