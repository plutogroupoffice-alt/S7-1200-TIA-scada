# Release gate — blocked

> Status: offline review only · Owner: Release management · Evidence revision: `cc4ef41` ([contract](../plc/legacy/commissioning_v17/siemens_contract.json), `tools/validate_mapping.py`). Verified: source projection and offline call references. Unverified: online DB layout and event-to-Q execution. Required: isolated FAT and signed site SAT. Last document commit: `git log -1 -- docs/PRODUCTION_READINESS_CHECKLIST.md`.

- [ ] Approved backup, rollback plan, controller identity, network permissions and versioned I/O map
- [ ] TIA V17 rebuild without errors, warning disposition, online comparison of the [CHG1 DB3 standard-access layout](TIA_V17_RECEIVING_AR.md)
- [ ] Validated output ownership, emergency, trips, restart inhibit, gates and VFD interlocks
- [ ] Full automatic sequence and material reconciliation evidence
- [ ] Independent review of manual/automatic transitions and event history
- [ ] Single service, least privilege, backups, restore, logging and rotation tested
- [ ] [FAT/SAT](COMMISSIONING_FAT_SAT.md) signed by site PLC, electrical and safety leads
