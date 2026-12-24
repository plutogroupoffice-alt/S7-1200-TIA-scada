# FAT / SAT — all field rows OPEN

> Status: offline review only · Owner: Commissioning · Evidence revision: `cc4ef41` ([contract](../plc/current/mapping/siemens_contract.json), `tools/validate_mapping.py`). Verified: source projection and offline call references. Unverified: online DB layout and event-to-Q execution. Required: isolated FAT and signed site SAT. Last document commit: `git log -1 -- docs/COMMISSIONING_FAT_SAT.md`.

Record asset, CPU identity, archive hash, software revision, date, evidence, operator and safety/electrical/PLC reviewer signatures per row. Isolated FAT before any authorized SAT. No force or unsupervised actuation.

|Case|Required evidence|
|---|---|
|Idle and cold boot|no spontaneous command, safe state independently verified|
|OB1 / FC3 / FC2|online/offline comparison, call frequency, DB declarations, sole Q writer cross-reference|
|Start and stop each mapped channel|ID, pre/post Q, decision, alarm, timing and separate physical observation|
|Overload before/during|inhibition, approved upstream response, no restart on clear|
|Emergency|independent safe stop and no restart on acknowledgment|
|Invalid / duplicate / retained packet|rejection or no second event; verify event clear|
|Timeout / network loss|no false success or automatic retry; independently verify output state|
|CPU / SCADA / power restart|no replay or automatic restart; reconcile charge and order|
|Output consistency|compare Q and field observations separately; no invented feedback|
|Two clients|one command owner, competing requests rejected, no stale control|

## Witness register — repeat per case and channel; no tests witnessed

|Test ID|Date|Operator|PLC version|SCADA version|Input state|Expected|Actual|Q before/after|OL|Decision|Pass/Fail|Reviewer|
|---|---|---|---|---|---|---|---|---|---|---|---|---|
|FAT-OPEN|—|—|—|—|—|—|—|—|—|—|NOT RUN|—|

Record second-click OFF separately from STOP; verify stale and disconnected inhibition, SCADA and CPU restarts separately, no restart on recovery, and correlate each audit ID with its sequence. Missing evidence is never PASS.
