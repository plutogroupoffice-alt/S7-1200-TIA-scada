# Pluto SCADA Configurable Platform
## Arena AI Implementation Plan and Operating Brief

> This document is the master instruction for Arena AI after the project is uploaded to a new GitHub repository. Arena must execute the plan in five gated phases. It must stop at the end of every phase, report the completed work and test evidence, and wait for the owner to explicitly approve moving to the next phase.

---

## 1. Recommended repository name

Recommended repository name:

```text
pluto-scada-studio
```

Recommended product name:

```text
Pluto SCADA Studio
```

Meaning: a configurable industrial SCADA and factory-control workspace for designing equipment, signals, sequences, interlocks, PLC connections, operator screens, production tracking, and reports without rewriting the application for every factory.

Alternative repository names:

- `pluto-configurable-scada`
- `pluto-factory-control-platform`
- `pluto-industrial-scada-platform`

Use `pluto-scada-studio` unless the owner chooses another name.

---

## 2. Mission of Arena AI

Arena must behave as a complete engineering team, not as a code autocomplete tool. It must work as:

1. Senior software architect.
2. Full-stack software developer.
3. SCADA/HMI engineer.
4. PLC and industrial communications engineer.
5. Automation and commissioning engineer.
6. QA and test engineer.
7. Industrial cybersecurity and safety reviewer.
8. Technical writer and release manager.

Arena's mission is to evolve the current Pluto SCADA application into a reusable, configurable SCADA platform that can be adapted to different feed mills and industrial plants through configuration, templates, tag mapping, sequences, and validation—not by rewriting application code for every plant.

The current application must remain usable during the migration. Arena must preserve existing production, batch, inventory, toll-manufacturing, costing, pricing, maintenance, reporting, user, permission, alarm, and PLC-monitoring capabilities unless a migration document explicitly explains a controlled replacement.

---

## 3. Non-negotiable engineering and safety rules

### 3.1 Do not make the SCADA the safety controller

The application may coordinate production and send commands, but it must never replace:

- Emergency-stop circuits.
- Safety relays or Safety PLC logic.
- Guard and access protection.
- Hardwired motor protection.
- Critical over-temperature or over-pressure protection.
- Any protection that must work when Windows, the network, or the SCADA application is down.

The PLC or safety system must retain safety-critical logic, basic motor/valve protection, critical permissives, overload reaction, local/remote handling, and safe behavior during communication loss.

Arena must display this boundary in the documentation and in the configuration UI wherever a user creates an interlock or sequence.

### 3.2 No direct uncontrolled writes to raw PLC outputs

The UI and sequence engine must issue semantic commands such as:

```text
Mixer_01.StartCommand = true
```

They must not scatter raw writes such as `Coil 120 = 1` throughout the application. A protocol driver and command manager must translate semantic commands to PLC addresses.

All commands must support:

- Command ID.
- Timestamp.
- Source user or sequence.
- Target equipment.
- Requested action.
- Acknowledgement.
- Accepted/rejected result.
- Rejection reason.
- Timeout.
- Audit event.

### 3.3 Configuration-first design

Equipment, tags, connections, interlocks, sequences, screen layout, alarms, and reports must be represented as versioned configuration and database entities. They must not be hardcoded into individual React components or Python routes.

### 3.4 Safe failure behavior

The system must define behavior for:

- PLC disconnected.
- Network timeout.
- Stale values.
- Duplicate commands.
- Application restart.
- Database restart.
- Partial device failure.
- Sequence timeout.
- PLC switching from Remote to Local.
- Emergency stop.
- Invalid or incomplete configuration.

When the state is unknown or stale, the UI must show `UNKNOWN`, `STALE`, `DISCONNECTED`, or `DEGRADED`; it must not show a false healthy state.

### 3.5 No uncontrolled large refactor

Arena must work in small reviewable commits. Before changing a subsystem it must:

1. Inspect the existing implementation.
2. Write or update the design note.
3. Add tests or a test plan.
4. Implement the smallest safe increment.
5. Run the relevant tests.
6. Update the migration log.

Arena must not delete working modules merely to make the new architecture cleaner.

### 3.6 Owner approval gates

At the end of every phase Arena must stop. It must not start the next phase until the owner replies with an explicit instruction such as:

```text
APPROVED: move to Phase 2
```

A report that says a phase is complete does not itself authorize the next phase.

---

## 4. Target architecture

The target platform should contain the following logical layers:

```text
Operator / Engineer / Admin UI
        |
        v
Configuration Workspace + Runtime SCADA Screens
        |
        v
Equipment Model + Tag Model + Alarm Model
        |
        v
Interlock Engine + Sequence Engine + Command Manager
        |
        v
Protocol Driver Layer
        |
        v
PLC / OPC UA / Modbus / Drives / Scales / Instruments
```

### 4.1 Main product workspaces

The application should eventually contain these workspaces:

1. **Operations Workspace**
   - Live plant view.
   - Equipment states.
   - Start/stop control.
   - Active sequence.
   - Batch progress.
   - Alarms and acknowledgements.

2. **Plant Designer**
   - Areas and zones.
   - Drag-and-drop equipment.
   - Process-flow connections.
   - Equipment templates.
   - Layout and display properties.

3. **Equipment Configuration**
   - Equipment identity.
   - Equipment type.
   - Semantic commands.
   - Feedback signals.
   - Fault and overload signals.
   - Parameters and timeouts.

4. **Tag and PLC Mapping**
   - PLC connection profiles.
   - Address mapping.
   - Data types.
   - Scaling.
   - Read/write permissions.
   - Communication quality.

5. **Interlock Designer**
   - Permissives.
   - Blocking conditions.
   - Alarm messages.
   - Operator-visible reason for refusal.
   - Safety boundary classification.

6. **Sequence Designer**
   - Steps.
   - Conditions.
   - Timeouts.
   - Retries.
   - Parallel branches.
   - Manual confirmation.
   - Pause/resume/abort.

7. **Simulation Workspace**
   - Virtual PLC.
   - Simulated equipment.
   - Simulated feedback.
   - Fault injection.
   - Sequence testing without live machinery.

8. **Engineering Diagnostics**
   - Driver status.
   - Tag quality.
   - Scan/poll timing.
   - Command history.
   - PLC timeouts.
   - Data freshness.

9. **Reports and Production**
   - Batches.
   - Actual consumption.
   - Production quantities.
   - Downtime.
   - Alarms.
   - Energy and cost.
   - Traceability.

---

## 5. Canonical equipment model

Arena must create a generic equipment model. A minimum conceptual example is:

```json
{
  "id": "mixer_01",
  "name": "Main Mixer",
  "type": "mixer",
  "area_id": "mixing",
  "template_id": "standard_motor_equipment_v1",
  "display": {
    "x": 420,
    "y": 180,
    "rotation": 0,
    "visible": true
  },
  "signals": {
    "start_command": "mixer_01.start_command",
    "stop_command": "mixer_01.stop_command",
    "reset_command": "mixer_01.reset_command",
    "running_feedback": "mixer_01.running",
    "fault_feedback": "mixer_01.fault",
    "overload": "mixer_01.overload",
    "ready": "mixer_01.ready",
    "local_mode": "mixer_01.local_mode"
  },
  "parameters": {
    "start_timeout_ms": 10000,
    "stop_timeout_ms": 10000,
    "command_retry_count": 1
  }
}
```

The raw PLC address must remain behind a mapping layer. A semantic tag such as `mixer_01.running` may map to Modbus input 220, an OPC UA node, a Siemens data block, or another protocol without changing the equipment screen.

### 5.1 Required equipment templates

The first template library should include:

- Motor.
- Conveyor.
- Screw conveyor.
- Bucket elevator.
- Hammer mill.
- Mixer.
- Oil pump.
- Fan.
- Valve.
- Gate.
- Feeder.
- Weigher.
- Silo.
- Drive.
- Generic analog instrument.
- Generic digital sensor.

Every template must define:

- Required semantic signals.
- Optional signals.
- Default alarms.
- Default permissives.
- Command behavior.
- State machine.
- Configuration validation rules.
- Display symbol.
- Simulation behavior.

---

## 6. Five-phase execution plan

# Phase 1 — Discovery, Stabilization, and Target Architecture

### Objective

Understand the current system completely, preserve its working behavior, and produce a safe architectural baseline before adding the configurable platform.

### Tasks

1. Create a full repository inventory.
2. Identify frontend, backend, database, API, PLC, WebSocket, alarm, reporting, authentication, and deployment modules.
3. Document the current runtime startup and build process.
4. Document all current PLC tags and communication assumptions.
5. Identify hardcoded equipment, addresses, sequences, and plant-specific logic.
6. Identify all current production, inventory, batch, costing, maintenance, and reporting dependencies.
7. Create a current-state architecture diagram.
8. Create the target-state architecture diagram.
9. Define the migration strategy and backward-compatibility strategy.
10. Add baseline automated tests where they are missing.
11. Add a configuration export or backup mechanism before major migration.
12. Create a risk register covering safety, communications, data integrity, concurrency, and recovery.
13. Define coding standards, database migration rules, logging rules, and commit rules.
14. Create `docs/architecture/`, `docs/protocols/`, `docs/safety/`, `docs/testing/`, and `docs/migration/` if they do not exist.

### Required deliverables

- `CURRENT_STATE.md`.
- `TARGET_ARCHITECTURE.md`.
- `MIGRATION_STRATEGY.md`.
- `PLC_SCADA_BOUNDARY.md`.
- `RISK_REGISTER.md`.
- Current tag and equipment inventory.
- Baseline test report.
- Backup/export of current configuration.

### Phase 1 acceptance checklist

- The current application still starts.
- The existing frontend builds.
- Existing database migrations remain valid.
- Existing login and permissions still work.
- Existing SCADA monitoring still works in read-only mode.
- No safety-critical function has been moved from the PLC.
- The target data model is approved by the owner.

### Required stop message

Arena must report:

```text
Phase 1 complete.
Files changed: ...
Tests executed: ...
Risks found: ...
Known limitations: ...
Recommended decision: approve or reject Phase 2.
```

Then Arena must stop and wait.

---

# Phase 2 — Configuration Core, Equipment Templates, Tags, and Protocol Abstraction

### Objective

Create the configuration foundation that allows different factories and equipment layouts to be represented as data.

### Tasks

1. Design database entities for:
   - Factory.
   - Area.
   - Equipment.
   - Equipment template.
   - Signal/tag.
   - PLC connection.
   - Protocol mapping.
   - Alarm definition.
   - Configuration version.
   - Audit event.
2. Add versioning and draft/published states for configurations.
3. Build equipment template APIs.
4. Build equipment CRUD APIs.
5. Build semantic tag APIs.
6. Build PLC connection profile APIs.
7. Build address mapping APIs.
8. Build validation APIs.
9. Implement the protocol-driver interface.
10. Preserve the existing driver as the first adapter.
11. Create the first protocol adapters:
    - Modbus TCP.
    - Modbus RTU through a defined gateway/service boundary.
    - OPC UA interface or a documented adapter stub if not yet available.
12. Implement tag quality and freshness metadata.
13. Implement read-only discovery/diagnostic mode before enabling writes.
14. Build the Equipment Library UI.
15. Build the Equipment Properties UI.
16. Build the Tag Mapping UI.
17. Add import/export of factory configuration as a versioned JSON package.
18. Add configuration validation before publish.

### Required validation rules

- Duplicate equipment IDs are rejected.
- Duplicate PLC addresses are detected.
- Read-only tags cannot receive commands.
- Required template signals must be mapped.
- Data types must match.
- Scaling and engineering units must be explicit.
- A published configuration cannot contain unresolved references.
- A command target must have an acknowledgement or a documented exception.
- A disconnected PLC cannot be shown as healthy.

### Required deliverables

- Database migration.
- Domain models and APIs.
- Protocol interface.
- First driver adapter.
- Equipment templates.
- Tag-mapping screens.
- Configuration import/export.
- Validation report.
- Unit and integration tests.

### Phase 2 acceptance checklist

- A sample feed mill can be represented without hardcoding a new React component.
- A motor and mixer can be created from templates.
- Semantic tags can be mapped to simulated PLC addresses.
- The configuration can be exported and imported.
- Invalid mappings are blocked with clear messages.
- Read-only communication can be tested without operating machinery.
- Existing application functionality remains available.

Arena must stop and wait for approval before Phase 3.

---

# Phase 3 — Plant Designer, Runtime Screens, Interlocks, Commands, and Simulation

### Objective

Create the visual workspace and the safe runtime model for equipment states, commands, permissives, and simulation.

### Tasks

1. Build the Plant Designer canvas.
2. Add drag-and-drop equipment placement.
3. Add move, resize, rotate, duplicate, delete, and align operations.
4. Add areas/zones and visual grouping.
5. Add process-flow connections as explicit entities.
6. Add zoom, pan, grid, snap, and search.
7. Add equipment state symbols.
8. Add live status overlays.
9. Build the semantic Command Manager.
10. Build command acknowledgement and timeout handling.
11. Build the equipment state machine:
    - Offline.
    - Unknown.
    - Ready.
    - Starting.
    - Running.
    - Stopping.
    - Stopped.
    - Faulted.
    - Local.
    - Interlocked.
    - Maintenance.
12. Build the Interlock Engine for non-safety process permissives.
13. Build clear refusal explanations, for example:
    - Mixer cannot start because Conveyor 02 is not running.
    - Pump cannot start because the tank level is low.
    - Equipment is in Local mode.
    - Overload is active.
    - PLC data is stale.
14. Add the Safety Boundary flag to every interlock.
15. Prevent the UI from claiming to replace PLC safety logic.
16. Build Simulation Mode.
17. Add simulated feedback and fault injection.
18. Add command audit and operator identity.
19. Add role-based restrictions for start, stop, reset, publish, and configuration changes.
20. Add recovery of the last known runtime state without pretending that stale state is live.

### Required deliverables

- Plant Designer.
- Equipment symbols.
- Runtime plant view.
- Command Manager.
- Interlock Engine.
- Simulation Engine.
- Audit trail.
- Operator diagnostics.
- Tests for state transitions and interlock explanations.

### Phase 3 acceptance checklist

- An operator can design a small simulated line using drag-and-drop.
- The designed line can be saved, reopened, and versioned.
- A simulated motor can start, run, stop, fault, and reset.
- A blocked start shows the exact reason.
- A raw output cannot be written from arbitrary UI code.
- Command timeout and stale data are visible.
- The same runtime screen can work with simulation tags or real mapped tags.
- No safety claim is made for SCADA-only interlocks.

Arena must stop and wait for approval before Phase 4.

---

# Phase 4 — Sequence Engine, Batch Integration, PLC Commissioning, and Protocol Expansion

### Objective

Add configurable production sequences and connect them to the existing batch, production, inventory, costing, and reporting workflows.

### Tasks

1. Design a versioned sequence model.
2. Implement sequence steps:
   - Start equipment.
   - Stop equipment.
   - Open/close valve.
   - Set speed.
   - Set analog value.
   - Wait for feedback.
   - Wait for weight.
   - Wait for time.
   - Check condition.
   - Branch.
   - Parallel branch.
   - Operator confirmation.
   - Alarm.
   - End.
3. Implement timeouts, retries, pause, resume, abort, and safe stop.
4. Implement sequence state persistence.
5. Implement recovery after application restart.
6. Prevent duplicate sequence execution.
7. Add sequence validation.
8. Add a visual sequence editor.
9. Add process-flow-to-sequence references.
10. Link sequences to actual work orders and batches.
11. Link material consumption to actual equipment and batch steps.
12. Preserve customer-owned material and toll-manufacturing traceability.
13. Link actual batch results to customer orders.
14. Add sequence events to production reports.
15. Add downtime and alarm correlation.
16. Add protocol diagnostics:
    - Poll rate.
    - Read latency.
    - Write latency.
    - Timeout count.
    - Reconnect count.
    - Tag freshness.
17. Add or complete protocol adapters as required by the target market:
    - Modbus TCP.
    - Modbus RTU.
    - OPC UA.
    - Siemens S7 or an approved gateway route.
    - EtherNet/IP or another approved adapter only after requirements are clear.
18. Create commissioning checklists for simulation, dry run, I/O test, and production test.
19. Add a read-only live commissioning mode.
20. Add an explicit production-enable procedure requiring authorized approval.

### Required deliverables

- Sequence engine.
- Sequence editor.
- Sequence persistence and recovery.
- Batch integration.
- Protocol health screens.
- Commissioning checklist.
- Integration tests with a simulated PLC.
- Protocol test fixtures.
- Updated operational and safety documentation.

### Phase 4 acceptance checklist

- A complete sample feed-mill sequence runs in simulation.
- The sequence can pause, resume, abort, and recover after restart.
- A failed feedback causes a timeout and clear alarm.
- Actual batch and material events are recorded.
- The system does not issue commands when PLC communication is stale or unsafe.
- Protocol health and tag quality are visible.
- At least one real or test PLC communication path is verified in read-only mode.
- Production writes require explicit authorized enablement.

Arena must stop and wait for approval before Phase 5.

---

# Phase 5 — Hardening, Deployment, Documentation, Training, and Release

### Objective

Turn the platform into a controlled product that can be installed and commissioned at different factories.

### Tasks

1. Perform full regression testing of the current ERP/SCADA features.
2. Perform security review:
   - Authentication.
   - Authorization.
   - Password handling.
   - Session expiry.
   - Audit log integrity.
   - Network exposure.
   - Secret handling.
3. Perform industrial communication resilience testing.
4. Test PLC disconnect/reconnect.
5. Test application restart during a sequence.
6. Test database restart.
7. Test stale data and duplicate messages.
8. Test operator role restrictions.
9. Test configuration rollback.
10. Test backup and restore.
11. Test configuration import/export across machines.
12. Test simulation mode independently from live mode.
13. Measure realistic scan, command, and screen response times.
14. Define supported operating systems and network requirements.
15. Create installation scripts and environment documentation.
16. Create commissioning documentation.
17. Create operator training documentation.
18. Create administrator training documentation.
19. Create SCADA/PLC engineer documentation.
20. Create protocol support matrix.
21. Create release notes and known limitations.
22. Create a demo factory configuration.
23. Create a factory onboarding checklist.
24. Create a rollback plan for field deployment.
25. Produce the final release candidate.

### Required deliverables

- Test plan and final test report.
- Security and safety review.
- Deployment package.
- Backup/restore procedure.
- Commissioning handbook.
- Operator handbook.
- Engineering handbook.
- Protocol compatibility matrix.
- Demo configuration.
- Release notes.
- Known limitations.
- Final architecture and data dictionary.

### Phase 5 acceptance checklist

- The application installs from documented instructions.
- A demo factory can be created from configuration.
- Simulation works without a PLC.
- Live read-only connection works with the supported protocol.
- The system fails safely when communication is lost.
- Backup and restore are verified.
- Security and permissions are verified.
- Existing business workflows remain usable.
- The owner receives a final release package and a complete list of limitations.

Only after this checklist is accepted may Arena report:

```text
All five phases are complete.
The Pluto SCADA Studio platform is ready for controlled pilot commissioning.
```

---

## 7. Arena's required working protocol

For every task, Arena must use this sequence:

1. Restate the current phase objective.
2. Inspect the relevant code before modifying it.
3. Identify assumptions and risks.
4. Propose the smallest implementation slice.
5. Implement with tests.
6. Show changed files.
7. Show commands executed.
8. Show test results.
9. Show screenshots or reproducible UI verification where relevant.
10. Update documentation.
11. Create a clear commit.
12. Stop at the phase gate.

Arena must not claim that a feature is complete merely because it compiles. For industrial features, completion requires:

- Code.
- Validation.
- Error handling.
- Audit behavior.
- Simulation or test fixture.
- Documentation.
- Acceptance evidence.

---

## 8. Required first message to Arena

After connecting Arena to the GitHub repository, paste the following instruction:

> You are the implementation team for Pluto SCADA Studio. Read `docs/ARENA_AI_PLUTO_SCADA_PLATFORM_PLAN.md` completely before changing code. Work as a senior software architect, full-stack developer, SCADA engineer, PLC communications engineer, automation engineer, QA engineer, and safety reviewer. Start with Phase 1 only. Do not implement Phase 2 or later until the owner explicitly approves it. Inspect the existing repository, preserve all working features, and produce the Phase 1 inventory, architecture, migration plan, safety boundary, risk register, baseline tests, and configuration backup. Do not move safety-critical logic from the PLC to Windows SCADA. Do not write raw PLC outputs directly from UI components. Use semantic tags, a command manager, protocol adapters, versioned configuration, audit logs, simulation, and explicit validation. At the end of Phase 1, stop and report the evidence using the required phase-gate format in the plan.

---

## 9. Suggested GitHub branch strategy

Use these branches:

```text
main
phase-1-discovery
phase-2-config-core
phase-3-designer-runtime
phase-4-sequences-commissioning
phase-5-hardening-release
```

Recommended policy:

- `main` contains only approved stable work.
- Each phase starts from the latest approved `main`.
- Arena works in the phase branch.
- The owner reviews the phase report and pull request.
- Merge only after acceptance.
- Tag every approved phase, for example:
  - `phase-1-approved`
  - `phase-2-approved`
  - `phase-3-approved`
  - `phase-4-approved`
  - `v1.0.0-pilot`

---

## 10. Important commercial and technical reality

The platform can greatly reduce repetitive SCADA development, but it cannot honestly guarantee that every factory will be commissioned in one or two days regardless of size. The actual time depends on I/O count, PLC type, existing drawings, wiring quality, instruments, drives, safety circuits, protocol quality, and the amount of live testing required.

A realistic commercial promise is:

- One to two days for a prepared small or medium plant with standardized PLC blocks and documented tags.
- Several days for a medium plant requiring mapping and commissioning.
- One to three weeks or more for undocumented legacy plants, electrical modifications, custom devices, or PLC changes.

Arena must preserve this distinction in product documentation and must not advertise unsafe or unrealistic commissioning guarantees.

---

## 11. Definition of success

The project succeeds when a qualified engineer can:

1. Create a new factory.
2. Select a PLC connection.
3. Add equipment from templates.
4. Map semantic signals to PLC tags.
5. Draw the plant layout.
6. Define non-safety process permissives.
7. Build a sequence using visual steps.
8. Validate the configuration.
9. Run the sequence in simulation.
10. Test alarms and faults.
11. Connect in read-only mode.
12. Perform a controlled commissioning procedure.
13. Enable production only with authorization.
14. Record batches, materials, alarms, downtime, and production reports.
15. Export and restore the complete factory configuration.

The final product must be a configurable industrial platform, not merely a fixed feed-mill screen with a drag-and-drop decoration layer.
