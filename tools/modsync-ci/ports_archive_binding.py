"""Archive binding, source-program resolution, and archive aliasing for ModSync CI."""

from cache import link_key
import fullrun_guide_choices
import hashlib
import json
import k1_widescreen_inputs
import os
from pathlib import Path
import re
import stat
import sys
import tomllib
from urllib.parse import unquote, urlsplit
import uuid


class Blocked(Exception):
    pass


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


ANSI_ESCAPE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")

LANE_SKIPS_PATH = Path(__file__).with_name("archive_selections.json")
LANE_SKIP_GAMES = ("k1", "k2")


def canonical_guid(value):
    """True when value is a lowercase hyphenated GUID, the form the reports and --deselect use."""
    try:
        return isinstance(value, str) and str(uuid.UUID(value)) == value
    except ValueError:
        return False


def guid(value):
    if not isinstance(value, str):
        raise Blocked("review_manifest_guid_invalid")
    return str(uuid.UUID(value))


BIND_STAGE = "bind_archives"
BIND_GENERATE_STAGE = "bind_generate_local"
BIND_GENERATOR = "resolved-filenames"
MOVIE_BIND_GENERATOR = "resolved-movie-archives"
VENDOR_BIND_GENERATOR = "resolved-vendor-installer"
MANUAL_BIND_GENERATOR = "reviewed-manual-file-effects"
MANUAL_PATCHER_GENERATOR = "reviewed-manual-native-patcher"
MANUAL_BOOK_SHA256 = "f85240122267d088f7b52c1746c2edb2fdb8795846889f4158dcf59b4fd91d60"
MANUAL_BOOKS = {
    "k1": [("reviewed_manual_k1.json", "38a1231f12632d0765b9741343db92ee5858f27405ab2bdb8667119ad71e8d6b", 66),
           ("reviewed_manual_raw_inputs_k1.json", "f3dadc5ad04f7c501753ca38bf50492e067c54b8ed1df401910780d3ca836d93", 2),
           ("reviewed_manual_community_patch_k1.json", "923c0a5ebe52615247717bd3bab6ce48bad98cc664825a840465025b2b7e1fbc", 1)],
    "k2": [("reviewed_manual_k2.json", MANUAL_BOOK_SHA256, 57),
           ("reviewed_manual_single_ini_k2.json", "2eee9ca0321722919306743903b18a872c1be1954c547963b3a737a270679fbe", 4),
           ("reviewed_manual_baodur_k2.json", "f71e9fbf5c3e0bcf300d604c453b44fcdb9f98c8ff82c6f5f568a06a07fad577", 1),
           ("reviewed_manual_log_delete_k2.json", "b4850e572859cf4c22616be584a0ca02411fb2ddcd3ae4f23fcb05d7a97af13a", 2),
           ("reviewed_manual_installer_choice_k2.json", "e50408f7108f9c0a6b1829d9cfa70b1004721de6f9162437271aa46e59df9b9b", 2),
           ("reviewed_manual_community_patch_k2.json", "c8f3877165f3da1adc8d5d76cc86ef8e803cc5d2a012aa22ef1f1fb25723db74", 1)],
}
BIND_SUFFIXES = (".zip", ".7z", ".rar")
BIND_UNSAFE_NAME = re.compile(r"[/\\*?\[\]\x00-\x1f\x7f]")
INTERRUPTED = "command_interrupted_or_timed_out"


def canonical_link(url):
    """Guide link as cache.py keys it (cache.link_key): query, fragment and userinfo dropped, host lowercased;
    a mega link identified only by its fragment keeps a digest of it."""
    return link_key(url)


def mapped_archives(path):
    """archive_map.json as {canonical link: file name}; a link with several or conflicting files maps to None."""
    mapping = {}
    for link, value in json.loads(path.read_text(encoding="utf-8")).items():
        if isinstance(value, list):
            value = value[0] if len(value) == 1 else None
        name = value if isinstance(value, str) else None
        key = canonical_link(link)
        mapping[key] = name if mapping.get(key, name) == name else None
    return mapping


def components_of(path):
    document = tomllib.loads(path.read_text(encoding="utf-8"))
    return [component for component in document.get("thisMod", document.get("Components", []))
            if isinstance(component, dict)]


def component_archive(component, mapping):
    """The one archive file all of a component's links map to; None if unmapped, partly mapped or several."""
    registry = component.get("ResourceRegistry")
    names = set()
    for link in registry if isinstance(registry, dict) else ():
        names.add(mapping.get(canonical_link(link)))
    return names.pop() if len(names) == 1 and None not in names else None


def alias_key(text):
    """A heading or name as alias rules compare it: whitespace collapsed, case-insensitive; None if blank."""
    folded = " ".join(text.split()).casefold() if isinstance(text, str) else ""
    return folded or None


def component_alias_keys(component):
    """The normalized guide heading and component Name of a converted component, each once.

    The Rust converter writes `Heading` only when the guide `###` heading differs from the Name
    field, so a component can be known by either one; a reviewed rule may be keyed by both.
    """
    keys = []
    for field in ("Heading", "Name"):
        key = alias_key(component.get(field))
        if key is not None and key not in keys:
            keys.append(key)
    return keys


def declared_archive(component, counts, rules, archives):
    """The one file of the reviewed `archive_aliases` rule for this component, else None.

    The Rust converter derives GUIDs differently from the TypeScript one, so the rule (keyed by
    the TypeScript GUID) is found by the component's guide heading or its Name field, normalized,
    and exactly one rule must match. Each of the component's keys that a rule names must identify
    exactly one component (`counts`). Only a single-file rule for a component without
    instructions applies, so the binding keeps its sha256/size check; the file must be a restored
    archive.
    """
    matched = {}
    for key in component_alias_keys(component):
        for rule in rules.get(key, ()):
            matched[rule["guid"]] = rule
            if counts.get(key) != 1:
                return None
    if len(matched) != 1:
        return None
    rule = next(iter(matched.values()))
    if (component.get("Instructions") or len(rule["files"]) != 1
            or alias_file_problem(archives, rule["files"][0])):
        return None
    return rule["files"][0]


def load_reviewed_manual_recipes(source, game="k2"):
    if game not in MANUAL_BOOKS:
        raise Blocked("reviewed_manual_databook_game_unknown")
    recipes = {}
    for filename, checksum, count in MANUAL_BOOKS[game]:
        path = source / "src/archive_generation" / filename
        if path.is_symlink() or not path.is_file() or path.stat().st_size > 16 * 1024 * 1024:
            raise Blocked("reviewed_manual_databook_missing_or_unsafe")
        if digest(path) != checksum:
            raise Blocked("reviewed_manual_databook_identity_changed")
        book = json.loads(path.read_text(encoding="utf-8"))
        if book.get("schema") != 1 or len(book.get("recipes", [])) != count:
            raise Blocked("reviewed_manual_databook_scope_changed")
        for recipe in book["recipes"]:
            if recipe["component_guid"] in recipes:
                raise Blocked("reviewed_manual_databook_duplicate_component")
            recipes[recipe["component_guid"]] = recipe
    return recipes


def mapped_archive_groups(path):
    groups = {}
    for link, value in json.loads(path.read_text(encoding="utf-8")).items():
        names = [value] if isinstance(value, str) else value
        names = tuple(names) if isinstance(names, list) and all(
            isinstance(name, str) and name for name in names) else ()
        key = canonical_link(link)
        groups[key] = names if groups.get(key, names) == names else ()
    return groups


def load_source_plan_archive_pins(source, game):
    """Transport exact admitted filenames; native derivation remains the authority."""
    if game not in ("k1", "k2"):
        return {}
    authority_path = source / "src/archive_generation/source_plan_patcher_authority.json"
    if (authority_path.is_symlink() or not authority_path.is_file()
            or authority_path.stat().st_size > 256 * 1024
            or digest(authority_path) != "88aac6db9661452a9a64e230ec4e795131117dd9a3d246262323214e2fa26700"):
        raise Blocked("source_plan_archive_mapping_identity_changed")
    authority = json.loads(authority_path.read_text(encoding="utf-8"))
    rows = authority.get("rows", [])
    if len(rows) != 46 or sum(row.get("disposition") == "admitted" for row in rows) != 40:
        raise Blocked("source_plan_archive_mapping_scope_changed")
    expected = authority["sources"][game]
    plan_path = source / "tools/modsync-ci/fixtures/ci" / (game + "-manual-plan.json")
    if (plan_path.is_symlink() or not plan_path.is_file()
            or plan_path.stat().st_size > 8 * 1024 * 1024
            or digest(plan_path) != expected["plan_sha256"]):
        raise Blocked("source_plan_archive_plan_identity_changed")
    plan = json.loads(plan_path.read_text(encoding="utf-8"))
    if plan.get("guide_sha256") != expected["guide_sha256"]:
        raise Blocked("source_plan_archive_guide_identity_changed")
    pins = {}
    for row in rows:
        if row["game"] != game or row["disposition"] != "admitted":
            continue
        step = plan["steps"][row["step_index"]]
        operations = step.get("operations", [])
        if (step.get("id") != row["step_id"] or step.get("source_heading") != row["heading"]
                or len(operations) != 2 or operations[0].get("type") != "extract"):
            raise Blocked("source_plan_archive_step_identity_changed")
        archive_source = operations[0].get("source", "")
        filename = archive_source.removeprefix("{archives}/")
        checksum = plan["archive_sha256"].get(archive_source)
        if (not archive_source.startswith("{archives}/") or not 0 < len(filename) <= 255
                or filename in (".", "..") or re.search(r"[/\\*?\x00-\x1f\x7f]", filename)
                or not filename.lower().endswith(BIND_SUFFIXES)
                or not isinstance(checksum, str) or not re.fullmatch(r"[0-9a-f]{64}", checksum)
                or row["guid"] in pins):
            raise Blocked("source_plan_archive_pin_invalid")
        pins[row["guid"]] = (filename, checksum)
    return pins


SOURCE_SUPPLEMENTAL_SHA256 = "92fad6add3641d53416effbf8a1360c51fb9b64fc340273c2baa33b06672ee74"


def source_context_equal(actual, expected):
    """Compare the complete pinned owner, accepting omitted empty serialization defaults."""
    if isinstance(expected, dict):
        if not isinstance(actual, dict) or set(actual) - set(expected):
            return False
        return all(source_context_equal(actual[key], value) if key in actual
                   else (value is None or value == "" or value == [] or value == {}
                         or value is False)
                   for key, value in expected.items())
    if isinstance(expected, list):
        return (isinstance(actual, list) and len(actual) == len(expected)
                and all(source_context_equal(a, e) for a, e in zip(actual, expected)))
    return type(actual) is type(expected) and actual == expected


def load_source_program_groups(source, game, converted):
    """Closed filename/hash transport from full pinned plans and supplemental choices.

    This grants no native selection, instruction approval or installation authority:
    Rust reconstructs original context and authenticates every actual input again.
    """
    if game not in ("k1", "k2"):
        return {}
    # Keep the original forty-owner authority and both source hash pairs anchored.
    load_source_plan_archive_pins(source, game)
    authority = json.loads((source / "src/archive_generation/source_plan_patcher_authority.json")
                           .read_text(encoding="utf-8"))
    expected = authority["sources"][game]
    guide_path = source / "src/archive_generation" / ("source_plan_" + game + ".md")
    if (guide_path.is_symlink() or not guide_path.is_file()
            or digest(guide_path) != expected["guide_sha256"]):
        raise Blocked("source_program_guide_identity_changed")
    plan = json.loads((source / "tools/modsync-ci/fixtures/ci" / (game + "-manual-plan.json"))
                      .read_text(encoding="utf-8"))
    components = components_of(converted)
    count = 197 if game == "k1" else 151
    if (len(components) != count or len({c.get("Guid") for c in components}) != count
            or len(plan["steps"]) > count):
        raise Blocked("source_program_complete_owner_inventory_changed")
    groups = {}
    for index, step in enumerate(plan["steps"]):
        component = components[index]
        heading = component.get("Heading") or component.get("Name")
        if (not isinstance(heading, str) or step.get("id") != f"step-{index + 1:03}"
                or step.get("source_heading") != "### " + heading):
            raise Blocked("source_program_ordered_owner_heading_changed")
        operations = step.get("operations", [])
        native = any(operation.get("type") in ("patcher", "gui_patcher")
                     for operation in operations)
        file_owner = index in ({40, 149} if game == "k1" else {94, 135})
        if not (native or file_owner) or component.get("Guid") == "bee5a72b-d748-8f83-8261-81758a9bfc56":
            continue
        pins = {}
        for operation in step.get("operations", []):
            archive_source = operation.get("source", "")
            if not isinstance(archive_source, str) or not archive_source.startswith("{archives}/"):
                continue
            filename = archive_source.removeprefix("{archives}/")
            checksum = plan["archive_sha256"].get(archive_source)
            if (not 0 < len(filename) <= 255 or filename in (".", "..")
                    or re.search(r"[/\\*?\x00-\x1f\x7f]", filename)
                    or not isinstance(checksum, str) or not re.fullmatch(r"[0-9a-f]{64}", checksum)):
                raise Blocked("source_program_input_pin_invalid")
            if filename in pins and pins[filename] != checksum:
                raise Blocked("source_program_input_pin_conflict")
            pins[filename] = checksum
        if pins:
            groups[component["Guid"]] = [{"filename": name, "sha256": checksum}
                                         for name, checksum in pins.items()]
    supplemental_path = source / "src/archive_generation/source_plan_namespace/supplemental_authority.json"
    if (supplemental_path.is_symlink() or not supplemental_path.is_file()
            or supplemental_path.stat().st_size > 8 * 1024 * 1024
            or digest(supplemental_path) != SOURCE_SUPPLEMENTAL_SHA256):
        raise Blocked("source_program_supplemental_identity_changed")
    supplemental = json.loads(supplemental_path.read_text(encoding="utf-8"))
    if (supplemental.get("schema") != 1 or supplemental.get("policy") != "closed-supplemental-source-choices-v2"
            or supplemental.get("source_kind") != "authored-supplemental"
            or supplemental.get("original_manual_plan_steps") is not False
            or len(supplemental.get("rows", [])) != 11
            or supplemental["source_guide_sha256"][game] != expected["guide_sha256"]):
        raise Blocked("source_program_supplemental_scope_changed")
    for row in supplemental["rows"]:
        if row["game"] != game:
            continue
        component = components[row["index"]]
        raw = row["raw_component"]
        if (row["guid"] != component.get("Guid") or raw.get("Guid") != row["guid"]
                or raw.get("Name") != row["name"] or row["source_kind"] != "authored-supplemental"
                # Initial guide conversion emits the authenticated raw draft.
                # Reloading that model canonicalizes instruction Source paths.
                # Both complete representations are pinned in this authority.
                or not any(source_context_equal(component, row[representation])
                           for representation in ("raw_component", "canonical_component"))):
            raise Blocked("source_program_supplemental_owner_context_changed")
        groups[row["guid"]] = [{"filename": pin["filename"], "sha256": pin["sha256"],
                                "source_url": pin["source_url"]}
                               for pin in row["inputs"] if pin["active"]]
    return groups


# Original pinned plans explicitly consume these five compatibility inputs.
# The four Mega keys are one-way digests of the canonical archive-map keys;
# no share/decryption fragment is embedded here. Metadata provenance is the
# retained run 43710676465 and independently matching historical run 43638810389.
SOURCE_COMPATIBILITY_DONORS = {
    ('07416fb0-1f9b-88ba-952f-4029575ad036', 'Vurt-Yavin Compatch.7z', 'df398a85af50791954e11986c90583a145a2e7a00cd47efa30e07f15f69dc1b8'): {
        'provider_url': 'https://mega.nz/file/QAhhFTzD',
        'source_id': '8fee01d1de2105d1d4cdd442e4b736515ff6da5b42d641bbc8e5bb12f0021065',
        'archive_map_key_sha256': 'cae11643464680b67eefac82b9acf8bd2e94d19655f6641ee093fe4210febdd3',
        'donor_guid': None,
        'provenance': 'explicit-original-pinned-plan-compatibility-input',
    },
    ('83226d49-f919-82a5-923e-c1d00f727c40', 'SAWL Patch.rar', '681ff0da13422831fb006d810fef5733473c866900589aadbce049cc1f58bdcd'): {
        'provider_url': 'https://mega.nz/',
        'source_id': 'b406fedc0738bd8df09ae3d59ac25ca6ffca222590f2856b3dcba033f03e318b',
        'archive_map_key_sha256': '7e34cad6b1f05e3493269eb7bff416ca4dd36b3e58ad84360abd1ac50e0796ae',
        'donor_guid': None,
        'provenance': 'explicit-original-pinned-plan-compatibility-input',
    },
    ('7696c38c-9a45-8510-bda2-328f29eab2c1', 'Czerka Business Attire - Dark Hope Ithorian Compatch.7z', '72ff641a033230673e2f6bf38c8bbae9e9b49c86108364d2eb375ed07db9c68e'): {
        'provider_url': 'https://mega.nz/file/wUYRUTAD',
        'source_id': '6d3324683057692bb2e726f7054cc39e717b9275900484a417014351f22bf90a',
        'archive_map_key_sha256': '0101ac0d1afcdd0c8742fdfba5ef07a3d5d7a6fe322eebc8e331c53ce8d4f252',
        'donor_guid': None,
        'provenance': 'explicit-original-pinned-plan-compatibility-input',
    },
    ('351de0e9-d36f-8bb2-ba08-003d9123e25a', 'K2CP_v1.6.3.zip', '6e734ed7e81ad8169d12870ce9fcf829bd56b88f22e7ea20fb37fcb85b8580c1'): {
        'provider_url': 'https://deadlystream.com/files/file/1280-kotor-2-community-patch/',
        'source_id': '78025cdaf6b1e9ac10062ed95795a58ddb581e7c6fe01772203086814d81fac7',
        'archive_map_key_sha256': '78025cdaf6b1e9ac10062ed95795a58ddb581e7c6fe01772203086814d81fac7',
        'donor_guid': '216eb8b6-3076-8a92-bd7d-012862b10b32',
        'provenance': 'selected-donor-original-guide-owner',
    },
    ('8f97eab8-9ee5-859f-a86f-bb4d0476c34b', 'FS_Fit_Handmaiden Patch.rar', 'dc294dbdfbdf83718fd720a84ebab27a8804f075ce41723faacf2ea57d52b03b'): {
        'provider_url': 'https://mega.nz/',
        'source_id': '517af3e204370d15bf0b5dc29e7ad187a2c7920ec2d0103b5dc82a78dde68f57',
        'archive_map_key_sha256': '0af188c99c157bf4439fd5a395e7aeea1609777618aca3ef88f47b72f3e682b2',
        'donor_guid': None,
        'provenance': 'explicit-original-pinned-plan-compatibility-input',
    },
}


def compiled_compatibility_source_association(component, pin, components, archive_groups):
    """An exact compiled cross-source input, never a global filename fallback."""
    donor = SOURCE_COMPATIBILITY_DONORS.get(
        (component.get("Guid"), pin["filename"], pin["sha256"]))
    if donor is None or component.get("IsSelected", True) is not True:
        return False
    if donor["donor_guid"] is not None:
        selected = [owner for owner in components if owner.get("Guid") == donor["donor_guid"]
                    and owner.get("IsSelected", True) is True
                    and canonical_link(donor["provider_url"]) in {
                        canonical_link(link) for link in owner.get("ResourceRegistry", {})}]
        if len(selected) != 1:
            return False
    return any(hashlib.sha256(canonical_link(link).encode("utf-8")).hexdigest()
               == donor["archive_map_key_sha256"] and pin["filename"] in names
               for link, names in (archive_groups or {}).items())


def resolved_archive_bindings(converted, mapping, archives, rules=None, vendor_languages=None,
                              reviewed_recipes=None, archive_groups=None, source_plan_pins=None,
                              source_program_groups=None, excluded_guids=()):
    """--resolved-archives entries for components whose links map to exactly one archive present in `archives`.

    A component the map cannot resolve falls back to its reviewed `archive_aliases` rule
    (`load_archive_aliases`), matched by heading or Name (`declared_archive`).
    """
    components = components_of(converted)
    seen, counts = {}, {}
    for component in components:
        seen[component.get("Guid")] = seen.get(component.get("Guid"), 0) + 1
        for key in component_alias_keys(component):
            counts[key] = counts.get(key, 0) + 1
    by_key = {}
    for rule in (rules or {}).values():
        by_key.setdefault(alias_key(rule["heading"]), []).append(rule)
    bindings = []
    for component in components:
        guid, name = component.get("Guid"), component_archive(component, mapping)
        if guid in excluded_guids:
            continue
        recipe = (reviewed_recipes or {}).get(guid)
        if recipe is not None and seen.get(guid) == 1:
            pins = recipe["archives"]
            selected = {filename for link in component.get("ResourceRegistry", {})
                        for filename in (archive_groups or {}).get(canonical_link(link), ())}
            names = [pin["filename"] for pin in pins]
            if len(set(names)) != len(names) or not set(names) <= selected:
                continue
            group = []
            for pin in pins:
                filename = pin["filename"]
                if (not 0 < len(filename) <= 255
                        or re.search(r"[/\\*?\x00-\x1f\x7f]", filename)
                        or (not filename.lower().endswith(BIND_SUFFIXES)
                            and (filename, pin["sha256"]) not in {
                                ("N_DarthMalak01.tga", "04160ed9e2eef2c88a3ed644ec2be24e5cd765f67a7cca35106be062e20358cd"),
                                ("tar02_duelorg021.dlg", "6ebb0b909c4ac7496971e3cc1320ce14b04fc67aec167f0feeb0e332181aff57")})):
                    break
                path = archives / filename
                if path.is_symlink() or not path.is_file() or digest(path) != pin["sha256"]:
                    break
                group.append(filename)
            if len(group) == len(pins):
                binding = {"componentGuid": guid, "filenames": group}
                if len(group) == 1:
                    binding.update(sha256=pins[0]["sha256"], sizeBytes=(archives / group[0]).stat().st_size)
                bindings.append(binding)
            continue
        program_pins = (source_program_groups or {}).get(guid)
        # Preserve the separately reviewed vendor and exact revision routes.
        if program_pins is not None and guid not in {
                "bee5a72b-d748-8f83-8261-81758a9bfc56", "14d77038-49c0-882b-83a1-0a424efa0f60",
                "ed488679-bc04-892d-973b-107511862024", "e015887a-be0f-86d1-830e-92d82c8fc46c"}:
            if seen.get(guid) != 1 or not program_pins:
                continue
            registry = component.get("ResourceRegistry", {})
            selected = {filename for link in registry
                        for filename in (archive_groups or {}).get(canonical_link(link), ())}
            names = [pin["filename"] for pin in program_pins]
            if (len(set(names)) != len(names) or not all(
                    pin["filename"] in selected or compiled_compatibility_source_association(
                        component, pin, components, archive_groups) for pin in program_pins)):
                continue
            group = []
            for pin in program_pins:
                filename = pin["filename"]
                # Literal brackets are permitted only inside this exact compiled
                # filename/hash group; the generic filename policy is unchanged.
                if (not 0 < len(filename) <= 255 or filename in (".", "..")
                        or re.search(r"[/\\*?\x00-\x1f\x7f]", filename)
                        or not filename.lower().endswith(BIND_SUFFIXES)):
                    break
                if ("source_url" in pin and filename not in (archive_groups or {}).get(
                        canonical_link(pin["source_url"]), ())):
                    break
                path = archives / filename
                if path.is_symlink() or not path.is_file():
                    break
                with path.open("rb") as handle:
                    actual_sha256 = hashlib.file_digest(handle, "sha256").hexdigest()
                if actual_sha256 != pin["sha256"]:
                    raise Blocked("source_program_archive_identity_changed")
                group.append(filename)
            if len(group) == len(program_pins):
                binding = {"componentGuid": guid, "filenames": group}
                if len(group) == 1:
                    binding.update(sha256=program_pins[0]["sha256"],
                                   sizeBytes=(archives / group[0]).stat().st_size)
                bindings.append(binding)
            continue
        if name is None and by_key:
            name = declared_archive(component, counts, by_key, archives)
        vendor = (guid == "bee5a72b-d748-8f83-8261-81758a9bfc56"
                  and name == "tslrcm2022.exe"
                  and (vendor_languages or {}).get(guid) == "english")
        source_plan_pin = (source_plan_pins or {}).get(guid)
        literal_brackets = (source_plan_pin is not None and name == source_plan_pin[0]
                            and isinstance(name, str) and ("[" in name or "]" in name)
                            and not re.search(r"[/\\*?\x00-\x1f\x7f]", name))
        if (not isinstance(guid, str) or not guid or seen[guid] != 1 or name is None
                or not 0 < len(name) <= 255 or name in (".", "..")
                or (BIND_UNSAFE_NAME.search(name) and not literal_brackets)
                or not (name.lower().endswith(BIND_SUFFIXES) or vendor)):
            continue
        path = archives / name
        if path.is_symlink() or not path.is_file():
            continue
        with path.open("rb") as handle:
            sha256 = hashlib.file_digest(handle, "sha256").hexdigest()
        # This publisher reused its filename for the separately reviewed 1.0.2
        # package. Transport either explicit body identity; Rust independently
        # selects and replays the original or revision authority from fresh bytes.
        if guid == "14d77038-49c0-882b-83a1-0a424efa0f60" and (name, sha256) not in {
                ("Trask Ulgo Without Tutorials.7z",
                 "b9e4b5f4934594400cbc4873cbba12b78444174d5239b92f0049d746f31207cc"),
                ("Trask Ulgo Without Tutorials.7z",
                 "39d1da3da9476dafaa86e2568adae522ee95686b9adb51bff5e5d98c9c9e83ee")}:
            raise Blocked("trask_source_revision_archive_identity_changed")
        # The public revision has a distinct container name and body identity.
        # It never aliases the historical ZIP pin; Rust selects the corresponding
        # original or separately authored revision program from fresh bytes.
        if guid == "ed488679-bc04-892d-973b-107511862024" and (name, sha256) not in {
                ("Heyorange_s_Sith Uniform_Reformation_Revised.zip",
                 "0ac82a9a19b137e58d3ed2f3fcc28e2beab40dce09214f852d520b9f90577ab3"),
                ("Heyorange_s_Sith Uniform_Reformation_Revised.7z",
                 "231ca858a5c354c3a76f8408b06256376930bcc999e8967491b1bc750547abe0")}:
            raise Blocked("uniform_source_revision_archive_identity_changed")
        if guid == "e015887a-be0f-86d1-830e-92d82c8fc46c" and (name, sha256) not in {
                ("Improved Enlightenment and Corruption Feats.zip",
                 "0c6db43f218d6d5bf73b1be8e3f7dc469254f3168920b6af6fa8513313617597"),
                ("Improved_Enlightenment_and_Corruption_Feats_v1_0_1.zip",
                 "b3730c98a05a12ee0a6610a57570be62ff14a7217abaef667ced9b4b541f7eed")}:
            raise Blocked("enlightenment_source_revision_archive_identity_changed")
        if literal_brackets and sha256 != source_plan_pin[1]:
            raise Blocked("source_plan_literal_archive_identity_changed")
        bindings.append({"componentGuid": guid, "filenames": [name], "sha256": sha256,
                         "sizeBytes": path.stat().st_size})
    return bindings


SOURCE_BOUND_GENERATORS = {
    "source-plan-native-patcher-v1": ("SourcePlanPatcherBinding", 1,
                                      "closed-normal-nine-action-empty-directions-v1"),
    "source-plan-selected-namespace-v1": ("SourcePlanNamespaceBinding", 1,
                                         "closed-original-source-selected-namespace-v1"),
    "original-pinned-source-program-v1": ("SourcePlanNamespaceBinding", 2,
                                         "original-pinned-ordered-program-v1"),
    "reviewed-guide-duplicate-cleanup-v1": ("GuideDuplicateCleanupBinding", 1,
                                          "delete-tpc-with-same-directory-casefold-stem-tga-or-dds-v1"),
}


def source_bound_envelope(component):
    """Recognize a compiled draft envelope for preservation, never approve metadata.

    The actual Rust review that follows must freshly reproduce the source body,
    owner and effects. A generator string alone never waives the drop guard.
    """
    record = component.get("DraftReview") or {}
    spec = SOURCE_BOUND_GENERATORS.get(record.get("Generator"))
    if spec is None:
        return False
    key, schema, policy = spec
    binding = component.get(key)
    result = record.get("Result") or {}
    if (not isinstance(binding, dict) or binding.get("Schema") != schema
            or binding.get("Policy") != policy
            or not isinstance(record.get("RequiresReview"), bool)
            or result.get("ComponentGuid") != component.get("Guid")
            or result.get("DraftInstructionCount") != len(component.get("Instructions") or [])
            or result.get("UnparsedGaps") != []
            or not isinstance(record.get("Derivations"), list)):
        return False
    if key == "SourcePlanPatcherBinding":
        original = binding.get("OriginalComponent", {})
    elif key == "SourcePlanNamespaceBinding":
        choice = binding.get("OriginalSourceChoice", {})
        original = choice.get("OriginalComponent" if schema == 2 else "canonical_component", {})
    else:
        original = binding.get("OriginalComponent", {})
    return (isinstance(original, dict)
            and all(original.get(field) == component.get(field)
                    for field in ("Guid", "Name", "Author", "Directions", "ResourceRegistry")))


def bound_result(before, after):
    """(components bound by the resolved-filename pass, problem): problem names anything `after` lost from `before`."""
    def loaded_instructions(value):
        # The explicit compact TOML writer omits only these empty defaults.
        # Compare complete loaded records, retaining every supplied field/value.
        if not isinstance(value, list):
            return value
        return [{"Arguments": "", "Dependencies": [], "Restrictions": [], **step}
                if isinstance(step, dict) else step for step in value]

    def loaded_components(values):
        return [{**component,
                 **({"Instructions": loaded_instructions(component["Instructions"])}
                    if "Instructions" in component else {}),
                 **({"Options": loaded_components(component["Options"])}
                    if isinstance(component.get("Options"), list) else {})}
                if isinstance(component, dict) else component for component in values]

    def flatten(components, found):
        for component in components:
            record = component.get("DraftReview") or {}
            found[str(component.get("Guid", "")).lower()] = (
                len(component.get("Instructions") or []), "DraftReview" in component,
                bool(component.get("InstallationWarning")),
                record.get("Generator") == BIND_GENERATOR or source_bound_envelope(component),
                source_bound_envelope(component))
            flatten([option for option in component.get("Options") or [] if isinstance(option, dict)], found)
        return found

    def movie_bindings(components):
        found = {}
        for component in components:
            record = component.get("DraftReview") or {}
            if record.get("Generator") == MOVIE_BIND_GENERATOR:
                # The fallback restarts conversion from the guide. It may not
                # replace a previously generated movie recipe with an unbound
                # or semantically different draft, even at the same step count.
                recipe = {
                    key: component.get(key) for key in
                    ("Instructions", "Options", "ArchiveMovieBinding", "DraftReview")}
                if isinstance(recipe["Instructions"], list):
                    # Guide::from_value canonicalizes instruction Source paths
                    # on reload. Match only that transformation for the typed
                    # movie paths; every other instruction/provenance field
                    # remains exact, including path spelling and order.
                    recipe["Instructions"] = [
                        {**step, "Source": [path.replace("\\", "/") for path in step["Source"]]}
                        if (isinstance(step, dict) and step.get("Action") in ("Extract", "Move")
                            and isinstance(step.get("Source"), list)
                            and all(isinstance(path, str) and path.startswith(
                                ("<<modDirectory>>\\", "<<modDirectory>>/")) for path in step["Source"]))
                        else step for step in recipe["Instructions"]]
                found[str(component.get("Guid", "")).lower()] = recipe
            found.update(movie_bindings([
                option for option in component.get("Options") or [] if isinstance(option, dict)]))
        return found

    def vendor_bindings(components):
        found = {}
        for component in components:
            if (component.get("DraftReview") or {}).get("Generator") in {
                    VENDOR_BIND_GENERATOR, MANUAL_BIND_GENERATOR, MANUAL_PATCHER_GENERATOR}:
                found[str(component.get("Guid", "")).lower()] = {
                    key: component.get(key) for key in
                    ("Instructions", "Options", "VendorInstallerBinding", "AuthoredRecipeBinding", "DraftReview")}
            found.update(vendor_bindings([
                option for option in component.get("Options") or [] if isinstance(option, dict)]))
        return found

    def source_bindings(components):
        found = {}
        for component in components:
            if source_bound_envelope(component):
                key = SOURCE_BOUND_GENERATORS[component["DraftReview"]["Generator"]][0]
                found[str(component.get("Guid", "")).lower()] = {
                    field: component.get(field) for field in
                    ("Instructions", "Options", key, "DraftReview")}
            found.update(source_bindings([
                option for option in component.get("Options") or [] if isinstance(option, dict)]))
        return found

    old, new = loaded_components(components_of(before)), loaded_components(components_of(after))
    if [item.get("Guid") for item in old] != [item.get("Guid") for item in new]:
        return 0, "bound_output_components_changed"
    before_order = tomllib.loads(before.read_text(encoding="utf-8")).get("ModSyncSourceOrder")
    after_order = tomllib.loads(after.read_text(encoding="utf-8")).get("ModSyncSourceOrder")
    if before_order != after_order:
        return 0, "bound_output_source_order_changed"
    new_movies = movie_bindings(new)
    if any(new_movies.get(identity) != binding
           for identity, binding in movie_bindings(old).items()):
        return 0, "bound_output_changes_resolved_movie_recipe"
    new_vendors = vendor_bindings(new)
    if any(new_vendors.get(identity) != binding
           for identity, binding in vendor_bindings(old).items()):
        return 0, "bound_output_changes_resolved_vendor_recipe"
    new_sources = source_bindings(new)
    if any(new_sources.get(identity) != binding
           for identity, binding in source_bindings(old).items()):
        return 0, "bound_output_changes_compiled_source_recipe"
    kept = flatten(new, {})
    for guid, (count, drafted, warned, _, _) in flatten(old, {}).items():
        if guid not in kept:
            if count or drafted or warned:
                return 0, "bound_output_drops_instructions_or_drafts"
            continue
        new_count, new_drafted, new_warned, new_bound, new_source = kept[guid]
        if ((count and not new_count) or (drafted and not new_drafted)
                or (warned and not new_warned and not new_source)
                or (new_count < count and not new_bound)):
            return 0, "bound_output_drops_instructions_or_drafts"
    return sum(1 for item in new
               if (item.get("DraftReview") or {}).get("Generator") in
               (BIND_GENERATOR, MOVIE_BIND_GENERATOR, VENDOR_BIND_GENERATOR,
                MANUAL_BIND_GENERATOR, MANUAL_PATCHER_GENERATOR)
               or source_bound_envelope(item)), None


BIND_DIAGNOSTICS_KEY = "bind_diagnostics"
BIND_DIAGNOSTIC_KINDS = (
    ("loose-file method remains unresolved", "loose_file_unresolved"),
    ("patcher method remains unresolved", "patcher_unresolved"),
)
BIND_DIAGNOSTIC_PRINT_CAP = 50


def component_names(converted):
    """{lowercase GUID: Name} of a converted TOML; empty when it cannot be read."""
    try:
        document = tomllib.loads(Path(converted).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    components = document.get("thisMod", document.get("Components", []))
    return {str(each["Guid"]).lower(): each.get("Name") or each.get("Heading")
            for each in components if isinstance(each, dict) and each.get("Guid")}


def bind_diagnostic_kind(reason):
    lowered = reason.lower()
    for prefix, kind in BIND_DIAGNOSTIC_KINDS:
        if lowered.startswith(prefix):
            return kind
    return "unresolved"


def unresolved_diagnostics(text):
    """(component GUID or None, reason) for each 'unresolved' diagnostic a bind stage log carries.

    The converter prints its per-component reports as pretty JSON arrays on stderr: the resolved
    archive pass as {componentGuid, diagnostics: [...]}, the local generation pass as
    {ComponentGuid, Success, SkipReason}. A log with no such array falls back to its raw
    'remains unresolved' lines.
    """
    found = []
    decoder = json.JSONDecoder()
    for start in (match.start() for match in re.finditer(r"^\[$", text, re.MULTILINE)):
        try:
            results, _ = decoder.raw_decode(text, start)
        except ValueError:
            continue
        for item in results if isinstance(results, list) else ():
            if not isinstance(item, dict):
                continue
            identity = item.get("componentGuid", item.get("ComponentGuid"))
            reasons = list(item["diagnostics"]) if isinstance(item.get("diagnostics"), list) else []
            if item.get("Success") is False:
                reasons.append(item.get("SkipReason"))
            found += [(str(identity).lower() if identity else None, reason) for reason in reasons
                      if isinstance(reason, str) and "unresolved" in reason.lower()]
    if not found:
        found = [(None, line.strip()) for line in ANSI_ESCAPE.sub("", text).splitlines()
                 if "remains unresolved" in line.lower()]
    return found


def record_bind_diagnostics(private, report, names=None):
    """Keep and print, flushed, the unresolved diagnostics of the archive binding stages.

    The converter exits 0 when it refuses to bind a component (for example a loose-file layout it
    cannot place), so the only trace is a diagnostic in the stage log. They go to
    report["bind_diagnostics"] as {stage, component, component_guid, kind, reason}.
    """
    names = names or {}
    entries, seen = [], set()
    for stage in (BIND_STAGE, BIND_GENERATE_STAGE):
        try:
            text = (private / (stage + ".log")).read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for identity, reason in unresolved_diagnostics(text):
            if (stage, identity, reason) in seen:
                continue
            seen.add((stage, identity, reason))
            entries.append({"stage": stage, "component": names.get(identity), "component_guid": identity,
                            "kind": bind_diagnostic_kind(reason), "reason": reason})
    report[BIND_DIAGNOSTICS_KEY] = entries
    for entry in entries[:BIND_DIAGNOSTIC_PRINT_CAP]:
        print(f"::error::ports: {entry['stage']}: {entry['component'] or 'unnamed component'} "
              f"[{entry['component_guid'] or 'no guid'}]: {entry['reason'][:600]}",
              file=sys.stderr, flush=True)
    if len(entries) > BIND_DIAGNOSTIC_PRINT_CAP:
        print(f"::error::ports: {len(entries) - BIND_DIAGNOSTIC_PRINT_CAP} more bind diagnostics "
              f"are in the report under {BIND_DIAGNOSTICS_KEY}", file=sys.stderr, flush=True)


def bind_archives(command, source, guide, converted, archives, archive_map, private, report, env,
                  rules=None, vendor_languages=None, reviewed_recipes=None, compact_defaults=False,
                  *, runner):
    """Bind method-only loose-file components to their one mapped archive (convert --resolved-archives).

    --resolved-archives only touches components without instructions and conflicts with
    --auto-generate-local, so it runs from the guide (--parse-directions) and the local
    generation pass then runs on its output. That branch is used only when both exit 0 and
    nothing the plain convert produced is lost. Legacy callers retain the plain conversion
    when binding fails. Complete source-program callers propagate failed binding so its
    original error remains the stage failure. Returns the TOML the verified review should read.
    """
    review = report.setdefault("draft_review", {})
    review["bound"] = 0
    if archive_map is None:
        return converted
    try:
        bindings = resolved_archive_bindings(
            converted, mapped_archives(archive_map.resolve(strict=True)), archives, rules,
            vendor_languages=vendor_languages, reviewed_recipes=reviewed_recipes,
            archive_groups=mapped_archive_groups(archive_map.resolve(strict=True)),
            source_plan_pins=(load_source_plan_archive_pins(source, guide.parent.name)
                              if compact_defaults else None),
            source_program_groups=(load_source_program_groups(source, guide.parent.name, converted)
                                   if compact_defaults else None),
            excluded_guids=set((report.get("install_profile_scope") or {}).get("excluded_guids", [])))
    except (OSError, ValueError, AttributeError):
        review["bind_failed"] = "archive_map_unreadable"
        return converted
    already_native = set((report.get("native_k1_profile") or {}).get("bound_owners", []))
    bindings = [binding for binding in bindings if binding["componentGuid"] not in already_native]
    if not bindings:
        return converted
    for binding in bindings:
        language = (vendor_languages or {}).get(binding["componentGuid"])
        if language is not None:
            binding["vendorLanguage"] = language
    plan = private / "resolved-archives.json"
    plan.write_text(json.dumps(bindings), encoding="utf-8")
    bound, staged = private / "converted-bound.toml", private / "converted-bound-pending.toml"
    compact = ["--compact-instruction-defaults"] if compact_defaults else []
    binding_input = converted if compact_defaults else guide
    drafting = [] if compact_defaults else ["--parse-directions"]
    try:
        runner(command + ["convert", str(binding_input), str(staged), "--format", "toml"] + drafting + [
                       "--source-path", str(archives), "--resolved-archives", str(plan)] + compact,
            source, private, BIND_STAGE, report, env)
        runner(command + ["convert", str(staged), str(bound), "--format", "toml",
                       "--source-path", str(archives), "--auto-generate-local",
                       "--archive-map", str(archive_map.resolve(strict=True))] + compact,
            source, private, BIND_GENERATE_STAGE, report, env)
    except Blocked as failure:
        if str(failure) == INTERRUPTED:
            raise
        review["bind_failed"] = str(failure)
        if compact_defaults:
            raise
        return converted
    finally:
        record_bind_diagnostics(private, report, component_names(converted))
    if not bound.is_file() or bound.is_symlink():
        review["bind_failed"] = "bind_output_missing"
        if compact_defaults:
            raise Blocked("bind_archives_output_missing")
        return converted
    try:
        count, problem = bound_result(converted, bound)
    except (OSError, ValueError):
        count, problem = 0, "bound_output_unreadable"
    if problem:
        review["bind_failed"] = problem
        if compact_defaults:
            raise Blocked("bind_archives_invalid_output")
        return converted
    review["bound"] = count
    return bound if count else converted


def bind_native_k1(command, source, guide, converted, archives, private, report, env, *, runner):
    """Bind only the fixed original three-owner profile; preserve every other model."""
    roles = {"6c3c7165-297e-80eb-b9f8-d47506dab2d5": "hrmenus",
             "7c11497d-de47-8eee-b80a-967b984a2822": "galaxy",
             "267b10d2-bab0-8e3a-a258-f9b6d6f9d71b": "fourgb"}
    canonical, bound = private / "k1-canonical-input.toml", private / "k1-native-bound.toml"
    # Compare the actual native loader's input, including its established path
    # and list normalizations, rather than weakening preservation comparisons.
    runner(command + ["convert", str(converted), str(canonical), "--format", "toml",
                   "--compact-instruction-defaults"], source, private, "canonicalize_k1_input", report, env)
    runner(command + ["convert", str(canonical), str(bound), "--format", "toml",
                   "--source-path", str(archives), "--k1-widescreen-profile", k1_widescreen_inputs.PROFILE_ID,
                   "--k1-source-guide", str(guide), "--k1-galaxy-namespace", "Vanilla",
                   "--compact-instruction-defaults"], source, private, "bind_k1_widescreen", report, env)
    canonical_model, bound_model = private / "k1-canonical-model.json", private / "k1-bound-model.json"
    for path, target, stage in ((canonical, canonical_model, "observe_k1_input_model"),
                                (bound, bound_model, "observe_k1_bound_model")):
        runner(command + ["convert", str(path), str(target), "--format", "json"],
            source, private, stage, report, env)
    before, after = (json.loads(path.read_text(encoding="utf-8")) for path in (canonical_model, bound_model))
    originals, generated = before.get("thisMod"), after.get("thisMod")
    if (not isinstance(originals, list) or not isinstance(generated, list)
            or len(originals) != 197 or [item.get("Guid") for item in originals]
            != [item.get("Guid") for item in generated]):
        raise Blocked("native_k1_source_inventory_changed")
    expected_root = dict(before)
    expected_root["K1WidescreenSchedule"] = after.get("K1WidescreenSchedule")
    expected_root["thisMod"] = generated
    if expected_root != after:
        raise Blocked("native_k1_unexpected_root_metadata_change")
    observed = set()
    for original, current in zip(originals, generated):
        identity = original["Guid"]
        if identity not in roles:
            if current != original:
                raise Blocked("native_k1_changed_other_component")
            continue
        record = current.get("DraftReview", {})
        binding = current.get("K1WidescreenBinding", {})
        steps = current.get("Instructions", [])
        if (binding.get("InputComponent") != original or binding.get("Role") != roles[identity]
                or binding.get("SourceGuideSha256") != k1_widescreen_inputs.GUIDE_SHA256
                or record.get("Generator") != "resolved-k1-widescreen" or record.get("RequiresReview") is not True
                or len(steps) != 1 or steps[0].get("Action") != "K1Widescreen"
                or steps[0].get("Arguments") != roles[identity]):
            raise Blocked("native_k1_binding_does_not_preserve_original_owner")
        observed.add(identity)
    if observed != set(roles):
        raise Blocked("native_k1_owner_missing")
    report["native_k1_profile"] = {"profile": k1_widescreen_inputs.PROFILE_ID,
        "source_guide_sha256": k1_widescreen_inputs.GUIDE_SHA256, "galaxy_namespace": "Vanilla",
        "bound_owners": sorted(observed), "input_sha256": digest(canonical), "output_sha256": digest(bound)}
    return bound


def vendor_language_selection(game, guide, report):
    """Select the reviewed English vendor path only for an actual English K2 baseline."""
    if guide.parent.name != "k2":
        return {}
    tlk, executable = game / "dialog.tlk", game / "swkotor2.exe"
    try:
        if any(path.is_symlink() or not stat.S_ISREG(path.stat().st_mode)
               for path in (tlk, executable)):
            return {}
        with tlk.open("rb") as stream:
            header = stream.read(12)
        with executable.open("rb") as stream:
            signature = stream.read(2)
        if (len(header) != 12 or header[:8] != b"TLK V3.0"
                or int.from_bytes(header[8:], "little") != 0 or signature != b"MZ"):
            return {}
        report["vendor_language_selection"] = {
            "language": "english", "tlk_language_id": 0,
            "tlk_sha256": digest(tlk), "executable_sha256": digest(executable),
            "basis": "verified K2 baseline TLK header; native execution rechecks game and language"}
        return {"bee5a72b-d748-8f83-8261-81758a9bfc56": "english"}
    except OSError:
        return {}


def baseline_applicability(command, source, game, guide, converted, private, report, env, *, runner):
    """Observe native game detection without archive inspection or input mutation."""
    if guide.parent.name != "k2":
        return None
    # Native selection may resolve a Steam assets subtree. This closed rule
    # binds only the authenticated Windows baseline at the supplied root.
    if (game / "steamassets").exists() or (game / "steamassets").is_symlink():
        return None
    executable = game / "swkotor2.exe"
    binary = Path(command[0])
    if any(path.is_symlink() or not path.is_file()
           for path in (executable, binary, converted)):
        raise Blocked("baseline_applicability_requires_regular_inputs")
    before = {"input": digest(converted), "binary": digest(binary),
              "executable": digest(executable), "size": executable.stat().st_size}
    stage = "baseline_applicability"
    runner(command + ["selection", "--input", str(converted), "--game-dir", str(game), "--json"],
        source, private, stage, report, env)
    after = {"input": digest(converted), "binary": digest(binary),
             "executable": digest(executable), "size": executable.stat().st_size}
    if (before != after or (game / "steamassets").exists()
            or (game / "steamassets").is_symlink()
            or any(path.is_symlink() for path in (executable, binary, converted))):
        raise Blocked("baseline_applicability_inputs_changed")
    log = private / (stage + ".log")
    if log.stat().st_size > 8 * 1024 * 1024:
        raise Blocked("baseline_applicability_output_too_large")
    try:
        observed = json.loads(log.read_text(encoding="utf-8"))
    except (ValueError, UnicodeError) as error:
        raise Blocked("baseline_applicability_output_invalid") from error
    detected = observed.get("game") if isinstance(observed, dict) else None
    native = {"command": "selection", "source_dir_supplied": False, "exit_code": 0,
              "game": detected, "input_sha256": before["input"],
              "stdout_sha256": digest(log), "binary_sha256": before["binary"]}
    actual_executable = {"relative_path": "swkotor2.exe", "sha256": before["executable"],
                         "size": before["size"]}
    report["baseline_applicability_observation"] = {
        "native_selection": native, "executable": actual_executable}
    if (detected != "Kotor2Aspyr"
            or before["executable"] != fullrun_guide_choices.ASPYR_EXE_SHA256
            or before["size"] != fullrun_guide_choices.ASPYR_EXE_SIZE):
        return None
    return {"schema_version": 1, "rule": fullrun_guide_choices.FOUR_GB_RULE["rule"],
            "native_selection": native, "executable": actual_executable,
            "baseline_basis": fullrun_guide_choices.ASPYR_BASIS}


ALIAS_MOD_DIRECTORY = re.compile(r"<<modDirectory>>[\\/]+", re.IGNORECASE)
ALIAS_UNSAFE_NAME = re.compile(r"[/\\\x00-\x1f\x7f]")
ALIAS_STEM_STRIP = re.compile(r'[<>:"/\\|?*\x00-\x1f\x7f]+')
ALIAS_STEM_LIMIT = 100
ALIAS_COLLISION_LIMIT = 50
ALIAS_FAILED_KEY = "archive_alias_failed"
ALIAS_RULE_KEYS = frozenset({"heading", "guid", "files", "reason"})


def safe_archive_name(name):
    return (isinstance(name, str) and name == name.strip() and name not in ("", ".", "..")
            and len(name) <= 255 and not ALIAS_UNSAFE_NAME.search(name))


def load_archive_aliases(game, path=None):
    """The reviewed archive_aliases rules of one game from archive_selections.json, keyed by GUID.

    The `archive_aliases` table maps k1/k2 to a list of {heading, guid, files, reason}: the
    component with that GUID takes exactly the listed restored files for its Extract glob,
    where the map evidence alone cannot choose (a link that maps to several files, or names
    that share no tokens with the glob). The whole table is validated whatever the game, so a
    malformed entry for the other game still blocks. A missing file or table declares nothing.
    """
    path = Path(path or LANE_SKIPS_PATH)
    if not path.is_file():
        return {}
    document = json.loads(path.read_text(encoding="utf-8"))
    table = document.get("archive_aliases", {}) if isinstance(document, dict) else None
    if not isinstance(table, dict) or not table.keys() <= set(LANE_SKIP_GAMES):
        raise Blocked("archive_aliases_invalid")
    result = {}
    for name, entries in table.items():
        if not isinstance(entries, list):
            raise Blocked("archive_aliases_invalid")
        seen_guids, seen_headings = set(), set()
        for entry in entries:
            if (not isinstance(entry, dict) or entry.keys() != ALIAS_RULE_KEYS
                    or any(not isinstance(entry[key], str) or not entry[key].strip()
                           or entry[key] != entry[key].strip() for key in ("heading", "guid", "reason"))
                    or not canonical_guid(entry["guid"])
                    or not isinstance(entry["files"], list) or not entry["files"]
                    or not all(safe_archive_name(each) for each in entry["files"])):
                raise Blocked("archive_aliases_invalid")
            if (len(set(entry["files"])) != len(entry["files"])
                    or entry["guid"] in seen_guids or entry["heading"] in seen_headings):
                raise Blocked("archive_aliases_duplicate")
            seen_guids.add(entry["guid"])
            seen_headings.add(entry["heading"])
            if name == game:
                result[entry["guid"]] = entry
    return result


def glob_regex(segment):
    """One path segment as the validator matches it: only `*` and `?` are wildcards, case-insensitive.

    ModSync.ts resolveWildcards runs picomatch with nobrace/nobracket/noextglob, so
    `{zip,rar,7z}` and `[x]` are literal characters, not alternatives.
    """
    parts = []
    for char in segment:
        if char == "*":
            if not parts or parts[-1] != "[^/]*":
                parts.append("[^/]*")
        else:
            parts.append("[^/]" if char == "?" else re.escape(char))
    return re.compile("".join(parts), re.IGNORECASE | re.DOTALL)


def archive_pattern_matches(directory, segments, visited=None):
    """True when some path below `directory` matches the glob `segments` (files and folders count)."""
    if not segments:
        return True
    try:
        entries = list(os.scandir(directory))
    except OSError:
        return False
    head, rest = segments[0], segments[1:]
    if head == "**":
        if not rest:
            return bool(entries)
        if archive_pattern_matches(directory, rest):
            return True
        visited = set() if visited is None else visited
        visited.add(os.path.realpath(directory))
        return any(entry.is_dir() and os.path.realpath(entry.path) not in visited
                   and archive_pattern_matches(entry.path, segments, visited)
                   for entry in entries)
    matcher = glob_regex(head)
    return any(matcher.fullmatch(entry.name) and (
        not rest or (entry.is_dir() and archive_pattern_matches(entry.path, rest))) for entry in entries)


def link_basename(link):
    try:
        return unquote(urlsplit(str(link)).path.rsplit("/", 1)[-1])
    except ValueError:
        return ""


def extract_patterns(component):
    """[(raw source, path relative to the mod directory)] of the Extract sources the lane will validate.

    Covers the component's own instructions and those of its options that are selected in the
    converted TOML (`--select` turns options on only through their own GUIDs).
    """
    records = list(component.get("Instructions") or [])
    for option in component.get("Options") or []:
        if isinstance(option, dict) and option.get("IsSelected") is True:
            records += option.get("Instructions") or []
    found = []
    for record in records:
        if not isinstance(record, dict) or str(record.get("Action", "")).lower() != "extract":
            continue
        sources = record.get("Source")
        for raw in [sources] if isinstance(sources, str) else sources if isinstance(sources, list) else ():
            prefix = ALIAS_MOD_DIRECTORY.match(raw) if isinstance(raw, str) else None
            if prefix and all(raw != seen for seen, _ in found):
                found.append((raw, raw[prefix.end():].replace("\\", "/")))
    return found


def component_links(component):
    links = component.get("ModLink")
    return [links] if isinstance(links, str) else [
        link for link in links if isinstance(link, str)] if isinstance(links, list) else []


def alias_stem(name):
    """The mod name as ModSync.ts sanitizeFileName cleans it (used for the guessed archive glob)."""
    cleaned = " ".join(ALIAS_STEM_STRIP.sub("", str(name or "")).split()).strip(" .")
    return cleaned[:ALIAS_STEM_LIMIT].rstrip(" .") or "mod"


def alias_candidates(segment, matcher, stem, source_name):
    """Names that satisfy `segment`, best first: the literal basename, else `<mod name>.<ext>`.

    When the validator reads the pattern literally (a `{zip,rar,7z}` group is not expanded),
    `<mod name>.<ext>` does not match; the pattern with every `*` removed does by construction.
    """
    if "*" not in segment and "?" not in segment:
        yield segment
        return
    extension = os.path.splitext(source_name)[1]
    if re.fullmatch(r"\.[A-Za-z0-9]{1,5}", extension) is None:
        extension = ""
    for base in (stem + extension, segment.replace("*", "").replace("?", "_")):
        if matcher.fullmatch(base):
            root, suffix = os.path.splitext(base)
            yield base
            for number in range(2, ALIAS_COLLISION_LIMIT + 1):
                numbered = f"{root} ({number}){suffix}"
                if not matcher.fullmatch(numbered):
                    break
                yield numbered


ALIAS_TOKEN = re.compile(r"[a-z0-9]+")
ALIAS_NOISE_TOKEN = re.compile(r"[0-9]+|v[0-9]+|zip|rar|7z|exe")
ALIAS_ARCHIVE_SUFFIX = re.compile(r"\.(?:zip|rar|7z|exe)$", re.IGNORECASE)
ARCHIVE_MAGIC = (b"PK\x03\x04", b"PK\x05\x06", b"Rar!\x1a\x07", b"7z\xbc\xaf\x27\x1c", b"MZ")


def mapped_archive_choices(path):
    """archive_map.json as {canonical link: [file names]}: every file a link maps to, in map order."""
    choices = {}
    for link, value in json.loads(path.read_text(encoding="utf-8")).items():
        names = choices.setdefault(canonical_link(link), [])
        for name in value if isinstance(value, list) else [value]:
            if isinstance(name, str) and name not in names:
                names.append(name)
    return choices


def link_slug(link):
    """Last non-empty path segment of a guide link ('.../2277-kiosk-hd/' -> '2277-kiosk-hd')."""
    try:
        segments = [part for part in unquote(urlsplit(str(link)).path).split("/") if part]
    except ValueError:
        return ""
    return segments[-1] if segments else ""


def alias_tokens(text):
    """Lower-case word tokens of a name; versions, numbers, archive extensions and plural 's' ignored."""
    tokens = set()
    for token in ALIAS_TOKEN.findall(str(text).casefold()):
        if not ALIAS_NOISE_TOKEN.fullmatch(token):
            tokens.add(token[:-1] if len(token) > 3 and token.endswith("s") else token)
    return tokens


def alias_reference(segment):
    """The mod-name text of an Extract glob: wildcards, a `{..}` group and the archive extension removed."""
    text = re.sub(r"\{[^{}]*\}", "", segment).replace("*", " ").replace("?", " ")
    return ALIAS_ARCHIVE_SUFFIX.sub("", text.strip(" .")).strip(" .")


def alias_precision(reference, evidence):
    """Share of the evidence tokens that are reference tokens, or None unless every reference token is present."""
    wanted = alias_tokens(reference)
    best = None
    for text in evidence:
        found = alias_tokens(text)
        if wanted and wanted <= found:
            best = max(best or 0.0, len(wanted) / len(found))
    return best


def alias_file_problem(archives, name):
    """None when `name` is a restored regular archive that can be linked; otherwise the reason it cannot."""
    source = archives / name
    if (ALIAS_UNSAFE_NAME.search(name) or name in (".", "..") or not 0 < len(name) <= 255
            or source.is_symlink() or not source.is_file()):
        return "mapped_archive_missing_or_unsafe"
    try:
        with open(source, "rb") as handle:
            header = handle.read(8)
    except OSError:
        return "mapped_archive_missing_or_unsafe"
    return None if header.startswith(ARCHIVE_MAGIC) else "mapped_file_not_archive"


def alias_identical_groups(archives, names):
    """Group `names` by file content, so mirrors of one download count once."""
    by_size = {}
    for name in names:
        by_size.setdefault((archives / name).stat().st_size, []).append(name)
    groups = []
    for same in by_size.values():
        if len(same) == 1:
            groups.append(same)
            continue
        by_content = {}
        for name in same:
            hasher = hashlib.sha256()
            with open(archives / name, "rb") as handle:
                for chunk in iter(lambda: handle.read(1 << 20), b""):
                    hasher.update(chunk)
            by_content.setdefault(hasher.digest(), []).append(name)
        groups.extend(by_content.values())
    return groups


def declared_source_names(pending, literal, declared, archives):
    """([declared file names], None) when every one is a restored archive, else (None, reason)."""
    if pending != 1 or (literal is not None and len(declared) != 1):
        return None, "declared_archives_not_applicable"
    for name in declared:
        problem = alias_file_problem(archives, name)
        if problem:
            return None, "declared_" + problem
    return list(declared), None


def alias_source_names(pending, links, choices, reference, literal, archives, declared=None):
    """([restored file names], None) for one unmatched pattern, or (None, reason).

    `pending` is how many distinct patterns of the component are unmatched, `choices` is
    `mapped_archive_choices`, `reference` the glob's mod-name text. Files that are missing,
    unsafe or not archives are dropped; mirrors (identical content) count once. Then:
    a literal basename is paired with the file or link URL that ends in that name; one file
    serves one pattern; otherwise the files whose name (or, for a link that maps to just
    that file, URL slug) contain every token of `reference` are the matches. A wildcard
    pattern really matches all of them, so each is returned; a literal one needs exactly
    one. Anything else stays unresolved with the reason, never guessed.

    `declared` is the reviewed `archive_aliases` file list of the component: it replaces the
    inference, and every listed file must be a restored archive or nothing is aliased.
    """
    if declared is not None:
        return declared_source_names(pending, literal, declared, archives)
    origins = {}
    multi = False
    for link in links:
        names = choices.get(canonical_link(link), ())
        multi = multi or len(names) > 1
        for name in names:
            origins.setdefault(name, []).append((link, len(names) == 1))
    if not origins:
        return None, "no_mapped_archive"
    problems = {name: alias_file_problem(archives, name) for name in origins}
    usable = [name for name in origins if not problems[name]]
    if not usable:
        return None, problems[next(iter(origins))]
    if literal is not None:
        paired = [name for name in usable
                  if name.casefold() == literal.casefold() or any(
                      single and link_basename(link).casefold() == literal.casefold()
                      for link, single in origins[name])]
        if len(paired) == 1:
            return paired, None
    precision = {name: alias_precision(
        reference, [name] + [link_slug(link) for link, single in origins[name] if single])
        for name in usable}
    ordered = sorted(usable, key=lambda name: (-(precision[name] or 0.0), name))
    groups = alias_identical_groups(archives, ordered)
    representatives = sorted((min(group, key=ordered.index) for group in groups), key=ordered.index)
    if len(representatives) == 1 and pending == 1:
        return representatives, None
    strong = [name for name in representatives if precision[name] is not None]
    if strong and (literal is None or len(strong) == 1):
        return strong, None
    return None, "multi_file_map_entry" if multi else "ambiguous_mapped_archives"


def link_alias(source, alias):
    """Hardlink `alias` to `source` (same directory), falling back to a relative symlink."""
    try:
        os.link(source, alias)
        return "hardlink"
    except FileExistsError:
        raise
    except OSError:
        os.symlink(source.name, alias)
        return "symlink"


def alias_archives(converted, archive_map, archives, selected, report, rules=None):
    """Give restored archives names the converted TOML's Extract globs match (TypeScript lanes).

    ModSync.ts guesses archive globs from mod names or URL basenames while cache.py restore
    stores archives under unrelated names, so `validate` finds nothing. For each selected
    component with an Extract source under `<<modDirectory>>` that matches nothing in
    `archives`, the one restored archive its ModLinks map to (`archive_map`) gets a hardlink
    (symlink if linking fails) in `archives` named so the glob matches. converted.toml is
    never changed. Links that cannot be made are recorded in `alias_unresolved`; validate
    then reports the missing download as before.

    The validator reads `{zip,rar,7z}` literally, so a braced glob is only matched by a name
    that ends in that literal group (`Name.{zip,rar,7z}`); it still opens the file by content,
    which is why the source must be a real archive (`alias_file_problem`).

    `rules` is `load_archive_aliases`: a component with a rule takes exactly its declared files,
    each under its own alias name, independent of what the map says.
    """
    aliases, unresolved = [], []
    rules = rules or {}
    report["archive_aliases"] = {"count": 0, "aliases": aliases}
    report["alias_unresolved"] = unresolved
    choices, map_problem = {}, None
    if archive_map is None:
        map_problem = "no_archive_map"
    else:
        try:
            choices = mapped_archive_choices(archive_map.resolve(strict=True))
        except (OSError, ValueError, AttributeError):
            map_problem = "archive_map_unreadable"
            report[ALIAS_FAILED_KEY] = map_problem
    needs = []
    for component in components_of(converted):
        try:
            identity = guid(component.get("Guid"))
        except (Blocked, ValueError, AttributeError):
            continue
        if identity not in selected:
            continue
        missing = [(raw, relative) for raw, relative in extract_patterns(component)
                   if not archive_pattern_matches(
                       archives, [part for part in relative.split("/") if part not in ("", ".")])]
        if missing:
            needs.append((component, identity, missing))
    taken = {name.casefold() for name in os.listdir(archives)}
    created = {}
    for component, identity, missing in needs:
        links = component_links(component)
        name = component.get("Name", component.get("Heading", ""))
        rule = rules.get(identity)
        declared = None
        if rule is not None:
            declared = rule["files"] if rule["heading"] == name else []
        failures = []
        for raw, relative in missing:
            segments = [part for part in relative.split("/") if part not in ("", ".")]
            if not segments or ".." in segments:
                failures.append({"pattern": raw, "reason": "path_escapes_archives_dir"})
                continue
            if len(segments) > 1:
                failures.append({"pattern": raw, "reason": "nested_pattern_not_aliased"})
                continue
            segment = segments[0]
            wildcard = "*" in segment or "?" in segment
            if declared == []:
                failures.append({"pattern": raw, "reason": "declared_heading_mismatch"})
                continue
            source_names, reason = alias_source_names(
                len(missing), links, choices, alias_reference(segment),
                None if wildcard else segment, archives, declared)
            if source_names is None:
                failures.append({"pattern": raw, "reason": reason if rule is not None else map_problem or reason})
                continue
            matcher = glob_regex(segment)
            for source_name in source_names:
                source = archives / source_name
                placed = None
                for candidate in alias_candidates(segment, matcher, alias_stem(name), source_name):
                    if ALIAS_UNSAFE_NAME.search(candidate) or not 0 < len(candidate) <= 255 \
                            or candidate in (".", ".."):
                        break
                    key = candidate.casefold()
                    if key in taken:
                        if not wildcard and created.get(key) == source_name:
                            placed = ""
                            break
                        continue
                    try:
                        method = link_alias(source, archives / candidate)
                    except FileExistsError:
                        taken.add(key)
                        continue
                    except OSError:
                        break
                    taken.add(key)
                    created[key] = source_name
                    record = {"component": name, "component_guid": identity,
                              "alias": candidate, "source": source_name, "method": method}
                    if rule is not None:
                        record["rule"] = "archive_aliases"
                    aliases.append(record)
                    placed = candidate
                    break
                if placed is None:
                    failures.append({"pattern": raw, "reason": "alias_not_created"})
        if failures:
            unresolved.append({"component": name, "component_guid": identity,
                               "reason": failures[0]["reason"], "patterns": failures})
    report["archive_aliases"]["count"] = len(aliases)
