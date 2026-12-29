"""Install and verify the original Sky Study mod on a fresh K1 or K2 root."""

import argparse
import hashlib
import json
import struct
import subprocess
import sys
import zipfile
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

TABLE = "camerastyle.2da"
MODULE = "modules/study.mod"
AREA = "atrium.are"
AREA_COMMENT = "Sky Study patched area"
ARCHIVE = "sky-study"
COMPONENT_GUID = "9e6f7e1d-cb01-43b1-b140-7e2f60ea04c0"
REVIEWED_SLOT = f".modsync-reviewed-{COMPONENT_GUID}-slot0"
FIXTURE_MODULE = "modules/fixture_scope.mod"
FIXTURE_BIF = "data/fixture_scope.bif"
FIXTURE_TABLE = "fixture_strings.2da"
GLOBAL_CATALOG = "globalcat.2da"
SPELL_TABLE = "spells.2da"
SPELL_LABEL = "MS_FIXTURE_SPELL"
FIXTURE_AUDIO = Path("streammusic/study_fixture_tone.mp3")
FIXTURE_AUDIO_MEMBER = Path("music/replacement-tone.mp3")
FIXTURE_GLOBAL = "MS_FIXTURE_READY"
FIXTURE_SCRIPT = "fixture_hook.ncs"
COMPILE_SOURCE = "fixture_compile.nss"
COMPILED_SCRIPT = "fixture_compile.ncs"
COMPILED_TEXT = "Original compiler fixture."
FIXTURE_ARE = "fixture_area.are"
FIXTURE_GIT = "fixture_area.git"
FIXTURE_DLG = "fixture_talk.dlg"
FIXTURE_GFF_MEMBERS = (
    "module.ifo", FIXTURE_ARE, FIXTURE_GIT, FIXTURE_DLG, "fixture_crate.utp", "fixture_second.utp",
)
FIXTURE_LINE = b"An original patch caption."
TLK_HEADER = struct.Struct("<8sIII")
TLK_RECORD = struct.Struct("<I16sIIIII")
RETAIL_BINARY_EXTENSIONS = {".asi", ".dll", ".exe", ".flt", ".m3d"}
LOOSE_NAME = "studyloose.txt"
LOOSE_BYTES = b"Original Sky Study loose-file notice.\n"
NOTICES = (
    ("Copy", "studycopy.txt", b"Original Sky Study reference notice.\n"),
    ("Move", "studymove.txt", b"Original Sky Study installation note.\n"),
)
CLEANUP_DIRECTORY = "override/modsync-fixture-cleanup"
CLEANUP_INPUTS = {
    "rename-source.txt": b"Original fixture rename notice.\n",
    "delete-source.txt": b"Original fixture delete notice.\n",
    "pair.tga": b"Fixture TGA sentinel.\n",
    "pair.tpc": b"Fixture duplicate TPC sentinel.\n",
    "standalone.tpc": b"Fixture unpaired TPC sentinel.\n",
    "nested/pair.tpc": b"Fixture nested TPC sentinel.\n",
}
CLEANUP_OUTPUTS = {
    "renamed.txt": "rename-source.txt",
    "pair.tga": "pair.tga",
    "standalone.tpc": "standalone.tpc",
    "nested/pair.tpc": "nested/pair.tpc",
}
CHANGES = rf"""[Settings]
FileExists=1
InstallerMode=1
PlaintextLog=1

[TLKList]
{{tlk}}
[InstallList]
{{install}}
[2DAList]
Table0=camerastyle.2da
{{tables}}
[camerastyle.2da]
ChangeRow0=study_camera

[study_camera]
RowLabel=1
distance=7

[GFFList]
File0={AREA}
{{gff}}
[{AREA}]
!Destination={{study_module}}
Comments={AREA_COMMENT}

{{sections}}[CompileList]
{{compile}}
[SSFList]
"""


STRUCTURED_SECTIONS = {
    "tlk": "StrRef7=0\n",
    "install": "Install_folder0={fixture_module}\n",
    "tables": f"Table1={FIXTURE_TABLE}\nTable2={GLOBAL_CATALOG}\nTable3={SPELL_TABLE}\n",
    "compile": f"File0={COMPILE_SOURCE}\n",
    "gff": f"File1={FIXTURE_ARE}\nFile2={FIXTURE_GIT}\nFile3={FIXTURE_DLG}\n",
    "sections": rf"""[Install_folder0]
Replace0={FIXTURE_SCRIPT}

[{FIXTURE_TABLE}]
!ReplaceFile=1
ChangeRow0=fixture_caption

[fixture_caption]
LabelIndex=fixture_caption
strref=StrRef7

[{GLOBAL_CATALOG}]
AddRow0=fixture_global

[fixture_global]
ExclusiveColumn=name
name={FIXTURE_GLOBAL}
type=Boolean

[{FIXTURE_ARE}]
!Destination={{fixture_module}}
Rooms\1\EnvAudio=7
Rooms\1\AmbientScale=0.5

[{FIXTURE_GIT}]
!Destination={{fixture_module}}
Placeable List\1\TemplateResRef=fixture_second

[{FIXTURE_DLG}]
!Destination={{fixture_module}}
EntryList\1\RepliesList\0\IsChild=0
ReplyList\1\EntriesList\0\Active=fixture_guard

""",
}


@dataclass
class StructuredPatch:
    module_path: str
    members: dict[str, bytes]
    module_before: dict[str, str]
    documents: dict[str, dict]
    table: list[dict]
    global_catalog: list[dict]
    spells: list[dict]
    spell_source: str
    tlk: bytes


def fixture_layout_path(path: str, files: list[str]) -> str:
    directory, name = path.split("/", 1)
    spellings = {
        parent for entry in files
        for parent, slash, _ in [entry.partition("/")]
        if slash and parent.casefold() == directory
    }
    if len(spellings) == 1:
        directory, = spellings
    return f"{directory}/{name}"


def generated_fixture_path(path: str, manifest: dict[str, str]) -> str:
    matches = [entry for entry in manifest if entry.casefold() == path.casefold()]
    if len(matches) != 1:
        raise ValueError(f"expected exactly one generated fixture path for {path}, found {matches}")
    return matches[0]


def overlay_fixture(layout: dict, game: str) -> None:
    """Add the original guide's patch targets to the projected inventory."""
    fixture_module = fixture_layout_path(FIXTURE_MODULE, layout["files"])
    fixture_audio = fixture_layout_path(FIXTURE_AUDIO.as_posix(), layout["files"])
    layout["files"].extend([fixture_module, FIXTURE_BIF, fixture_audio])
    fixture_bif_members = [FIXTURE_TABLE]
    if not any(name.casefold() == "nwscript.nss"
               for members in layout.get("bif_members", {}).values() for name in members):
        fixture_bif_members.append("nwscript.nss")
    additions = {
        "capsule_members": {
            fixture_module: [
                "module.ifo", FIXTURE_ARE, FIXTURE_GIT, FIXTURE_DLG, FIXTURE_SCRIPT,
                "fixture_crate.utp", "fixture_second.utp",
            ],
        },
        "capsule_area_rooms": {
            fixture_module: {FIXTURE_ARE: ["fixture_room_b", "fixture_room_a"]},
        },
        "capsule_git_instances": {
            fixture_module: {FIXTURE_GIT: {"placeables": ["fixture_crate", "fixture_crate"]}},
        },
        "capsule_dialogues": {
            fixture_module: {FIXTURE_DLG: {
                "starts": [1, 0],
                "entries": [[{"index": 1}], [{"index": 0, "is_child": True}]],
                "replies": [[], [{"index": 1}]],
            }},
        },
        "bif_members": {FIXTURE_BIF: fixture_bif_members},
        "bif_table_shapes": {FIXTURE_TABLE: {
            "columns": ["label", "strref"],
            "row_labels": ["0", "1"],
            "cells": [
                {"row": 0, "column": "label", "value": "fixture_control"},
                {"row": 1, "column": "label", "value": "fixture_caption"},
                {"row": 1, "column": "strref", "value": "42"},
            ],
        }},
    }
    for key, records in additions.items():
        existing = layout.setdefault(key, {})
        if existing.keys() & records.keys():
            raise ValueError(f"filename layout contains a conflicting {key} fixture")
        existing.update(records)
    caption = {"strref": 42, "text": "An original fixture caption."}
    talk_table = layout.setdefault("dialog_tlk", {
        "entry_count": {"k1": 49265, "k2": 136487}[game],
    })
    count = talk_table.get("entry_count") if isinstance(talk_table, dict) else None
    if type(count) is not int or count <= caption["strref"]:
        raise ValueError("projected talk table must include the fixture caption's StrRef")
    entries = talk_table.setdefault("entries", [])
    if not isinstance(entries, list) or any(not isinstance(entry, dict) for entry in entries):
        raise ValueError("projected talk table entries must be a list of objects")
    existing = [entry for entry in entries if entry.get("strref") == caption["strref"]]
    if not existing:
        entries.append(caption)
    elif existing != [caption]:
        raise ValueError("projected talk table conflicts with the fixture caption")


def append_tlk(baseline: bytes, text: bytes) -> tuple[int, bytes]:
    """Construct the expected TLK bytes without running either patch backend."""
    signature, language, count, text_start = TLK_HEADER.unpack_from(baseline)
    if (signature != b"TLK V3.0" or text_start != TLK_HEADER.size + count * TLK_RECORD.size
            or text_start > len(baseline)):
        raise ValueError("unexpected generated TLK header")
    row = TLK_RECORD.pack(1, b"", 0, 0, len(baseline) - text_start, len(text), 0)
    return count, (
        TLK_HEADER.pack(signature, language, count + 1, text_start + TLK_RECORD.size)
        + baseline[TLK_HEADER.size:text_start] + row + baseline[text_start:] + text
    )


def normalize_empty_tlk_offsets(data: bytes) -> bytes:
    """Patcher serializers may record a cursor on entries with no text."""
    _, _, count, text_start = TLK_HEADER.unpack_from(data)
    if text_start != TLK_HEADER.size + count * TLK_RECORD.size or text_start > len(data):
        raise ValueError("unexpected installed TLK table extent")
    normalized = bytearray(data)
    for record in range(TLK_HEADER.size, text_start, TLK_RECORD.size):
        offset, length = struct.unpack_from("<II", data, record + 28)
        if offset + length > len(data) - text_start:
            raise ValueError("invalid text range in installed TLK")
        if length == 0:
            struct.pack_into("<I", normalized, record + 28, 0)
    return bytes(normalized)


def field(fields: list[dict], name: str) -> dict:
    return next(item for item in fields if item["label"] == name)


def set_field(fields: list[dict], name: str, kind: str, old, new) -> None:
    target = field(fields, name)
    if target != {"label": name, "type": kind, "value": old}:
        raise ValueError(f"unexpected input value for fixture field {name}")
    target["value"] = new


def prepare_structured(
    kq: Path, work: Path, game: Path, study: Path, layout: dict, fixture_module: str,
) -> StructuredPatch:
    module = work / "before-fixture-module"
    unpack_module(kq, game / fixture_module, module)
    before = game_manifest(module)
    are, git, dlg = (area_document(kq, module / name) for name in (FIXTURE_ARE, FIXTURE_GIT, FIXTURE_DLG))
    rooms = field(are["fields"], "Rooms")["value"]
    if [field(room["fields"], "RoomName")["value"] for room in rooms] != ["fixture_room_b", "fixture_room_a"]:
        raise ValueError("unexpected fixture room order")
    set_field(rooms[1]["fields"], "EnvAudio", "Int", 0, 7)
    set_field(rooms[1]["fields"], "AmbientScale", "Float", 1.0, 0.5)
    placeables = field(git["fields"], "Placeable List")["value"]
    if len(placeables) != 2:
        raise ValueError("expected two placeables with the same template")
    set_field(placeables[1]["fields"], "TemplateResRef", "ResRef", "fixture_crate", "fixture_second")
    entries = field(dlg["fields"], "EntryList")["value"]
    replies = field(dlg["fields"], "ReplyList")["value"]
    set_field(field(entries[1]["fields"], "RepliesList")["value"][0]["fields"], "IsChild", "Byte", 1, 0)
    set_field(field(replies[1]["fields"], "EntriesList")["value"][0]["fields"], "Active", "ResRef", "", "fixture_guard")

    first_new_index, expected_tlk = append_tlk((game / "dialog.tlk").read_bytes(), FIXTURE_LINE)
    _, source_tlk = append_tlk(TLK_HEADER.pack(b"TLK V3.0", 0, 0, TLK_HEADER.size), FIXTURE_LINE)
    get_table = [kq, "--no-cache", "--install", game, "cat", FIXTURE_TABLE]
    table = json.loads(subprocess.check_output(get_table, text=True))
    if table["source"] != "chitin" or table["content"][1]["strref"] != "42":
        raise ValueError("expected the original fixture caption in the generated BIF")
    rows = table["content"]
    rows[1]["strref"] = str(first_new_index)
    listed_files = {path.casefold() for path in layout["files"]}

    def projected_table_source(name: str, table: dict, archive_matches: bool) -> bool:
        path = "override/" + name
        if path in listed_files:
            return table["source"] == "override" and table["path"].casefold() == path
        return archive_matches

    catalog_command = [kq, "--no-cache", "--install", game, "cat", GLOBAL_CATALOG]
    catalog = json.loads(subprocess.check_output(catalog_command, text=True))
    globals_before = catalog["content"]
    if (not projected_table_source(GLOBAL_CATALOG, catalog, catalog["source"] in {"chitin", "rims"})
            or not globals_before
            or [row["_row"] for row in globals_before] != layout["bif_table_shapes"][GLOBAL_CATALOG]["row_labels"]
            or globals_before[0]["name"] != "STUDY_GATE"):
        raise ValueError("expected the projected global catalog and Study variable from the declared source")
    globals_after = [
        *globals_before,
        {"_row": str(len(globals_before)), "name": FIXTURE_GLOBAL, "type": "Boolean"},
    ]
    spell_command = [kq, "--no-cache", "--install", game, "cat", SPELL_TABLE]
    spells = json.loads(subprocess.check_output(spell_command, text=True))
    spell_rows = spells["content"]
    spell_shape = layout["bif_table_shapes"][SPELL_TABLE]
    labels = spell_shape["row_labels"]
    columns = set(spell_shape["columns"]) | {"_row"}
    k1 = layout["game"] == "k1"
    archived_spells = (spells["path"] == "rims/global.rim/" + SPELL_TABLE
                       if k1 else spells["source"] == "chitin")
    if (not projected_table_source(SPELL_TABLE, spells, archived_spells)
            or not spell_rows or [row["_row"] for row in spell_rows] != labels
            or any(row.keys() != columns for row in spell_rows)
            or not labels[-1].isascii() or not labels[-1].isdecimal()
            or spell_rows[-1]["label"] == SPELL_LABEL):
        raise ValueError("expected the complete projected spell table from the declared source")
    spells_after = [*spell_rows[:-1], dict(spell_rows[-1], label=SPELL_LABEL)]
    header = [kq, "--no-cache", "--install", game, "cat", "nwscript.nss"]
    if json.loads(subprocess.check_output(header, text=True))["source"] != "chitin":
        raise ValueError("expected the original script interface in the generated BIF")
    return StructuredPatch(
        module_path=fixture_module,
        members={
            **{name: (module / name).read_bytes() for name in (FIXTURE_ARE, FIXTURE_GIT, FIXTURE_DLG)},
            FIXTURE_SCRIPT: (study / "study_cross.ncs").read_bytes(),
            "append.tlk": source_tlk,
            "nwscript.nss": subprocess.check_output([*header, "--raw"]),
            COMPILE_SOURCE: f'void main() {{ PrintString("{COMPILED_TEXT}"); }}\n'.encode("ascii"),
            FIXTURE_TABLE: subprocess.check_output([*get_table, "--raw"]),
            GLOBAL_CATALOG: subprocess.check_output([*catalog_command, "--raw"]),
            SPELL_TABLE: subprocess.check_output([*spell_command, "--raw"]),
        },
        module_before=before,
        documents={FIXTURE_ARE: are, FIXTURE_GIT: git, FIXTURE_DLG: dlg},
        table=rows,
        global_catalog=globals_after,
        spells=spells_after,
        spell_source=spells["path"],
        tlk=expected_tlk,
    )


def verify_structured(kq: Path, game: Path, work: Path, patch: StructuredPatch) -> dict[str, str]:
    path = game / patch.module_path
    after = work / "after-fixture-module"
    unpack_module(kq, path, after)
    for name, expected in patch.documents.items():
        if area_document(kq, after / name) != expected:
            raise ValueError(f"unexpected installed fields in {name}")
    if (after / FIXTURE_SCRIPT).read_bytes() != patch.members[FIXTURE_SCRIPT]:
        raise ValueError("fixture script replacement did not land in the module")
    if game_manifest(after) != {
        **patch.module_before,
        **{name: digest(after / name) for name in (*patch.documents, FIXTURE_SCRIPT)},
    }:
        raise ValueError("unexpected member changes in the fixture module")
    tlk = game / "dialog.tlk"
    if normalize_empty_tlk_offsets(tlk.read_bytes()) != patch.tlk:
        raise ValueError("unexpected changes to existing talk-table records or the appended text")
    table = json.loads(subprocess.check_output(
        [kq, "--no-cache", "--install", game, "cat", FIXTURE_TABLE], text=True
    ))
    table_path = "override/" + FIXTURE_TABLE
    if table["path"] != table_path or table["content"] != patch.table:
        raise ValueError("fixture table did not receive the appended string reference")
    catalog = json.loads(subprocess.check_output(
        [kq, "--no-cache", "--install", game, "cat", GLOBAL_CATALOG], text=True
    ))
    catalog_path = "override/" + GLOBAL_CATALOG
    if catalog["path"] != catalog_path or catalog["content"] != patch.global_catalog:
        raise ValueError("expected one new global after the unchanged projected catalog rows")
    spells = json.loads(subprocess.check_output(
        [kq, "--no-cache", "--install", game, "cat", SPELL_TABLE], text=True
    ))
    spells_path = "override/" + SPELL_TABLE
    if spells["path"] != spells_path or spells["content"] != patch.spells:
        raise ValueError("expected only the last projected spell row's label to change")
    compiled = json.loads(subprocess.check_output(
        [kq, "--no-cache", "--install", game, "cat", "--disasm", COMPILED_SCRIPT], text=True
    ))
    compiled_path = "override/" + COMPILED_SCRIPT
    instructions = compiled["content"]["instructions"]
    actions = [(op["routine"], op["argc"]) for op in instructions if op["op"] == "ACTION"]
    text = [op["args"] for op in instructions if op["op"] == "CONSTS"]
    if (compiled["path"] != compiled_path
            or [op["op"] for op in instructions] != ["JSR", "RETN", "CONSTS", "ACTION", "RETN"]
            or instructions[0]["args"] != [{"jump": instructions[2]["offset"]}]
            or actions != [(1, 1)] or text != [[COMPILED_TEXT]]):
        raise ValueError("compiled fixture does not call PrintString with the authored message")
    return {
        patch.module_path: digest(path),
        table_path: digest(game / table_path),
        catalog_path: digest(game / catalog_path),
        spells_path: digest(game / spells_path),
        "dialog.tlk": digest(tlk),
        compiled_path: digest(game / compiled_path),
    }


def digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def save_json(path: Path, value: object) -> None:
    path.write_text(
        json.dumps(value, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )


def game_manifest(game: Path) -> dict[str, str]:
    return {
        path.relative_to(game).as_posix(): digest(path)
        for path in game.rglob("*")
        if path.is_file()
    }


def expected_inventory_with_authored_base(layout: dict, authored: dict) -> dict:
    """Add an independently captured original scenario to the verification inputs."""
    original_files = authored.get("paths")
    if not isinstance(original_files, list) or not all(isinstance(path, str) for path in original_files):
        raise ValueError("Authored inventory paths must be a list of strings")
    files = [*layout["files"], *original_files]
    if len({path.casefold() for path in files}) != len(files):
        raise ValueError("Authored inventory has conflicting file paths")
    expected = {"files": files}
    for field in ("bif_members", "capsule_members", "resource_cardinalities"):
        additions = authored.get(field)
        existing = layout.get(field, {} if field != "resource_cardinalities" else None)
        if not isinstance(additions, dict) or not isinstance(existing, dict):
            raise ValueError(f"Expected authored and projected {field} objects")
        records = {**existing, **additions}
        if len({path.casefold() for path in records}) != len(existing) + len(additions):
            raise ValueError(f"Authored inventory has conflicting {field} paths")
        expected[field] = records

    # The authored Study module references the index of camera table row label 1.
    labels = layout.get("bif_table_shapes", {}).get("camerastyle.2da", {}).get("row_labels", [])
    camera_index = labels.index("1") if "1" in labels else len(labels)
    for path, shape in authored["resource_cardinalities"].items():
        if path.casefold() == f"{MODULE}/{AREA}":
            fields = shape.get("gff_fields", {})
            if fields.get("/Root/CameraStyle", {}).get("type") != "Int":
                raise ValueError("Authored Study area inventory must define an Int CameraStyle")
            expected["resource_cardinalities"][path] = {
                **shape,
                "gff_fields": {**fields, "/Root/CameraStyle": {"type": "Int", "value": camera_index}},
            }
    return expected


def verify_projected_inventory(
    kq: Path, game: Path, layout: dict, manifest: dict[str, str], *, exact_path_case: bool = False,
    fixture_resource_paths: frozenset[str] = frozenset(), exact_inventory: bool = False,
) -> str:
    present = {path.casefold() for path in manifest}
    missing_files = {path.casefold() for path in layout["files"]} - present
    missing_data = sorted(path for path in missing_files if Path(path).suffix not in RETAIL_BINARY_EXTENSIONS)
    if missing_data:
        raise ValueError(f"Projected game data files are missing: {missing_data[:5]}")
    if exact_inventory:
        expected_data = {
            path for path in layout["files"] if Path(path).suffix.casefold() not in RETAIL_BINARY_EXTENSIONS
        }
        expected_files = expected_data if exact_path_case else {path.casefold() for path in expected_data}
        actual_files = set(manifest) if exact_path_case else present
        if len(present) != len(manifest):
            raise ValueError("Projected installation has duplicate case-insensitive file paths")
        extra_files = sorted(actual_files - expected_files)
        if extra_files:
            raise ValueError(f"Projected installation has unexpected files: {extra_files[:5]}")
    if exact_path_case:
        wrong_case = sorted(
            path for path in layout["files"] if path not in manifest and path.casefold() in present
        )
        if wrong_case:
            raise ValueError(f"Projected game paths have incorrect case: {wrong_case[:5]}")

    archive_fields = ("bif_members", "capsule_members")

    def archive_paths(inventory: dict) -> set[tuple[str, str]]:
        return {
            (field, path.casefold())
            for field in archive_fields
            for path in inventory.get(field, {})
        }

    projected_archives = archive_paths(layout)

    def entries(inventory: dict) -> Counter[tuple[str, str]]:
        return Counter(
            (path.casefold(), name.casefold() if field == "bif_members" else name)
            for field in archive_fields
            for path, members in inventory.get(field, {}).items()
            if (field, path.casefold()) in projected_archives
            for name in members
        )

    expected = entries(layout)
    exported = subprocess.run(
        [kq, "install-layout", "--no-cache", "--install", game], stdout=subprocess.PIPE,
    )
    if exported.returncode:
        raise ValueError("kq could not export the generated archive inventory")
    inventory = json.loads(exported.stdout)
    indexed_archives = archive_paths(inventory)
    missing_archives = projected_archives - indexed_archives
    if missing_archives:
        raise ValueError(f"Projected archive directories are missing: {sorted(missing_archives)[:5]}")
    if exact_inventory:
        extra_archives = indexed_archives - projected_archives
        if extra_archives:
            raise ValueError(f"Projected installation has unexpected archives: {sorted(extra_archives)[:5]}")
        if len(indexed_archives) != sum(len(inventory.get(field, {})) for field in archive_fields):
            raise ValueError("Projected installation has duplicate case-insensitive archive paths")
    observed = entries(inventory)
    if observed != expected:
        raise ValueError(f"Projected archive inventory differs. "
                         f"Missing: {sorted((expected - observed).items())[:5]}; "
                         f"extra: {sorted((observed - expected).items())[:5]}")
    expected_cardinalities = layout.get("resource_cardinalities")
    if exact_inventory and not isinstance(expected_cardinalities, dict):
        raise ValueError("Exact projected inventory requires expected resource cardinalities")
    fixture_cardinalities = {}
    if expected_cardinalities is not None:
        if not isinstance(expected_cardinalities, dict):
            raise ValueError("Projected resource cardinalities must be an object")
        observed_cardinalities = inventory.get("resource_cardinalities")
        if not isinstance(observed_cardinalities, dict):
            raise ValueError("kq did not export projected resource cardinalities")
        expected_paths = set(expected_cardinalities)
        observed_paths = set(observed_cardinalities)
        missing_paths = sorted(expected_paths - observed_paths)
        # A named fixture path still has to match exactly when it is also stock.
        fixture_paths = (observed_paths - expected_paths) & fixture_resource_paths if not exact_inventory else set()
        extra_paths = sorted(observed_paths - expected_paths - fixture_paths)
        fixture_cardinalities = {path: observed_cardinalities[path] for path in sorted(fixture_paths)}
        changed_paths = sorted(
            path for path in expected_paths & observed_paths
            if observed_cardinalities[path] != expected_cardinalities[path]
        )
        if missing_paths or extra_paths or changed_paths:
            raise ValueError(
                "Projected resource cardinalities differ. "
                f"Missing: {missing_paths[:5]}; extra: {extra_paths[:5]}; "
                f"changed: {changed_paths[:5]}"
            )
    evidence = {
        "archive_directories": sorted(projected_archives),
        "archive_members": sorted(observed.elements()),
        "missing_retail_binaries": sorted(missing_files),
    }
    if expected_cardinalities is not None:
        evidence["resource_cardinalities"] = expected_cardinalities
        if fixture_cardinalities:
            evidence["fixture_resource_cardinalities"] = fixture_cardinalities
    if exact_inventory:
        evidence["exact_inventory"] = True
    if exact_path_case:
        evidence["exact_projected_paths"] = sorted(path for path in layout["files"] if path in manifest)
    return hashlib.sha256(json.dumps(evidence, separators=(",", ":")).encode("utf-8")).hexdigest()


def make_mod(
    work: Path, original_area: bytes, structured: StructuredPatch | None, audio: bytes | None,
    *, study_module: str = MODULE, audio_path: str = FIXTURE_AUDIO.as_posix(),
) -> tuple[Path, Path]:
    mods = work / "mods"
    mods.mkdir()
    archive = mods / (ARCHIVE + ".zip")
    sections = STRUCTURED_SECTIONS.copy() if structured else dict.fromkeys(STRUCTURED_SECTIONS, "")
    sections["study_module"] = study_module.replace("/", "\\")
    if structured:
        fixture_module = structured.module_path.replace("/", "\\")
        sections["install"] = sections["install"].format(fixture_module=fixture_module)
        sections["sections"] = sections["sections"].format(fixture_module=fixture_module)
        sections["sections"] += f"""[{SPELL_TABLE}]
ChangeRow0=fixture_spell_label

[fixture_spell_label]
RowLabel={structured.spells[-1]["_row"]}
label={SPELL_LABEL}

"""
    members = {
        "tslpatchdata/changes.ini": CHANGES.format_map(sections).encode("ascii"),
        "tslpatchdata/" + AREA: original_area,
        **{"notices/" + name: data for _, name, data in NOTICES},
        **({"tslpatchdata/" + name: data for name, data in structured.members.items()} if structured else {}),
    }
    cleanup_directory = f"<<gameDirectory>>/{CLEANUP_DIRECTORY}"
    cleanup_instructions = [
        {
            "Action": "Rename",
            "Source": [f"{cleanup_directory}/rename-source.txt"],
            "Destination": "renamed.txt",
        },
        {
            "Action": "Delete",
            "Source": [f"{cleanup_directory}/delete-source.txt"],
            "Overwrite": True,
        },
        {
            "Action": "DelDuplicate",
            "Destination": cleanup_directory,
            "Arguments": ".tpc",
        },
    ] if structured else []
    audio_instructions = []
    if audio is not None:
        members[FIXTURE_AUDIO_MEMBER.as_posix()] = audio
        audio_instructions = [
            {
                "Action": "ExtractTo",
                "Source": [f"<<modDirectory>>/{archive.name}"],
                "Destination": f"<<modDirectory>>/{REVIEWED_SLOT}",
            },
            {
                "Action": "CopyFile",
                "Source": [f"<<modDirectory>>/{REVIEWED_SLOT}/{FIXTURE_AUDIO_MEMBER.as_posix()}"],
                "Destination": f"<<gameDirectory>>/{audio_path}",
                "Overwrite": True,
            },
        ]
    # Fix ZIP timestamps and permissions so the same source produces the same archive.
    with zipfile.ZipFile(archive, "x") as bundle:
        for name, data in members.items():
            entry = zipfile.ZipInfo(name)
            entry.create_system = 3
            entry.external_attr = 0o100644 << 16
            bundle.writestr(entry, data)

    loose = mods / LOOSE_NAME
    loose.write_bytes(LOOSE_BYTES)
    guide = work / "guide.json"
    save_json(
        guide,
        {
            "thisMod": [
                {
                    "Guid": COMPONENT_GUID,
                    "Name": "Sky Study fixture guide" if structured else "Sky Study camera and area",
                    "IsSelected": True,
                    "ResourceRegistry": {
                        f"https://example.invalid/{LOOSE_NAME}": {
                            "Files": {LOOSE_NAME: True},
                            "ContentHashSHA256": digest(loose),
                        }
                    },
                    "Instructions": [
                        {
                            "Action": "Extract",
                            "Source": ["<<modDirectory>>/" + archive.name],
                        },
                        *(
                            {
                                "Action": action,
                                "Source": [f"<<modDirectory>>/{ARCHIVE}/notices/{name}"],
                                "Destination": "<<gameDirectory>>/override",
                            }
                            for action, name, _ in NOTICES
                        ),
                        *audio_instructions,
                        *cleanup_instructions,
                        {
                            "Action": "Copy",
                            "Source": [f"<<modDirectory>>/{LOOSE_NAME}"],
                            "Destination": "<<gameDirectory>>/override",
                        },
                        {
                            "Action": "Patcher",
                            "Source": ["<<modDirectory>>/" + ARCHIVE],
                            "Destination": "<<gameDirectory>>",
                        },
                    ],
                }
            ]
        },
    )
    return guide, archive


def camera_table(kq: Path, game: Path) -> list[dict]:
    result = subprocess.check_output(
        [kq, "--no-cache", "--install", game, "cat", TABLE], text=True
    )
    resource = json.loads(result)
    if resource["path"].casefold() != "override/" + TABLE:
        raise ValueError("kq did not load the generated camera table from Override")
    return resource["content"]



def unpack_module(kq: Path, module: Path, output: Path) -> None:
    subprocess.run(
        [kq, "unpack", module, "-o", output], check=True, capture_output=True
    )


def area_document(kq: Path, path: Path) -> dict:
    return json.loads(
        subprocess.check_output([kq, "--no-cache", "export", path], text=True)
    )


def module_content_hash(module: Path) -> str:
    data = module.read_bytes()
    if len(data) < 160 or not data.startswith(b"MOD V1.0"):
        raise ValueError("expected the patched Odyssey MOD V1.0 capsule")
    # Build year and day are the only backend-specific bytes in this fixture.
    return hashlib.sha256(data[:32] + bytes(8) + data[40:]).hexdigest()


def run_logged(command: list, log: Path) -> str:
    with log.open("x", encoding="utf-8") as stream:
        result = subprocess.run(
            command, stdout=stream, stderr=subprocess.STDOUT, check=False
        )
    transcript = log.read_text(encoding="utf-8", errors="replace")
    if result.returncode:
        raise RuntimeError(
            f"{Path(command[0]).name} exited {result.returncode}\n{transcript[-3500:]}"
        )
    return transcript


def install_cli(args, work, game, guide, archive, log):
    (work / "settings").mkdir(mode=0o700)
    (work / "scratch").mkdir(mode=0o700)
    command = [
        args.modsync,
        "install",
        "--input",
        guide,
        "--game-dir",
        game,
        "--source-dir",
        archive.parent,
        "--settings-dir",
        work / "settings",
        "--scratch-dir",
        work / "scratch",
        "--component-checkpoints",
        "--patcher-engine",
        args.patcher_engine,
        "--non-interactive",
    ]
    if args.patcher is not None:
        command += ["--patcher", args.patcher, "--allow-processes"]
    return run_logged(command, log)


def install_gui(args, work, game, guide, archive, log):
    toml_guide = work / "guide.toml"
    run_logged([args.modsync, "convert", guide, toml_guide], work / "convert.log")
    report = work / "gui-report.json"
    timeout = args.desktop_timeout_seconds
    if timeout is None:
        timeout = 420 if args.structured_fixture else 180
    backend = ["--patcher-engine", args.patcher_engine]
    if args.patcher is not None:
        backend += ["--patcher", args.patcher]
    run_logged(
        [
            sys.executable,
            Path(__file__).with_name("gui_rust.py"),
            "--binary",
            args.modsync,
            "--input",
            toml_guide,
            "--game-dir",
            game,
            "--archives",
            archive.parent,
            "--work-dir",
            work / "gui",
            "--report",
            report,
            "--complete-guide",
            "--timeout",
            str(timeout),
            *backend,
        ],
        log,
    )
    result = json.loads(report.read_text(encoding="utf-8"))
    if (
        result["status"] != "installed"
        or not result["ui_completed"]
        or not result["complete_guide"]
    ):
        raise ValueError(f"desktop guide did not finish. See {report}")
    desktop = Path(result["evidence_directory"]) / "desktop.log"
    return desktop, result["receipt_sha256"]


def install(args: argparse.Namespace) -> None:
    work = args.work_dir.resolve()
    work.mkdir(mode=0o700, parents=True, exist_ok=False)
    game = work / "game"
    command = [args.kq, "init-game", "--game", args.game, "--output", game]
    layout_sha256 = None
    structured_layout = None
    expected_inventory = None
    authored_inventory_sha256 = None
    if args.layout is not None:
        layout = work / "fixture-layout.json"
        if args.structured_fixture:
            source = json.loads(args.layout.read_text(encoding="utf-8"))
            overlay_fixture(source, args.game)
            save_json(layout, source)
            structured_layout = source
            expected_inventory = source
            if args.authored_inventory is not None:
                authored_bytes = args.authored_inventory.read_bytes()
                authored = json.loads(authored_bytes).get("editions", {}).get(args.game)
                if not isinstance(authored, dict):
                    raise ValueError(f"Authored inventory is missing edition {args.game}")
                expected_inventory = expected_inventory_with_authored_base(source, authored)
                fixture = fixture_layout_path(FIXTURE_MODULE, source["files"])
                fixture_gff = {f"{fixture}/{member}" for member in FIXTURE_GFF_MEMBERS}
                omitted_fixture_gff = fixture_gff - expected_inventory["resource_cardinalities"].keys()
                if omitted_fixture_gff:
                    raise ValueError(f"Exact inventory is missing structured fixture shapes: {sorted(omitted_fixture_gff)}")
                authored_inventory_sha256 = hashlib.sha256(authored_bytes).hexdigest()
        else:
            layout.write_bytes(args.layout.read_bytes())
        layout_sha256 = digest(layout)
        command += ["--layout", layout]
    generated = json.loads(subprocess.check_output(command, text=True))
    if (
        generated["game"] != args.game
        or generated["entry_module"] != "study"
        or generated["dry_run"]
    ):
        raise ValueError("kq did not create the requested Sky Study root")
    if args.layout is not None and not isinstance(generated.get("retail_layout"), dict):
        raise ValueError("kq did not report the requested fixture layout")
    manifest = game_manifest(game)
    fixture_resource_paths = frozenset()
    if not args.exact_inventory and structured_layout is not None and "resource_cardinalities" in structured_layout:
        study = generated_fixture_path(MODULE, manifest)
        fixture = generated_fixture_path(FIXTURE_MODULE, manifest)
        gui_suffix = "_p" if args.game == "k2" else ""
        fixture_resource_paths = frozenset([
            *(f"{study}/{member}" for member in (AREA, "atrium.git", "module.ifo", "study_gate.utt")),
            *(f"override/{panel}{gui_suffix}.gui" for panel in ("barkbubble", "dialog", "mipc28x6")),
            *(f"{fixture}/{member}" for member in FIXTURE_GFF_MEMBERS),
        ])
    inventory_sha256 = (
        verify_projected_inventory(
            args.kq, game, expected_inventory, manifest, exact_path_case=args.exact_layout_case,
            fixture_resource_paths=fixture_resource_paths, exact_inventory=args.exact_inventory,
        )
        if expected_inventory is not None else None
    )
    cleanup_baseline = {}
    if structured_layout is not None:
        if any(path.casefold().startswith(CLEANUP_DIRECTORY + "/") for path in manifest):
            raise ValueError("generated files collide with the fixture cleanup directory")
        # Desktop validation requires the DelDuplicate destination to exist before installation.
        (game / CLEANUP_DIRECTORY).mkdir()
        for name, data in CLEANUP_INPUTS.items():
            relative = f"{CLEANUP_DIRECTORY}/{name}"
            path = game / relative
            path.parent.mkdir(exist_ok=True)
            path.write_bytes(data)
            cleanup_baseline[relative] = digest(path)
    save_json(work / "baseline-manifest.json", {**manifest, **cleanup_baseline})

    before = camera_table(args.kq, game)
    target = next((row for row in before if row["_row"] == "1"), None)
    if target is None or target["distance"] != "5" or target["name"] != "Default":
        raise ValueError("expected original Sky Study camera row 1 with distance 5")
    table = game / "override" / TABLE
    before_hash = manifest["override/" + TABLE]
    expected = [dict(row, distance="7") if row is target else row for row in before]
    study_module = generated_fixture_path(MODULE, manifest)
    module = game / study_module
    before_module = work / "before-module"
    unpack_module(args.kq, module, before_module)
    expected_area = area_document(args.kq, before_module / AREA)
    comments = [field for field in expected_area["fields"] if field["label"] == "Comments"]
    if comments != [{"label": "Comments", "type": "ExoString", "value": ""}]:
        raise ValueError("expected an empty Comments field in the original area")
    comments[0]["value"] = AREA_COMMENT
    structured = (
        prepare_structured(
            args.kq, work, game, before_module, structured_layout,
            generated_fixture_path(FIXTURE_MODULE, manifest),
        )
        if structured_layout is not None else None
    )
    audio = None
    audio_path = FIXTURE_AUDIO.as_posix()
    if structured is not None:
        audio_path = generated_fixture_path(audio_path, manifest)
        audio = (Path(__file__).parent / "fixtures" / "ci" / "original-replacement-tone.mp3").read_bytes()
        original_audio = (game / audio_path).read_bytes()
        if len(original_audio) < 2 or original_audio[0] != 0xFF or original_audio[1] & 0xE0 != 0xE0:
            raise ValueError("expected a raw MPEG frame at the generated audio path")
        if original_audio == audio:
            raise ValueError("expected the replacement audio to differ from the fixture baseline")
    guide, archive = make_mod(
        work, (before_module / AREA).read_bytes(), structured, audio,
        study_module=study_module, audio_path=audio_path,
    )
    log = work / "install.log"
    desktop_receipt = None
    if args.mode == "gui":
        log, desktop_receipt = install_gui(args, work, game, guide, archive, log)
        transcript = log.read_text(encoding="utf-8", errors="replace")
    else:
        transcript = install_cli(args, work, game, guide, archive, log)
    if "Patcher install log " not in transcript:
        raise ValueError(f"no completed Patcher instruction in {log}")
    operation_count = 11 if structured else 2
    if args.patcher_engine == "ody-patcher":
        completion = (
            f"Built-in OdyPatcher: {operation_count} configured, {operation_count} completed, "
            "0 skipped, 0 failed; 0 warnings, 0 errors"
        )
    else:
        completion = (
            f"[Result] action=install status=success exit_code=0 configured={operation_count} "
            f"completed={operation_count} skipped=0 failed=0 warnings=0 errors=0"
        )
    if completion not in transcript:
        raise ValueError(f"unexpected patcher execution in {log}")
    after_hash = digest(table)
    if before_hash == after_hash or camera_table(args.kq, game) != expected:
        raise ValueError(
            "expected only the original camera distance to change from 5 to 7"
        )
    after_module = work / "after-module"
    unpack_module(args.kq, module, after_module)
    installed_area = after_module / AREA
    if area_document(args.kq, installed_area) != expected_area:
        raise ValueError("expected only the original area's Comments field to change")
    if game_manifest(after_module) != {
        **game_manifest(before_module),
        AREA: digest(installed_area),
    }:
        raise ValueError("unexpected module member changes outside the patched area")
    for action, name, data in NOTICES:
        extracted = archive.parent / ARCHIVE / "notices" / name
        if (game / "override" / name).read_bytes() != data:
            raise ValueError(f"{action} installed unexpected bytes for {name}")
        if extracted.is_file() != (action == "Copy"):
            raise ValueError(f"{action} left unexpected source state for {name}")
    if any(path.read_bytes() != LOOSE_BYTES for path in (
            archive.parent / LOOSE_NAME, game / "override" / LOOSE_NAME)):
        raise ValueError("copy of the pinned top-level loose file changed its contents")
    fixture_files = verify_structured(args.kq, game, work, structured) if structured else {}
    if audio is not None:
        extracted_audio = archive.parent / REVIEWED_SLOT / FIXTURE_AUDIO_MEMBER
        if extracted_audio.read_bytes() != audio:
            raise ValueError("expected ExtractTo and CopyFile to preserve the replacement in the owned slot")
        if (game / audio_path).read_bytes() != audio:
            raise ValueError("expected installed audio to match the original replacement byte for byte")
        fixture_files[audio_path] = hashlib.sha256(audio).hexdigest()

    installed = game_manifest(game)
    expected_files = {
        **manifest,
        "override/" + TABLE: after_hash,
        study_module: digest(module),
        "override/" + LOOSE_NAME: hashlib.sha256(LOOSE_BYTES).hexdigest(),
        **fixture_files,
        **{"override/" + name: hashlib.sha256(data).hexdigest() for _, name, data in NOTICES},
        **({
            f"{CLEANUP_DIRECTORY}/{name}": cleanup_baseline[f"{CLEANUP_DIRECTORY}/{source}"]
            for name, source in CLEANUP_OUTPUTS.items()
        } if structured else {}),
    }
    if installed != expected_files:
        raise ValueError("unexpected game tree changes outside the declared fixture targets")
    save_json(work / "installed-manifest.json", installed)
    comparison = {**installed, study_module: module_content_hash(module)}
    if structured:
        comparison[structured.module_path] = module_content_hash(game / structured.module_path)
    save_json(work / "comparison-manifest.json", comparison)
    receipt = {
        "schema_version": 9 if structured else 4,
        "mode": args.mode,
        "game": args.game,
        "patcher_engine": args.patcher_engine,
        "status": "installed",
        "guide_sha256": digest(guide),
        "archive_sha256": digest(archive),
        "loose_source_sha256": digest(archive.parent / LOOSE_NAME),
        "kq_sha256": digest(args.kq),
        "modsync_sha256": digest(args.modsync),
        "baseline_manifest_sha256": digest(work / "baseline-manifest.json"),
        "installed_manifest_sha256": digest(work / "installed-manifest.json"),
        "installed_comparison_sha256": digest(work / "comparison-manifest.json"),
        "area_comments": AREA_COMMENT,
        "install_log_sha256": digest(log),
        "backend_completion": completion,
        "resource": "override/" + TABLE,
        "row_label": "1",
        "column": "distance",
        "before": "5",
        "after": "7",
        "before_sha256": before_hash,
        "after_sha256": after_hash,
    }
    if structured:
        receipt["compiled_script_sha256"] = fixture_files["override/" + COMPILED_SCRIPT]
    if structured:
        receipt["spell_table_sha256"] = fixture_files["override/" + SPELL_TABLE]
        receipt["spell_source"] = structured.spell_source
        receipt["spell_row_label"] = structured.spells[-1]["_row"]
        receipt["audio_before_sha256"] = manifest[audio_path]
        receipt["audio_after_sha256"] = fixture_files[audio_path]

    if inventory_sha256 is not None:
        receipt["projected_inventory_sha256"] = inventory_sha256
    if authored_inventory_sha256 is not None:
        receipt["authored_inventory_sha256"] = authored_inventory_sha256
    if desktop_receipt is not None:
        receipt["desktop_completion_receipt_sha256"] = desktop_receipt
    if layout_sha256 is not None:
        receipt["layout_sha256"] = layout_sha256
    save_json(work / "receipt.json", receipt)
    print(json.dumps(receipt, sort_keys=True))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--kq", required=True, type=Path)
    parser.add_argument("--modsync", required=True, type=Path)
    parser.add_argument("--game", required=True, choices=("k1", "k2"))
    parser.add_argument("--mode", choices=("cli", "gui"), default="cli")
    parser.add_argument("--work-dir", required=True, type=Path)
    parser.add_argument(
        "--desktop-timeout-seconds", type=int, help="Override the full-stock desktop deadline"
    )
    parser.add_argument("--layout", type=Path, help="projected kq fixture inventory JSON")
    parser.add_argument("--structured-fixture", action="store_true", help="add indexed patch targets to the layout")
    parser.add_argument("--exact-inventory", action="store_true", help="require the complete projected inventory")
    parser.add_argument("--authored-inventory", type=Path, help="independent inventory of the original scenario")
    parser.add_argument("--exact-layout-case", action="store_true", help="require the physical spelling of listed paths")
    parser.add_argument(
        "--patcher-engine", required=True, choices=("ody-patcher", "holo-patcher")
    )
    parser.add_argument("--patcher", type=Path, help="pinned HoloPatcher resources")
    args = parser.parse_args()
    if args.desktop_timeout_seconds is not None and (
        args.mode != "gui" or not args.exact_inventory or not 0 < args.desktop_timeout_seconds < 604800
    ):
        parser.error("--desktop-timeout-seconds requires exact desktop inventory and a positive duration under one week")
    if args.structured_fixture and args.layout is None:
        parser.error("--structured-fixture requires --layout")
    if args.exact_inventory and not args.structured_fixture:
        parser.error("--exact-inventory requires --structured-fixture")
    if args.exact_inventory != (args.authored_inventory is not None):
        parser.error("--exact-inventory and --authored-inventory must be used together")
    if args.exact_layout_case and not args.structured_fixture:
        parser.error("--exact-layout-case requires --structured-fixture")
    if (args.patcher is not None) != (args.patcher_engine == "holo-patcher"):
        parser.error("--patcher must be supplied exactly for the holo-patcher backend")
    args.kq = args.kq.resolve(strict=True)
    args.modsync = args.modsync.resolve(strict=True)
    if args.layout is not None:
        args.layout = args.layout.resolve(strict=True)
    if args.authored_inventory is not None:
        args.authored_inventory = args.authored_inventory.resolve(strict=True)
    if args.patcher is not None:
        args.patcher = args.patcher.resolve(strict=True)
    install(args)


if __name__ == "__main__":
    main()
