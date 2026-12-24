# F1 / REQ2 — commissioning only

> **Historical REQ2/MRK1 contract only.** Current CHG1 uses `DB_SCADA_CW [DB3]`; DB100 is archived evidence, not a live setting. See the [current commissioning guide](TIA_V17_RECEIVING_AR.md).

## MRK1 (2.11.37) — training lamps only
This variant supersedes the DBD20/24 manual path only when DB100.DBD8 reports MRK1. Older signatures retain their original transport. DB100 still holds weight, mode, review controls, interlocks and internal one-scan events. Reserve non-retentive MB1000–1211 exclusively; check cross references including indirect accesses, system/clock bytes and external writers before commissioning. No other writer is permitted. Channels 50–52 are skipped.

MD(1000+4*(channel-1)) is a big-endian sequence/channel/action mailbox. The PLC discards pending requests on first scan (86 hex), rejects repeated sequences and mismatched channels and returns the result with bit 7 set in the low byte. SCADA never overwrites pending packets or retries unknown outcomes. Only fresh PE/PA confirms the displayed state. Compile all five sources offline and verify the existing cyclic call before testing. No online validation implied.

## Legacy transport

> Status: offline review only · Owner: S7 integration · Evidence revision: `cc4ef41` ([contract](../plc/legacy/commissioning_v17/siemens_contract.json), `tools/validate_mapping.py`). Verified: source projection and offline call references. Unverified: online DB layout and event-to-Q execution. Required: isolated FAT and signed site SAT. Last document commit: `git log -1 -- docs/SCADA_PLC_COMMAND_CONTRACT.md`.


See [evidence](AUDIT_SCADA_TIA_V17_AR.md) and [offsets](SIEMENS_V17_AUTHORITATIVE_MAPPING.md).
`S7Synoptic → LiveLine.submit → POST /api/plc/s7/manual-request → Session.submit_manual → DB100.DBD20 → FC_ManualRequests → DBD24 → one fresh line read`. No known connection from event to output writer. No PA writes. Commands require view + control, saved endpoint and a fresh server epoch/sample. POST body uses output, desired, optional speed, ip, port, epoch, sampledAt (server ms), request_id. Do not retry an unknown outcome. Browser request ID is separate from big-endian PLC sequence (1..65535), channel and action. Decision echoes sequence and channel; low byte is decision. RequestPacket stays in memory; sequence equality suppresses repeats, events clear each cycle. DBW12 mode request is separate and cleared by FC3. No second writer permitted.

SENT is local. PLC_ACCEPTED without matching Q is **not** success. OUTPUT_ON/OFF are process-image states. OVERLOAD_INPUT has priority. A matching decision with unchanged Q returns PLC_ACCEPTED_NO_Q_CHANGE; sequence inhibition returns REJECTED_SEQUENCE. REJECTED, TIMEOUT, DISCONNECTED, STALE are not safe-stop confirmations. FEEDBACK_UNAVAILABLE always. Decision polling: immediate then up to 12 × 20 ms plus I/O latency. Server stores manual handler outcomes in EventHistory S7_MANUAL (not pre-handler validation failures). Single process only, latest 1024 submitted IDs, restart randomizes epoch. No guarantee of exactly once over power loss. A new client build is required; old POST payloads fail validation.

## Isolated executor test scope — not a deployable sequence

`tools.package_shared_dose.isolated_q_sources()` emits five in-memory sources for the QBT1 unloaded bench and `tests/test_line_command.py`. FC_DoseSim calls FC_IsolatedQ immediately after arbitration. Bench decision 8 rejects another start while a channel owns the exclusive bench. It is not a verified site decision code. The test interprets the generated executor statements against simulated Q; DB transport and arbitration are Python doubles. No TIA compile, online execution or OB1 change is implied. The default generator remains free of Q assignments. QBT1 uses the same offsets but a distinct DBD8 marker and commands actual Q addresses. Only for an isolated spare PLC without loads.

Blocked for the line: the single-channel bench rule cannot substitute for phase permissions, simultaneous conveyor operation, upstream trip dependencies or TK drive sequencing. REQ2 has no independent owner heartbeat or lease; loss of the client does not immediately drop a channel. QBT1 limits each activation to five seconds of cyclic execution with an IEC timer. Never reconnect loads with this program installed. The table below is the site evidence, not the bench result.

<!-- REQ2 matrix -->
## Offline request matrix — not a FAT record

DB and FC references are offline only. Start/Stop columns show the conditional one-scan event value, not an observation. Decision is the expected success byte (start / stop). Start requires manual mode and healthy emergency state; TK also requires free selection. NOT_MAPPED is pending review, not a bypass approval. Q read-back is a target only. No executor or independent motion feedback established.

|Equipment|Q|OL|Channel|StartEvent|StopEvent|Decision|Read-back|Feedback|Execution|
|---|---|---|---|---|---|---|---|---|---|
|srw_1|%Q2.0|%I2.0|1|1|1|1 / 2|%Q2.0 unobserved|Unavailable|UNVERIFIED|
|saq_1|%Q2.1|%I2.1|2|2|2|1 / 2|%Q2.1 unobserved|Unavailable|UNVERIFIED|
|srw_2|%Q2.2|%I2.2|3|3|3|1 / 2|%Q2.2 unobserved|Unavailable|UNVERIFIED|
|srw_3|%Q2.3|%I2.3|4|4|4|1 / 2|%Q2.3 unobserved|Unavailable|UNVERIFIED|
|saq_2|%Q2.4|%I2.4|5|5|5|1 / 2|%Q2.4 unobserved|Unavailable|UNVERIFIED|
|srw_4|%Q2.5|%I2.5|6|6|6|1 / 2|%Q2.5 unobserved|Unavailable|UNVERIFIED|
|tk_1|%Q2.6|%I4.5|7|7|7|11–13 / 2|%Q2.6 unobserved|Unavailable|UNVERIFIED|
|tk_2|%Q2.7|%I4.6|8|8|8|11–13 / 2|%Q2.7 unobserved|Unavailable|UNVERIFIED|
|tk_3|%Q3.0|%I4.7|9|9|9|11–13 / 2|%Q3.0 unobserved|Unavailable|UNVERIFIED|
|tk_4|%Q3.1|%I5.0|10|10|10|11–13 / 2|%Q3.1 unobserved|Unavailable|UNVERIFIED|
|tk_5|%Q3.2|%I5.1|11|11|11|11–13 / 2|%Q3.2 unobserved|Unavailable|UNVERIFIED|
|tk_6|%Q3.3|%I5.2|12|12|12|11–13 / 2|%Q3.3 unobserved|Unavailable|UNVERIFIED|
|tk_7|%Q3.4|%I5.3|13|13|13|11–13 / 2|%Q3.4 unobserved|Unavailable|UNVERIFIED|
|tk_8|%Q3.5|%I5.4|14|14|14|11–13 / 2|%Q3.5 unobserved|Unavailable|UNVERIFIED|
|tk_9|%Q3.6|%I5.5|15|15|15|11–13 / 2|%Q3.6 unobserved|Unavailable|UNVERIFIED|
|tk_10|%Q3.7|%I5.6|16|16|16|11–13 / 2|%Q3.7 unobserved|Unavailable|UNVERIFIED|
|mill_1|%Q4.0|%I2.6|17|17|17|1 / 2|%Q4.0 unobserved|Unavailable|UNVERIFIED|
|f_mill_1|%Q4.1|%I4.3|18|18|18|1 / 2|%Q4.1 unobserved|Unavailable|UNVERIFIED|
|srw_5|%Q4.2|%I2.7|19|19|19|1 / 2|%Q4.2 unobserved|Unavailable|UNVERIFIED|
|saq_3|%Q4.3|%I3.0|20|20|20|1 / 2|%Q4.3 unobserved|Unavailable|UNVERIFIED|
|mix_1|%Q4.4|%I3.1|21|21|21|1 / 2|%Q4.4 unobserved|Unavailable|UNVERIFIED|
|srw_6|%Q4.5|%I3.2|22|22|22|1 / 2|%Q4.5 unobserved|Unavailable|UNVERIFIED|
|saq_4|%Q4.6|%I3.3|23|23|23|1 / 2|%Q4.6 unobserved|Unavailable|UNVERIFIED|
|vaib_1|%Q4.7|%I3.4|24|24|24|1 / 2|%Q4.7 unobserved|Unavailable|UNVERIFIED|
|mill_2|%Q5.0|%I3.5|25|25|25|1 / 2|%Q5.0 unobserved|Unavailable|UNVERIFIED|
|f_mill_2|%Q5.1|%I4.4|26|26|26|1 / 2|%Q5.1 unobserved|Unavailable|UNVERIFIED|
|mix_2|%Q5.2|%I3.6|27|27|27|1 / 2|%Q5.2 unobserved|Unavailable|UNVERIFIED|
|srw_7|%Q5.3|%I3.7|28|28|28|1 / 2|%Q5.3 unobserved|Unavailable|UNVERIFIED|
|saq_5|%Q5.4|%I4.0|29|29|29|1 / 2|%Q5.4 unobserved|Unavailable|UNVERIFIED|
|srw_8|%Q5.5|%I4.1|30|30|30|1 / 2|%Q5.5 unobserved|Unavailable|UNVERIFIED|
|srw_9|%Q5.6|%I4.2|31|31|31|1 / 2|%Q5.6 unobserved|Unavailable|UNVERIFIED|
|sarena|%Q5.7|NOT_MAPPED|32|32|32|1 / 2|%Q5.7 unobserved|Unavailable|UNVERIFIED|
|gt_1|%Q6.0|NOT_MAPPED|33|33|33|1 / 2|%Q6.0 unobserved|Unavailable|UNVERIFIED|
|gt_2|%Q6.1|NOT_MAPPED|34|34|34|1 / 2|%Q6.1 unobserved|Unavailable|UNVERIFIED|
|gt_3|%Q6.2|NOT_MAPPED|35|35|35|1 / 2|%Q6.2 unobserved|Unavailable|UNVERIFIED|
|gt_4|%Q6.3|NOT_MAPPED|36|36|36|1 / 2|%Q6.3 unobserved|Unavailable|UNVERIFIED|
|gt_5|%Q6.4|NOT_MAPPED|37|37|37|1 / 2|%Q6.4 unobserved|Unavailable|UNVERIFIED|
|gt_6|%Q6.5|NOT_MAPPED|38|38|38|1 / 2|%Q6.5 unobserved|Unavailable|UNVERIFIED|
|gt_7|%Q6.6|NOT_MAPPED|39|39|39|1 / 2|%Q6.6 unobserved|Unavailable|UNVERIFIED|
|gt_8|%Q6.7|NOT_MAPPED|40|40|40|1 / 2|%Q6.7 unobserved|Unavailable|UNVERIFIED|
|gt_9|%Q7.0|NOT_MAPPED|41|41|41|1 / 2|%Q7.0 unobserved|Unavailable|UNVERIFIED|
|gt_10|%Q7.1|NOT_MAPPED|42|42|42|1 / 2|%Q7.1 unobserved|Unavailable|UNVERIFIED|
|gt_11|%Q7.2|NOT_MAPPED|43|43|43|1 / 2|%Q7.2 unobserved|Unavailable|UNVERIFIED|
|gt_12|%Q7.3|NOT_MAPPED|44|44|44|1 / 2|%Q7.3 unobserved|Unavailable|UNVERIFIED|
|gt_13|%Q7.4|NOT_MAPPED|45|45|45|1 / 2|%Q7.4 unobserved|Unavailable|UNVERIFIED|
|gt_14|%Q7.5|NOT_MAPPED|46|46|46|1 / 2|%Q7.5 unobserved|Unavailable|UNVERIFIED|
|gt_15|%Q7.6|NOT_MAPPED|47|47|47|1 / 2|%Q7.6 unobserved|Unavailable|UNVERIFIED|
|gt_16|%Q7.7|NOT_MAPPED|48|48|48|1 / 2|%Q7.7 unobserved|Unavailable|UNVERIFIED|
|blawer|%Q8.0|%I5.7|49|49|49|1 / 2|%Q8.0 unobserved|Unavailable|UNVERIFIED|
|q_siren_2|%Q8.4|NOT_MAPPED|53|53|53|1 / 2|%Q8.4 unobserved|Unavailable|UNVERIFIED|
