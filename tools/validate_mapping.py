"""Offline repository checks. No PLC access and no online verification."""

import argparse
from copy import deepcopy
import ast
import hashlib
import io
import json
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
import zipfile

ROOT = Path(__file__).resolve().parents[1]
if __name__ == "__main__":
    sys.path.insert(0, str(ROOT))

from tools.package_shared_dose import BASE, rows, simulation_sources

# Fingerprints are change controls, not a PLC configuration or proof of deployment.
ARCHIVE = "f4b70bcab0eeb0bbf9ebd7289b33bbe497181f52:feed control.zap17"
SHA = "b3aaaefa47502058b5dcd604aa7569c926ee03d726934c5fda4afbe41ec00e6e"
IO_SHA = "6d5b440a22069b70105b90fea9ceac078aec152bcfe0b58e0bf2af233de0716e"
ARCHIVE_DB = 100  # Pinned REQ2 archive evidence, not the CHG1 deployment DB.


def obj(**fields):
    return {
        "type": "object",
        "properties": fields,
        "required": list(fields),
        "additionalProperties": False,
    }


# Draft 2020-12 schema for the in-memory source projection. Not a runtime contract.
NAME = {"type": "string", "minLength": 1}
SCHEMA = obj(
    db={"type": "integer", "minimum": 1},
    protocol=NAME,
    emergency=NAME,
    layout={
        "type": "object",
        "minProperties": 16,
        "additionalProperties": obj(type=NAME, bit={"type": "integer", "minimum": 0}),
    },
    channels={
        "type": "array",
        "minItems": 50,
        "maxItems": 50,
        "uniqueItems": True,
        "items": obj(
            tag=NAME,
            output=NAME,
            overload=NAME,
            channel={"type": "integer", "enum": [*range(1, 50), 53]},
        ),
    },
    commands={
        "type": "array",
        "minItems": 5,
        "uniqueItems": True,
        "items": obj(action={"type": "integer"}, decision={"type": "integer"}),
    },
)
SCHEMA["$schema"] = "https://json-schema.org/draft/2020-12/schema"


def check(ok, reason):
    if not ok:
        raise ValueError(reason)


def evidence(raw):
    # Only decode the pinned export. These PLF offsets are not a general TIA parser.
    check(hashlib.sha256(raw).hexdigest() == SHA, "unreviewed TIA archive")
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        check(z.testzip() is None, "archive CRC")
        plf = z.read(r"System\PEData.plf")
        db = sqlite3.connect(":memory:")
        try:
            db.deserialize(z.read(r"XRef\XRef.db"))
            links = set(db.execute("select left,right from rels"))
            check(
                {(279, 1127), (1127, 1108)} <= links, "OB1 / FC3 / FC2 reference chain"
            )
            bits = set(
                db.execute("select left,firstBit from rels join addrs on right=obj")
            )
            check(
                bits == {(1127, 0)} | {(1108, n) for n in range(16, 48)}, "XRef inputs"
            )
        finally:
            db.close()
    numbers = {}
    for name, number, flag in [
        (b"DB_SCADA_CW", ARCHIVE_DB, 0),
        (b"DB_BST106", 2, 1),
        (b"FC_DoseSim", 3, 1),
        (b"FC_ManualRequests", 2, 1),
    ]:
        start = plf.index(name + b"! ", 680000) + len(name)
        numbers[name] = int.from_bytes(plf[start + 66 : start + 70], "little")
        check(
            numbers[name] == number and plf[start + 37] == flag, f"PLF mismatch: {name}"
        )
    return numbers[b"DB_SCADA_CW"]


def channels(records):
    tags = {}
    addresses = set()
    for row in records:
        name, addr = row["PDF_label"].lower(), row["Address"]
        check(name and name not in tags, f"duplicate or missing tag {name}")
        check(addr not in addresses, f"duplicate address {addr}")
        tags[name] = addr
        addresses.add(addr)
    inputs = {f"%I{n // 8}.{n % 8}" for n in range(16, 48)}
    outputs = {f"%Q{n // 8}.{n % 8}" for n in range(16, 65)} | {"%Q8.4"}
    check(addresses == inputs | outputs, "missing or unknown I/Q")
    result = []
    exempt = {"sarena", "q_siren_2"} | {f"gt_{i}" for i in range(1, 17)}
    for name, q in tags.items():
        if q not in outputs:
            continue
        byte, bit = map(int, q[2:].split("."))
        trip = "NOT_MAPPED" if name in exempt else tags.get(name + "_ov")
        check(name in exempt or trip in inputs, f"no overload for {name}")
        result.append(
            dict(tag=name, output=q, overload=trip, channel=(byte - 2) * 8 + bit + 1)
        )
    check({x["overload"] for x in result} == inputs | {"NOT_MAPPED"}, "orphan overload")
    fingerprint = "\n".join(r["Address"] + " " + r["PDF_label"] for r in records)
    check(
        hashlib.sha256(fingerprint.encode()).hexdigest() == IO_SHA,
        "unreviewed tag reassignment",
    )
    return result


def layout(source):
    block = source.split('DATA_BLOCK "DB_SCADA_CW"')[1].split("END_DATA_BLOCK")[0]
    check("S7_Optimized_Access := 'FALSE'" in block, "DB must be standard")
    fields = {}
    bit = 0
    for line in block.split("END_STRUCT")[0].split("STRUCT")[1].strip().splitlines():
        name, kind = [s.strip() for s in line.strip(";").split(":")]
        check(name not in fields, "duplicate DB field")
        if kind != "Bool":
            bit = (bit + 15) // 16 * 16
        fields[name] = dict(type=kind, bit=bit)
        bit += {"Word": 16, "Real": 32, "DWord": 32, "Bool": 1}[kind]
    check(bit == 304, "DB length")
    return fields


def routes(app, routing):
    defs = app.split("export const WORKSTATION_DEFS:")[1].split("\n];")[0]
    keys = re.findall(r'\bkey: "([^"]+)"', defs)
    check(keys and len(keys) == len(set(keys)), "duplicate workstation/subitem key")
    caps = {}
    for part in re.split(r'(?=\n  \{\s*key: "[FS]\d+")', defs)[1:]:
        key = re.search(r'key: "(\w+)"', part)[1]
        subs = re.findall(r'subTab: "([^"]+)"', part)
        check(len(subs) == len(set(subs)), "duplicate subtab " + key)
        caps[key] = subs
    paths, seen = set(), set()
    body = routing.split("export const ROUTES:")[1].split("];")[0]
    for row in re.findall(r"\{([^{}]+)\}", body):
        data = dict(re.findall(r'(\w+):\s*"([^"]*)"', row))
        path, ws, sub = data["path"], data["ws"], data.get("sub")
        check(
            ws in caps
            and data.get("title", "").strip()
            and (sub is None or sub in caps[ws]),
            "route without capability: " + path,
        )
        check(path not in paths and (ws, sub) not in seen, "duplicate route " + path)
        paths.add(path)
        seen.add((ws, sub))
    check(set(caps) == {w for w, _ in seen} and seen, "workstation without route")
    return len(paths)


def projection(db):
    from pluto_scada.plc.siemens_s7_manager import SCADA_DB, line_protections

    check(db == ARCHIVE_DB, "Legacy archive DB mismatch")
    check(SCADA_DB == 3, "Active CHG1 transport must use DB3")
    mapped = channels(rows(BASE / "IO.csv"))
    sources = dict(simulation_sources())
    fields = layout(sources["02_DB_DoseSim.db"])
    fc = sources["05_FC_DoseSim.scl"]
    check(
        '"FC_ManualRequests"();' in fc and "IF NOT %I0.0 THEN" in fc,
        "FC call / emergency",
    )
    check("DW#16#52455132" in fc and "W#16#4357" in fc, "REQ2 signature")
    trips = line_protections()
    for item in mapped:
        n, trip = item["channel"], item["overload"]
        if item["output"] == "%Q4.2":
            check(item["output"] not in trips, "retired channel still exposed")
        else:
            check((trips[item["output"]] or "NOT_MAPPED") == trip, "backend overload")
        expected = f"{n}: #Supported := TRUE;"
        if trip != "NOT_MAPPED":
            expected += f" #Trip := {trip};"
        check(f"      {expected} // {item['tag']}\n" in fc, f"SCL channel {n}")
    for token in [
        "#ResultCode := #ActionCode;",
        "#ResultCode := 2;",
        "#ActionCode = 1)",
        "#ActionCode = 2 THEN",
        "#ActionCode >= 11",
        "#ActionCode <= 13",
        '"DB_SCADA_CW".StartEvent := INT_TO_WORD(#Channel);',
        '"DB_SCADA_CW".StopEvent := INT_TO_WORD(#Channel);',
        "OR INT_TO_DWORD(#ResultCode);",
    ]:
        check(token in fc, "missing SCL command/decision: " + token)
    text = (ROOT / "pluto_scada/plc/siemens_s7_manager.py").read_text()
    tree = ast.parse(text)
    def db_calls(tree):
        return (node for node in ast.walk(tree) if isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr in ("db_read", "db_write"))

    def cw_handle(node):
        # The CW block is addressed by the SCADA_DB default or the manager's
        # auto-detected cw_db (renumbered site projects); nothing else may be used.
        arg = node.args[0]
        return (isinstance(arg, ast.Name) and arg.id == "SCADA_DB") or (
            isinstance(arg, ast.Attribute) and arg.attr == "cw_db"
            and isinstance(arg.value, ast.Name) and arg.value.id == "self")

    probed = set()
    for method in ast.walk(tree):
        if isinstance(method, ast.FunctionDef) and method.name == "_detect_cw_db":
            # Read-only CW/CHG1 signature probe over candidate DB numbers.
            probed.update(id(n) for n in ast.walk(method))
    for node in db_calls(tree):
        if id(node) not in probed:
            check(cw_handle(node), "DB access bypasses SCADA_DB")
    legacy_methods = {'read_snapshot', '_read_block', '_review_word', 'submit_manual'}
    accesses = [(node.func.attr, ast.literal_eval(node.args[1]))
                for method in ast.walk(tree) if isinstance(method, ast.FunctionDef)
                and method.name in legacy_methods for node in db_calls(method)]
    check(f"struct.unpack_from('>II', data, {fields['RequestPacket']['bit']//8})" in text,
          'driver packet pair offset')
    check(
        sorted(accesses)
        == sorted(
            [("db_read", 0)] * 3  # _read_block + read_snapshot weight read + its post-detect retry
            + [
                (op, fields[name]["bit"] // 8)
                for op, name in [
                    ("db_write", "ReviewRequest"),
                    ("db_write", "RequestPacket"),
                    ("db_read", "Decision"),
                ]
            ]
        ),
        "driver offsets",
    )
    check(
        "b'REQ2'" in text and "result[3] == packet[3]" in text,
        "driver protocol / decision",
    )
    return dict(
        db=db,
        protocol="REQ2",
        emergency="%I0.0",
        channels=mapped,
        layout=fields,
        commands=[dict(action=n, decision=n) for n in (1, 2, 11, 12, 13)],
    )


def fact(value, evidence, source="SCL", status="VERIFIED"):
    return dict(value=deepcopy(value), source=source, evidence=evidence, status=status)


def contract(view):
    # VERIFIED is scoped to the cited artifact, never commissioning approval.
    scl = "05_FC_DoseSim.scl / FC_ManualRequests"
    db = "Generated DB_SCADA_CW STRUCT; archive offsets not independently exported"
    archive = "TIA_ARCHIVE"
    xref = "CROSS_REFERENCE"
    pending = "UNVERIFIED"
    return dict(
        archive=fact(SHA, ARCHIVE, archive),
        cpu=fact(
            "1214C AC/DC/Rly 6ES7 214-1BG40-0XB0",
            "PEData.plf CPU strings",
            archive,
            pending,
        ),
        firmware=fact(
            "V4.2", "Offline CPU profile; online version unknown", archive, pending
        ),
        db=fact(view["db"], "PEData.plf DB_SCADA_CW +66 offline number", archive),
        scaleDB=fact(2, "PEData.plf DB_BST106 +66", archive),
        protocol=fact(view["protocol"], "FC_DoseSim MonitorProtocol"),
        sizeBytes=fact(38, db),
        layout={k: fact(v, db) for k, v in view["layout"].items()},
        archiveLayout=fact(
            None, "Need TIA standard DB offset export", archive, pending
        ),
        emergency=fact(view["emergency"], "XRef FC3 bit 0", xref),
        chain=fact(
            ["OB1", "FC_DoseSim", "FC_ManualRequests"], "XRef rels 279→1127→1108", xref
        ),
        packets={
            name: fact({"sequence": "31:16", "channel": "15:8", low: "7:0"}, scl)
            for name, low in [("RequestPacket", "action"), ("Decision", "result")]
        },
        commands=fact(
            view["commands"], scl + " success echoes action; TK only 11..13, stop 2"
        ),
        rejected=fact(
            {
                "3": "invalid",
                "4": "mode/emergency",
                "5": "trip",
                "6": "session initialization",
                "7": "TK occupied",
            },
            scl,
        ),
        channels={
            c["tag"]: fact(
                c,
                "IO.csv → generated CASE #Channel; Q assignment not proven",
                "SCL",
                pending,
            )
            for c in view["channels"]
        },
        exceptions=fact(
            [c["tag"] for c in view["channels"] if c["overload"] == "NOT_MAPPED"],
            "No mapped trip in channel CASE; engineering disposition required",
            "SCL",
            "FIELD_REQUIRED",
        ),
        events=fact(
            {"StartEvent": "channel", "StopEvent": "channel", "clear": "each scan"}, scl
        ),
        execution=fact(
            None,
            "No absolute Q references in pinned XRef; indirect writes unresolved",
            xref,
            pending,
        ),
        feedback=fact(
            None,
            "Independent movement/position feedback not proven",
            "FIELD_TEST",
            "FIELD_REQUIRED",
        ),
        states=fact(
            "SENT PLC_ACCEPTED PLC_ACCEPTED_NO_Q_CHANGE OUTPUT_ON OUTPUT_OFF OVERLOAD_INPUT REJECTED_SEQUENCE REJECTED TIMEOUT DISCONNECTED STALE FEEDBACK_UNAVAILABLE".split(),
            "Client vocabulary; not PLC decision codes or witnessed transitions",
            "FIELD_TEST",
            pending,
        ),
        quality=fact(
            ["LIVE", "STALE", "DISCONNECTED"],
            "Proposed observation classes; no field trace",
            "FIELD_TEST",
            pending,
        ),
        timeout=fact(
            None,
            "No validated end-to-end bound; immediate decision read then up to 12 retries at 20 ms plus IO",
            "FIELD_TEST",
            "FIELD_REQUIRED",
        ),
        capability=fact(
            None,
            "Physical manual execution, automatic dispatch and loss/restart behavior not witnessed",
            "FIELD_TEST",
            "FIELD_REQUIRED",
        ),
    )


def matrix(doc):
    lines = [
        "<!-- REQ2 matrix -->",
        "## Offline request matrix — not a FAT record",
        "",
        "DB and FC references are offline only. Start/Stop columns show the conditional one-scan event value, not an observation. Decision is the expected success byte (start / stop). Start requires manual mode and healthy emergency state; TK also requires free selection. NOT_MAPPED is pending review, not a bypass approval. Q read-back is a target only. No executor or independent motion feedback established.",
        "",
        "|Equipment|Q|OL|Channel|StartEvent|StopEvent|Decision|Read-back|Feedback|Execution|",
        "|---|---|---|---|---|---|---|---|---|---|",
    ]
    for row in doc["channels"].values():
        c = row["value"]
        n = c["channel"]
        start = "11–13" if 7 <= n <= 16 else "1"
        lines.append(
            f"|{c['tag']}|{c['output']}|{c['overload']}|{n}|{n}|{n}|{start} / 2|{c['output']} unobserved|Unavailable|{doc['execution']['status']}|"
        )
    return "\n".join(lines) + "\n"


def unique(pairs):
    check(len(dict(pairs)) == len(pairs), "duplicate JSON key")
    return dict(pairs)


def validate_contract(doc, view, strict=False):
    from jsonschema import Draft202012Validator

    expected = contract(view)
    Draft202012Validator(contract_schema(expected)).validate(doc)
    if strict:
        blocked = [
            k for k, v in doc.items() if "status" in v and v["status"] != "VERIFIED"
        ]
        check(not blocked, "BLOCKED: " + ", ".join(blocked))


def contract_schema(expected):
    # Pin each reviewed evidence record, including nulls and exception lists.
    def schema(node):
        if "status" in node:
            return obj(**{k: {"const": v} for k, v in node.items()})
        return obj(**{k: schema(v) for k, v in node.items()})

    return {"$schema": SCHEMA["$schema"], **schema(expected)}


def compare_plc_tags(path):
    """Compare exported TIA Bool symbols, not a proxy for hardware or Q ownership."""
    from openpyxl import load_workbook

    expected = {r["Address"]: r["PDF_label"].casefold() for r in rows(BASE / "IO.csv")}
    names = set(expected.values())
    found = set()
    errors = []
    workbook = load_workbook(path, read_only=True)
    try:
        for sheet in workbook:
            records = sheet.values
            columns = [str(v).strip().casefold() for v in next(records, ())]
            keys = ["name", "data type", "logical address"]
            if not set(keys) <= set(columns):
                continue
            check(
                not {"source", "status"} <= set(columns),
                "Review workbook is not a TIA export",
            )
            for record in records:
                name, kind, address = (
                    str(record[columns.index(k)] or "").strip() for k in keys
                )
                address = "%" + address.upper().lstrip("%")
                if address not in expected and name.casefold() not in names:
                    continue
                if address in found:
                    errors.append(f"duplicate {address}")
                found.add(address)
                if (
                    expected.get(address) != name.casefold()
                    or kind.casefold() != "bool"
                ):
                    errors.append(
                        f"{address}: {name} {kind}, expected {expected.get(address)} Bool"
                    )
    finally:
        workbook.close()
    errors.extend(f"missing {a}" for a in sorted(expected.keys() - found))
    check(not errors, "; ".join(errors))


def main():
    from jsonschema import Draft202012Validator

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path)
    parser.add_argument(
        "--strict", action="store_true", help="require complete field evidence"
    )
    parser.add_argument("--schema", action="store_true")
    parser.add_argument(
        "--plc-tags",
        type=Path,
        help="Independent TIA .xlsx export (English column names)",
    )
    args = parser.parse_args()
    Draft202012Validator.check_schema(SCHEMA)
    if args.schema:
        print(json.dumps(contract_schema(contract(projection(ARCHIVE_DB))), indent=2))
        return
    raw = (
        args.archive.read_bytes()
        if args.archive
        else subprocess.check_output(["git", "show", ARCHIVE], cwd=ROOT)
    )
    view = projection(evidence(raw))
    if args.plc_tags:
        compare_plc_tags(args.plc_tags)
        print(
            "TIA export: 82 equipment Bool symbols match; hardware and writers not checked"
        )
    validator = Draft202012Validator(SCHEMA)
    validator.validate(view)
    candidate = BASE / "siemens_contract.json"
    doc = json.loads(candidate.read_text(encoding="utf8"), object_pairs_hook=unique)
    validate_contract(doc, view)
    check(
        (ROOT / "docs/SCADA_PLC_COMMAND_CONTRACT.md")
        .read_text(encoding="utf8")
        .endswith(matrix(doc)),
        "stale command matrix",
    )
    src = ROOT / "frontend/src"
    count = routes((src / "App.tsx").read_text(), (src / "routing.ts").read_text())
    command_sites(src)
    print(
        f"Legacy REQ2 evidence checks passed for DB{view['db']}; live S7 binding DB3; {count} routes"
    )
    print(
        "UNVERIFIED: online CPU, Q assignments, full archive offsets and field execution"
    )
    if args.strict:
        try:
            validate_contract(doc, view, strict=True)
        except ValueError as exc:
            raise SystemExit(str(exc)) from exc


def command_sites(src):
    code = "\n".join(path.read_text() for path in src.rglob("*.ts*"))
    for cmd in [
        "/api/plc/s7/manual-request",
        "/api/plc/s7/line-command",
        "/api/plc/s7/line-io",
        "/activate`",
    ]:
        check(code.count(cmd) == 1, "duplicate/missing command " + cmd)
    check("/api/plc/s7/line-heartbeat" not in code, "F1 must not own CHG1 renewal")
    # The Kinco workstation and its API comments use a separate address space.
    line_code = "\n".join(
        (src / "components" / file).read_text()
        for file in (
            "LiveLine.tsx",
            "S7Synoptic.tsx",
            "LineReview.ts",
            "AdvancedLine.tsx",
            "LineStream.ts",
            "LineKeypad.tsx",
            "LineEquipment.tsx",
            "OrderDesk.tsx",
        )
    )
    mapped = channels(rows(BASE / "IO.csv"))
    for address in re.findall(r"%[IQ]\d+\.\d+", line_code):
        check(
            address
            in {"%I0.0"} | {x[k] for x in mapped for k in ("output", "overload")},
            "unknown UI address " + address,
        )


if __name__ == "__main__":
    main()
