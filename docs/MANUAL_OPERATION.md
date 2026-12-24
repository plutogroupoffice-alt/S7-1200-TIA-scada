# Manual commissioning UI

> Status: offline review only · Owner: Operations · Evidence revision: `cc4ef41` ([contract](../plc/legacy/commissioning_v17/siemens_contract.json), `tools/validate_mapping.py`). Verified: source projection and offline call references. Unverified: online DB layout and event-to-Q execution. Required: isolated FAT and signed site SAT. Last document commit: `git log -1 -- docs/MANUAL_OPERATION.md`.

F1 uses the saved Siemens profile. Gray OUTPUT OFF and green OUTPUT ON describe Q only. Red overload overrides color; amber unavailable means no current state. Review the timestamp and control blocker. A click requests inverse Q, not inverse last request. A pending command suppresses more clicks. A timeout or disconnect requires reconciliation, not another click. F1 is not an emergency stop. A drive selection may remain pending when Q is unchanged; do not infer cancellation. Stop and reset paths require field validation before use.
