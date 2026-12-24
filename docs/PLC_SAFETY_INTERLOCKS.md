# Safety review — historical baseline

> This review describes the older source, not the current receiving logic. For the operator-supervised receiving changes and their offline verification limits, see [CHG1 receiving](F1_PROGRAM_INTERLOCK_AR.md). This is not a site sign-off.

> Status: offline review only · Owner: Controls and safety · Evidence revision: `cc4ef41` ([contract](../plc/legacy/commissioning_v17/siemens_contract.json), `tools/validate_mapping.py`). Verified: source projection and offline call references. Unverified: online DB layout and event-to-Q execution. Required: isolated FAT and signed site SAT. Last document commit: `git log -1 -- docs/PLC_SAFETY_INTERLOCKS.md`.

Emergency and overload must override start; acknowledgment never starts equipment. Loss of communication, overload clearing, controller or client restart must not automatically restart. Verify independently of SCADA. Inputs are not motor/contactor feedback. No physical safety claim is made for the standard CPU or UI. Cascade boundaries, shared drive, gate proof, trapped charge, independent emergency chain and all output ownership require signed site review. No output executor added. Do not import EL101 blocks. No force, downloads or trial commands during this audit.
