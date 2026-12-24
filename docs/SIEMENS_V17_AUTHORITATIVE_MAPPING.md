# عقد المصدر REQ2 — غير معتمد ميدانياً

> **خريطة REQ2 التاريخية فقط.** لا تنطبق عناوين DB100 هنا على CHG1 الحالي، الذي يستخدم `DB_SCADA_CW [DB3]`. [عقد الإصدار الحالي](TIA_V17_RECEIVING_AR.md).
[دليل المقارنة](AUDIT_SCADA_TIA_V17_AR.md). كل offsets التالية تخص DB100 Standard وفق generator واختبار العقد، غير متحققة فردياً في الأرشيف أو Online. R/W من منظور التطبيق؛ internal لا يُقرأ وظيفياً. لا تعديل على الخريطة. IO.csv هو المصدر. channel = 8×(byte−2)+bit+1. لكل صف Q: الحدث يحمل رقم القناة، النجاح النظري ON=1 (TK: 11/12/13)، OFF=2. رفض 3 غير صالح، 4 وضع/طوارئ، 5 حمل زائد، 6 تهيئة، 7 مشغول. Q بعد التنفيذ مجهول لجميع الصفوف. لا توجد feedback مستقلة. المسارات تحت /api/plc/s7/.

|Tag|PLC Address|Type|Read/Write|Meaning|SCADA Endpoint|PLC Logic|Feedback|Alarm/Interlock|
|---|---|---|---|---|---|---|---|---|
|Emergency_OK|%I0.0|Bool|internal|NC|line-io (alarm)|FC3|input|low trip|
|Signature|DB100.DBW0|Word|R|Signature|line-io|REQ2|—|—|
|Quality|DB100.DBW2|Word|R|Quality|line-io|REQ2|—|—|
|Weight_kg|DB100.DBD4|Real|R|Weight_kg|line-io|REQ2|—|—|
|MonitorProtocol|DB100.DBD8|DWord|R|MonitorProtocol|line-io|REQ2|—|—|
|ReviewRequest|DB100.DBW12|Word|W|ReviewRequest|review-mode|REQ2|—|—|
|ReviewMode|DB100.DBW14|Word|R|ReviewMode|line-io|REQ2|—|—|
|EmergencyState|DB100.DBW16|Word|R|EmergencyState|line-io|REQ2|—|—|
|SeenHealthy|DB100.DBX18.0|Bool|internal|SeenHealthy|internal|REQ2|—|—|
|AckArmed|DB100.DBX18.1|Bool|internal|AckArmed|internal|REQ2|—|—|
|RequestPacket|DB100.DBD20|DWord|W|RequestPacket|manual-request|REQ2|—|—|
|Decision|DB100.DBD24|DWord|R|Decision|manual-request|REQ2|—|—|
|StartEvent|DB100.DBW28|Word|internal|StartEvent|internal|REQ2|—|—|
|StopEvent|DB100.DBW30|Word|internal|StopEvent|internal|REQ2|—|—|
|SessionReady|DB100.DBX32.0|Bool|internal|SessionReady|internal|REQ2|—|—|
|RequestedTK|DB100.DBW34|Word|R|RequestedTK|line-io|REQ2|—|—|
|RequestedSpeed|DB100.DBW36|Word|R|RequestedSpeed|line-io|REQ2|—|—|
|srw_1_ov|%I2.0|Bool|R|overload|line-io|FC2|trip only|1|
|saq_1_ov|%I2.1|Bool|R|overload|line-io|FC2|trip only|1|
|srw_2_ov|%I2.2|Bool|R|overload|line-io|FC2|trip only|1|
|srw_3_ov|%I2.3|Bool|R|overload|line-io|FC2|trip only|1|
|saq_2_ov|%I2.4|Bool|R|overload|line-io|FC2|trip only|1|
|srw_4_ov|%I2.5|Bool|R|overload|line-io|FC2|trip only|1|
|mill_1_ov|%I2.6|Bool|R|overload|line-io|FC2|trip only|1|
|srw_5_ov|%I2.7|Bool|R|overload|line-io|FC2|trip only|1|
|saq_3_ov|%I3.0|Bool|R|overload|line-io|FC2|trip only|1|
|mix_1_ov|%I3.1|Bool|R|overload|line-io|FC2|trip only|1|
|srw_6_ov|%I3.2|Bool|R|overload|line-io|FC2|trip only|1|
|saq_4_ov|%I3.3|Bool|R|overload|line-io|FC2|trip only|1|
|vaib_1_ov|%I3.4|Bool|R|overload|line-io|FC2|trip only|1|
|mill_2_ov|%I3.5|Bool|R|overload|line-io|FC2|trip only|1|
|mix_2_ov|%I3.6|Bool|R|overload|line-io|FC2|trip only|1|
|srw_7_ov|%I3.7|Bool|R|overload|line-io|FC2|trip only|1|
|saq_5_ov|%I4.0|Bool|R|overload|line-io|FC2|trip only|1|
|srw_8_ov|%I4.1|Bool|R|overload|line-io|FC2|trip only|1|
|srw_9_ov|%I4.2|Bool|R|overload|line-io|FC2|trip only|1|
|f_mill_1_ov|%I4.3|Bool|R|overload|line-io|FC2|trip only|1|
|f_mill_2_ov|%I4.4|Bool|R|overload|line-io|FC2|trip only|1|
|tk_1_ov|%I4.5|Bool|R|overload|line-io|FC2|trip only|1|
|tk_2_ov|%I4.6|Bool|R|overload|line-io|FC2|trip only|1|
|tk_3_ov|%I4.7|Bool|R|overload|line-io|FC2|trip only|1|
|tk_4_ov|%I5.0|Bool|R|overload|line-io|FC2|trip only|1|
|tk_5_ov|%I5.1|Bool|R|overload|line-io|FC2|trip only|1|
|tk_6_ov|%I5.2|Bool|R|overload|line-io|FC2|trip only|1|
|tk_7_ov|%I5.3|Bool|R|overload|line-io|FC2|trip only|1|
|tk_8_ov|%I5.4|Bool|R|overload|line-io|FC2|trip only|1|
|tk_9_ov|%I5.5|Bool|R|overload|line-io|FC2|trip only|1|
|tk_10_ov|%I5.6|Bool|R|overload|line-io|FC2|trip only|1|
|blawer_ov|%I5.7|Bool|R|overload|line-io|FC2|trip only|1|
|srw_1|%Q2.0|Bool|R|channel 1|manual-request / line-io|StartEvent/StopEvent=1; no writer proven|UNAVAILABLE|%I2.0|
|saq_1|%Q2.1|Bool|R|channel 2|manual-request / line-io|StartEvent/StopEvent=2; no writer proven|UNAVAILABLE|%I2.1|
|srw_2|%Q2.2|Bool|R|channel 3|manual-request / line-io|StartEvent/StopEvent=3; no writer proven|UNAVAILABLE|%I2.2|
|srw_3|%Q2.3|Bool|R|channel 4|manual-request / line-io|StartEvent/StopEvent=4; no writer proven|UNAVAILABLE|%I2.3|
|saq_2|%Q2.4|Bool|R|channel 5|manual-request / line-io|StartEvent/StopEvent=5; no writer proven|UNAVAILABLE|%I2.4|
|srw_4|%Q2.5|Bool|R|channel 6|manual-request / line-io|StartEvent/StopEvent=6; no writer proven|UNAVAILABLE|%I2.5|
|tk_1|%Q2.6|Bool|R|channel 7|manual-request / line-io|StartEvent/StopEvent=7; no writer proven|UNAVAILABLE|%I4.5|
|tk_2|%Q2.7|Bool|R|channel 8|manual-request / line-io|StartEvent/StopEvent=8; no writer proven|UNAVAILABLE|%I4.6|
|tk_3|%Q3.0|Bool|R|channel 9|manual-request / line-io|StartEvent/StopEvent=9; no writer proven|UNAVAILABLE|%I4.7|
|tk_4|%Q3.1|Bool|R|channel 10|manual-request / line-io|StartEvent/StopEvent=10; no writer proven|UNAVAILABLE|%I5.0|
|tk_5|%Q3.2|Bool|R|channel 11|manual-request / line-io|StartEvent/StopEvent=11; no writer proven|UNAVAILABLE|%I5.1|
|tk_6|%Q3.3|Bool|R|channel 12|manual-request / line-io|StartEvent/StopEvent=12; no writer proven|UNAVAILABLE|%I5.2|
|tk_7|%Q3.4|Bool|R|channel 13|manual-request / line-io|StartEvent/StopEvent=13; no writer proven|UNAVAILABLE|%I5.3|
|tk_8|%Q3.5|Bool|R|channel 14|manual-request / line-io|StartEvent/StopEvent=14; no writer proven|UNAVAILABLE|%I5.4|
|tk_9|%Q3.6|Bool|R|channel 15|manual-request / line-io|StartEvent/StopEvent=15; no writer proven|UNAVAILABLE|%I5.5|
|tk_10|%Q3.7|Bool|R|channel 16|manual-request / line-io|StartEvent/StopEvent=16; no writer proven|UNAVAILABLE|%I5.6|
|mill_1|%Q4.0|Bool|R|channel 17|manual-request / line-io|StartEvent/StopEvent=17; no writer proven|UNAVAILABLE|%I2.6|
|f_mill_1|%Q4.1|Bool|R|channel 18|manual-request / line-io|StartEvent/StopEvent=18; no writer proven|UNAVAILABLE|%I4.3|
|srw_5|%Q4.2|Bool|R|channel 19|manual-request / line-io|StartEvent/StopEvent=19; no writer proven|UNAVAILABLE|%I2.7|
|saq_3|%Q4.3|Bool|R|channel 20|manual-request / line-io|StartEvent/StopEvent=20; no writer proven|UNAVAILABLE|%I3.0|
|mix_1|%Q4.4|Bool|R|channel 21|manual-request / line-io|StartEvent/StopEvent=21; no writer proven|UNAVAILABLE|%I3.1|
|srw_6|%Q4.5|Bool|R|channel 22|manual-request / line-io|StartEvent/StopEvent=22; no writer proven|UNAVAILABLE|%I3.2|
|saq_4|%Q4.6|Bool|R|channel 23|manual-request / line-io|StartEvent/StopEvent=23; no writer proven|UNAVAILABLE|%I3.3|
|vaib_1|%Q4.7|Bool|R|channel 24|manual-request / line-io|StartEvent/StopEvent=24; no writer proven|UNAVAILABLE|%I3.4|
|mill_2|%Q5.0|Bool|R|channel 25|manual-request / line-io|StartEvent/StopEvent=25; no writer proven|UNAVAILABLE|%I3.5|
|f_mill_2|%Q5.1|Bool|R|channel 26|manual-request / line-io|StartEvent/StopEvent=26; no writer proven|UNAVAILABLE|%I4.4|
|mix_2|%Q5.2|Bool|R|channel 27|manual-request / line-io|StartEvent/StopEvent=27; no writer proven|UNAVAILABLE|%I3.6|
|srw_7|%Q5.3|Bool|R|channel 28|manual-request / line-io|StartEvent/StopEvent=28; no writer proven|UNAVAILABLE|%I3.7|
|saq_5|%Q5.4|Bool|R|channel 29|manual-request / line-io|StartEvent/StopEvent=29; no writer proven|UNAVAILABLE|%I4.0|
|srw_8|%Q5.5|Bool|R|channel 30|manual-request / line-io|StartEvent/StopEvent=30; no writer proven|UNAVAILABLE|%I4.1|
|srw_9|%Q5.6|Bool|R|channel 31|manual-request / line-io|StartEvent/StopEvent=31; no writer proven|UNAVAILABLE|%I4.2|
|sarena|%Q5.7|Bool|R|channel 32|manual-request / line-io|StartEvent/StopEvent=32; no writer proven|UNAVAILABLE|—|
|gt_1|%Q6.0|Bool|R|channel 33|manual-request / line-io|StartEvent/StopEvent=33; no writer proven|UNAVAILABLE|—|
|gt_2|%Q6.1|Bool|R|channel 34|manual-request / line-io|StartEvent/StopEvent=34; no writer proven|UNAVAILABLE|—|
|gt_3|%Q6.2|Bool|R|channel 35|manual-request / line-io|StartEvent/StopEvent=35; no writer proven|UNAVAILABLE|—|
|gt_4|%Q6.3|Bool|R|channel 36|manual-request / line-io|StartEvent/StopEvent=36; no writer proven|UNAVAILABLE|—|
|gt_5|%Q6.4|Bool|R|channel 37|manual-request / line-io|StartEvent/StopEvent=37; no writer proven|UNAVAILABLE|—|
|gt_6|%Q6.5|Bool|R|channel 38|manual-request / line-io|StartEvent/StopEvent=38; no writer proven|UNAVAILABLE|—|
|gt_7|%Q6.6|Bool|R|channel 39|manual-request / line-io|StartEvent/StopEvent=39; no writer proven|UNAVAILABLE|—|
|gt_8|%Q6.7|Bool|R|channel 40|manual-request / line-io|StartEvent/StopEvent=40; no writer proven|UNAVAILABLE|—|
|gt_9|%Q7.0|Bool|R|channel 41|manual-request / line-io|StartEvent/StopEvent=41; no writer proven|UNAVAILABLE|—|
|gt_10|%Q7.1|Bool|R|channel 42|manual-request / line-io|StartEvent/StopEvent=42; no writer proven|UNAVAILABLE|—|
|gt_11|%Q7.2|Bool|R|channel 43|manual-request / line-io|StartEvent/StopEvent=43; no writer proven|UNAVAILABLE|—|
|gt_12|%Q7.3|Bool|R|channel 44|manual-request / line-io|StartEvent/StopEvent=44; no writer proven|UNAVAILABLE|—|
|gt_13|%Q7.4|Bool|R|channel 45|manual-request / line-io|StartEvent/StopEvent=45; no writer proven|UNAVAILABLE|—|
|gt_14|%Q7.5|Bool|R|channel 46|manual-request / line-io|StartEvent/StopEvent=46; no writer proven|UNAVAILABLE|—|
|gt_15|%Q7.6|Bool|R|channel 47|manual-request / line-io|StartEvent/StopEvent=47; no writer proven|UNAVAILABLE|—|
|gt_16|%Q7.7|Bool|R|channel 48|manual-request / line-io|StartEvent/StopEvent=48; no writer proven|UNAVAILABLE|—|
|blawer|%Q8.0|Bool|R|channel 49|manual-request / line-io|StartEvent/StopEvent=49; no writer proven|UNAVAILABLE|%I5.7|
