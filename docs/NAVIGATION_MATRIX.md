# Navigation — registered routes, representative API families

> Status: offline review only · Owner: SCADA UI · Evidence revision: `cc4ef41` ([contract](../plc/current/mapping/siemens_contract.json), `tools/validate_mapping.py`). Verified: source projection and offline call references. Unverified: online DB layout and event-to-Q execution. Required: isolated FAT and signed site SAT. Last document commit: `git log -1 -- docs/NAVIGATION_MATRIX.md`.

F1 preview and F2 list share activateOrder; F2 owns orders and silo settings, F1 exposes an operator shortcut. F5 reports differ from S9 financial reports. S14 ledger is a view of inventory, not a second store. APIs include shared component dependencies; not a network trace.

|Route|Component|SubTab|Capability|API|Canonical location|
|---|---|---|---|---|---|
|/|TodayView|—|اليوم|/api/parties, /api/purchase-orders, /api/sales-invoices, /api/work-orders-active|S11|
|/live|LiveLine|—|الخط الحيّ|/api/plc, /api/s7|F1|
|/production|ProductionMesView|workorders|أوامر الإنتاج|/api/batches, /api/dashboard, /api/documents, /api/materials, /api/parties, /api/recipes, /api/reports, /api/work-orders, /api/work-orders-active|F2|
|/produce|ProductionMesView|produce|بدء إنتاج|/api/batches, /api/dashboard, /api/documents, /api/materials, /api/parties, /api/recipes, /api/reports, /api/work-orders, /api/work-orders-active|F2|
|/batches|ProductionMesView|batches|سجل الدفعات|/api/batches, /api/dashboard, /api/documents, /api/materials, /api/parties, /api/recipes, /api/reports, /api/work-orders, /api/work-orders-active|F2|
|/kpis|ProductionMesView|kpis|مؤشرات الأداء|/api/batches, /api/dashboard, /api/documents, /api/materials, /api/parties, /api/recipes, /api/reports, /api/work-orders, /api/work-orders-active|F2|
|/recipes|ProductionMesView|recipes|التركيبات|/api/batches, /api/dashboard, /api/documents, /api/materials, /api/parties, /api/recipes, /api/reports, /api/work-orders, /api/work-orders-active|F3|
|/mix-calculator|ProductionMesView|calculator|حاسبة الخلطات|/api/batches, /api/dashboard, /api/documents, /api/materials, /api/parties, /api/recipes, /api/reports, /api/work-orders, /api/work-orders-active|F3|
|/delivery|DeliveriesHubView|—|تسليم المنتج|/api/customers, /api/documents, /api/inventory|F4|
|/alarms|EngineeringAdminView|alarms|الإنذارات|/api/alarms, /api/audit-logs, /api/backups, /api/documents, /api/equipment, /api/events, /api/plc, /api/reports, /api/roles, /api/settings, /api/system, /api/users|F5|
|/equipment|EngineeringAdminView|equipment|ساعات التشغيل|/api/alarms, /api/audit-logs, /api/backups, /api/documents, /api/equipment, /api/events, /api/plc, /api/reports, /api/roles, /api/settings, /api/system, /api/users|F5|
|/reports|EngineeringAdminView|reports|مركز التقارير|/api/alarms, /api/audit-logs, /api/backups, /api/documents, /api/equipment, /api/events, /api/plc, /api/reports, /api/roles, /api/settings, /api/system, /api/users|F5|
|/accounting|AccountingReportsView|—|التقارير المالية|/api/accounting, /api/sales, /api/supplier-payments|S9|
|/expenses|ExpensesView|—|المصروفات|/api/employees, /api/expenses, /api/payroll, /api/treasury|S6|
|/parties|PartiesHubView|directory|العملاء والموردون|/api/customers, /api/materials, /api/parties, /api/suppliers, /api/toll|S7|
|/custody|PartiesHubView|withdrawals|أمانات الخامات|/api/customers, /api/materials, /api/parties, /api/suppliers, /api/toll|S7|
|/invoices|InvoicesView|—|الفواتير|/api/invoices, /api/sales-invoices, /api/sales-returns, /api/toll|S1|
|/treasury|AssetsTreasuryView|quick|الخزينة والبنك|/api/assets, /api/bank, /api/bank-accounts, /api/cash, /api/expenses, /api/treasury|F8|
|/assets|AssetsTreasuryView|assets|الأصول|/api/assets, /api/bank, /api/bank-accounts, /api/cash, /api/expenses, /api/treasury|F8|
|/materials|MaterialsHubView|catalog|الخامات والجرد|/api/catalog, /api/documents, /api/inventory, /api/materials, /api/purchases, /api/suppliers|S14|
|/material-ledger|MaterialsHubView|ledger|كشف حركة خامة|/api/catalog, /api/documents, /api/inventory, /api/materials, /api/purchases, /api/suppliers|S14|
|/spares|SparesHubView|—|قطع الغيار|child views|S15|
|/purchases|PurchasesHubView|—|المشتريات|/api/inventory, /api/materials, /api/parties, /api/purchase-orders, /api/purchases, /api/purchasing, /api/supplier-invoices|F7|
|/products|ProductsHubView|—|المنتج النهائي|/api/inventory, /api/toll|S13|
|/maintenance|MaintenanceHubView|—|الصيانة|child views|S16|
|/oee|OeeDowntimeView|—|كفاءة الخط|/api/downtime, /api/equipment, /api/maintenance, /api/oee|S4|
|/planning|PlanningLotsView|—|تخطيط الإنتاج|/api/lots, /api/materials, /api/mrp, /api/recipes, /api/work-orders|S2|
|/system|EngineeringAdminView|plc_net|إدارة النظام|/api/alarms, /api/audit-logs, /api/backups, /api/documents, /api/equipment, /api/events, /api/plc, /api/reports, /api/roles, /api/settings, /api/system, /api/users|F6|
|/records|RecordsAdminView|—|السجلات والنسخ|/api/records|S5|

## Ownership decisions (not deletion authorization)

- KEEP AS CANONICAL: F1 LiveLine/S7Synoptic for Siemens observation; F2 for production planning. Activation is not PLC dispatch. AdvancedLine owns review settings, not a second command surface.
- KEEP AS CANONICAL for their separate scope: ScadaWorkstationView/SynopticPIDCanvas for the reference UI; LineStream for S7 line frames, useScadaLink for general telemetry, useLiveRefresh for resource refresh. No claim of one cross-process reader.
- MERGE through LineReview for frontend address lookup. IO.csv stays the source until independent acceptance. The evidence JSON is checked against it; Python protection and generated CASE equivalence must remain covered before switching authority.
- KEEP AS CANONICAL by target: package_tia (legacy V15) vs package_shared_dose (V17 review). Keep one manual-request call site; route and tab uniqueness checks are structural, not authorization proof.
