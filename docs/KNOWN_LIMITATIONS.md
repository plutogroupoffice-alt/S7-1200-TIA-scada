# Open limitations

> Status: offline review only · Owner: Engineering · Evidence revision: `cc4ef41` ([contract](../plc/legacy/commissioning_v17/siemens_contract.json), `tools/validate_mapping.py`). Verified: source projection and offline call references. Unverified: online DB layout and event-to-Q execution. Required: isolated FAT and signed site SAT. Last document commit: `git log -1 -- docs/KNOWN_LIMITATIONS.md`.

Offline archive evidence does not establish CPU contents or scan behavior. EL101/MB10/Q0.0 = Legacy commissioning path. Current Siemens commissioning uses [CHG1 on DB3](TIA_V17_RECEIVING_AR.md), not the archived REQ2/DB100 contract. SCADA does not write Q directly; F1 sends requests to the PLC sequencer. Q is not independent motor or gate feedback. A software stop is not wired safety. Order activation is not PLC dispatch.

Same-origin tabs sharing an auth token use Web Locks and BroadcastChannel for F1 line-io where supported. Fallback is per window, with 95 ms backend snapshot reuse under the single process lock. Command verification reads bypass this throttle. The general useScadaLink leader and order refresh are separate; no guarantee of one WebSocket under every browser/failover. Unconfirmed outcomes require inspection. A single Q read can miss delayed transitions. No automated hardware tests.

### Release blockers — scope of security review

`plc_routes.manual_equipment` requires view and control. Epoch, sample age, endpoint match and bounded ID history are not a distributed lock, durable replay prevention or a rate limiter. The driver compares sequence and channel, not physical motion. Twelve polling sleeps do not bound blocking transport time. A timeout is indeterminate; do not resend automatically. Before release verify endpoint configuration trust, concurrent writers, audit transaction failure, SQLite restore rehearsal, secrets scan, lifecycle cleanup and reconnect behavior under load. No sign-off for those controls here.
