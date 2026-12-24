# Scope: integration with Siemens, not the reference controller

> Status: offline review only · Owner: Process controls · Evidence revision: `cc4ef41` ([contract](../plc/legacy/commissioning_v17/siemens_contract.json), `tools/validate_mapping.py`). Verified: source projection and offline call references. Unverified: online DB layout and event-to-Q execution. Required: isolated FAT and signed site SAT. Last document commit: `git log -1 -- docs/AUTOMATIC_OPERATION_STATUS.md`.

|Capability|Status|Evidence / gap|
|---|---|---|
|Recipe transfer to PLC|NOT_IMPLEMENTED|display snapshot only|
|Start batch|UI_ONLY|disabled|
|Hopper sequence|SIMULATION_ONLY|FB_SharedDose|
|Three speeds|PARTIALLY_IMPLEMENTED|request codes, no verified drive control|
|Weight target|PARTIALLY_IMPLEMENTED|silo_plan and CW display only|
|In-flight compensation|SIMULATION_ONLY|offline JSON review / FB|
|Mixer start|PARTIALLY_IMPLEMENTED|event only|
|Mix timer|UI_ONLY|order value|
|Discharge gate|PARTIALLY_IMPLEMENTED|request only|
|Oil dosing|UI_ONLY|plan|
|Overload interruption|PARTIALLY_IMPLEMENTED|start inhibition, no verified cascade|
|Emergency stop|REQUIRES_SITE_TEST|alarm is not stop proof|
|Batch completion from S7|NOT_IMPLEMENTED|no completion transaction|
|Stuck batch|NOT_IMPLEMENTED|no retained evidence|
|Power failure recovery|NOT_IMPLEMENTED|no validated recovery|
|SCADA restart recovery|PARTIALLY_IMPLEMENTED|order pointer only|
|PLC restart recovery|REQUIRES_SITE_TEST|session handling not restart proof|
|Work-order activation|IMPLEMENTED|MES display only|
|Recipe version locking|IMPLEMENTED|order recipe_version_id|
|Historian|PARTIALLY_IMPLEMENTED|manual outcome audit, no complete process log|
|Inventory consumption|PARTIALLY_IMPLEMENTED|MES paths not integrated with S7 completion|
