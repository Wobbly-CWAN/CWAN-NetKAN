#!/usr/bin/env python3
"""Generates the PC Game Pass (-IL2CPP) netkan of mods that opt in with x_cwan_il2cpp (CC0-1.0).

  editions.py expand --netkan-dir NetKAN --out build/NetKAN
  editions.py prune --ckan-dir out
"""
import argparse
import json
import re
import shutil
import sys
from pathlib import Path

import yaml

LOADER_MIN = "6.0.0-be.794-cwan.2"
IL2CPP_TOOLKIT_MIN = "0.4.10"
PAIRED_TOOLKIT = "ModdingToolkit"
RELEASE_FLOORS = {PAIRED_TOOLKIT + "-IL2CPP": IL2CPP_TOOLKIT_MIN}

FLAG = "x_cwan_il2cpp"
SUFFIX = "-IL2CPP"
STEAM_LOADER = {"BepInEx", "WobblyLife-Mono"}
RELATIONSHIPS = ("depends", "recommends", "suggests", "supports", "conflicts")
VERSION_KEYS = ("game_version", "game_version_min", "game_version_max")
KREF_RE = re.compile(r"#/ckan/github/(?P<repo>[^/]+/[^/]+)/asset_match/(?P<prefix>.+?)-\[0-9\](?P<rest>.*)")


class CkanLoader(yaml.SafeLoader):
    """Reads scalars the way CKAN does (Core/Extensions/YamlExtensions.cs), not the way YAML 1.1 does."""


CkanLoader.yaml_implicit_resolvers = {}  # every plain scalar is read as a string first


def _ckan_scalar(loader, node):
    v = loader.construct_scalar(node)
    if v == "null":
        return None  # quoted or not, as CKAN
    if v == "true":
        return True
    if v == "false":
        return False
    if node.style is None and re.fullmatch(r"[+-]?[0-9]+", v) and -2**31 <= int(v) < 2**31:
        return int(v)
    return v


CkanLoader.add_constructor("tag:yaml.org,2002:str", _ckan_scalar)


def load_netkan(path):
    return yaml.load(Path(path).read_text(encoding="utf-8"), Loader=CkanLoader)


class SpecError(Exception):
    pass


def is_stub(spec):
    """A delisting stub. scripts/delist.py checks its format; netkan itself has no status field."""
    return isinstance(spec, dict) and spec.get("status") == "delisted"


class Skip(Exception):
    """No Game Pass entry for this spec; only a warning."""


def version_tuple(v):
    parts = str(v).split(".")
    if not all(re.fullmatch(r"[0-9]+", p) for p in parts):
        raise SpecError(f"{PAIRED_TOOLKIT} bounds must be plain x.y.z versions")
    return tuple(int(p) for p in parts)


def plain_names(entries):
    return [e["name"] for e in entries or [] if "name" in e]


class Catalog:
    def __init__(self, specs):
        self.specs = specs  # identifier -> spec

    def paired(self, name):
        return name in self.specs and FLAG in self.specs[name]

    def delisted(self, name):
        return is_stub(self.specs.get(name))

    def reaches_mono(self, ident, visited=None):
        """True if installing this id needs the Steam loader. An any_of counts only if every alternative does."""
        visited = set() if visited is None else visited
        if ident in visited or ident not in self.specs:
            return False
        visited = visited | {ident}
        return any(self._entry_reaches(e, visited) for e in self.specs[ident].get("depends") or [])

    def _entry_reaches(self, entry, visited):
        if "any_of" in entry:
            return bool(entry["any_of"]) and all(self._entry_reaches(a, visited) for a in entry["any_of"])
        name = entry.get("name")
        return name in STEAM_LOADER or self.reaches_mono(name, visited)

    def hidden_on_game_pass(self, spec):
        """Plain dependencies on paired ids in a spec with no flag that doesn't name the Steam loader itself."""
        names = plain_names(spec.get("depends"))
        if STEAM_LOADER.intersection(names):
            return []
        return [n for n in names if self.paired(n)]


def floor_toolkit(entry):
    for key in ("max_version", "version"):
        if key in entry and version_tuple(entry[key]) < version_tuple(IL2CPP_TOOLKIT_MIN):
            raise SpecError(f"{PAIRED_TOOLKIT} {key} {entry[key]} is below {IL2CPP_TOOLKIT_MIN}, "
                            "the first Game Pass toolkit")
    if "min_version" in entry:
        if version_tuple(entry["min_version"]) < version_tuple(IL2CPP_TOOLKIT_MIN):
            entry["min_version"] = IL2CPP_TOOLKIT_MIN
    elif "version" not in entry:
        entry["min_version"] = IL2CPP_TOOLKIT_MIN


def map_entry(catalog, entry, in_depends, in_any_of):
    """The entry for the Game Pass netkan, or None to drop it."""
    if "any_of" in entry:
        alternatives = [m for m in (map_entry(catalog, a, in_depends, True) for a in entry["any_of"])
                        if m is not None]
        if alternatives:
            return {**entry, "any_of": alternatives}
        if in_depends:
            names = ", ".join(str(a.get("name")) for a in entry["any_of"])
            raise Skip(f"depends on any of {names}, none of which has a Game Pass build")
        return None

    entry = dict(entry)
    name = entry.get("name")
    if name == "BepInEx":
        entry["name"] = "BepInEx" + SUFFIX
        if not {"min_version", "max_version", "version"}.intersection(entry):
            entry["min_version"] = LOADER_MIN
    elif name == "WobblyLife-Mono":
        entry["name"] = "WobblyLife" + SUFFIX
    elif name == "BepInEx-ConfigurationManager":
        if in_depends and not in_any_of:
            raise SpecError("BepInEx-ConfigurationManager has no Game Pass build and is in depends")
        return None
    elif catalog.paired(name):
        entry["name"] = name + SUFFIX
        if name == PAIRED_TOOLKIT:
            floor_toolkit(entry)
    elif catalog.delisted(name):
        # a stub doesn't say whether the mod had a Game Pass build; an entry published earlier stays as it is
        if in_depends and not in_any_of:
            raise Skip(f"depends on {name}, which is delisted")
        return None
    elif catalog.reaches_mono(name):
        if in_depends and not in_any_of:
            raise Skip(f"depends on {name}, which has no Game Pass build")
        return None
    return entry


def twin_of(catalog, spec, netkan_dir):
    """The Game Pass netkan of a flagged spec (rules R1 to R8)."""
    flag = spec[FLAG]
    overrides = {}
    if isinstance(flag, dict):
        unknown = set(flag) - set(VERSION_KEYS) - {"abstract"}
        if unknown:
            raise SpecError(f"unknown {FLAG} key(s): {', '.join(sorted(map(str, unknown)))}")
        overrides = flag
    elif flag is not True:
        raise SpecError(f"{FLAG} must be true or a mapping")

    ident = spec["identifier"]
    if catalog.delisted(ident + SUFFIX):
        raise Skip("it is delisted")  # NetKAN/<Id>-IL2CPP.netkan is a stub: the Steam entry stays
    if ident.endswith(SUFFIX) or (Path(netkan_dir) / f"{ident}{SUFFIX}.netkan").exists():
        raise SpecError(f"{ident}{SUFFIX} can't be generated: the id is taken")
    if "provides" in spec:
        raise SpecError(f"{FLAG} doesn't support provides")
    kref = KREF_RE.fullmatch(str(spec.get("$kref", "")))
    if not kref:
        raise SpecError(f"{FLAG} needs a GitHub asset_match kref of the form <Name>-[0-9]...")
    if not catalog.reaches_mono(ident):
        raise SpecError(f"{FLAG} on a spec that doesn't need the Steam loader; "
                        "a mod with no code writes any_of over both ids itself")

    twin = {k: v for k, v in spec.items() if k != FLAG}
    twin["identifier"] = ident + SUFFIX
    twin["$kref"] = (f"#/ckan/github/{kref['repo']}/asset_match/"
                     f"{kref['prefix']}{SUFFIX}-[0-9]{kref['rest']}")

    for field in RELATIONSHIPS:
        if field not in twin:
            continue
        in_depends = field == "depends"
        mapped = [m for m in (map_entry(catalog, e, in_depends, False) for e in twin[field] or [])
                  if m is not None]
        if mapped:
            twin[field] = mapped
        else:
            del twin[field]

    depends = twin.get("depends", [])
    edition = "WobblyLife" + SUFFIX
    if edition not in plain_names(depends):
        depends = twin["depends"] = depends + [{"name": edition}]

    if any(k in overrides for k in VERSION_KEYS):
        for key in VERSION_KEYS:
            twin.pop(key, None)
    twin.update(overrides)

    if ident != PAIRED_TOOLKIT and PAIRED_TOOLKIT + SUFFIX not in plain_names(depends):
        raise SpecError("Game Pass mods must depend on ModdingToolkit "
                        "(it keeps their saves away from the Xbox cloud saves)")
    return twin


def write_json(path, data):
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def expand(netkan_dir, out):
    out = Path(out)
    if out.exists() and any(out.iterdir()):
        print(f"error: --out {out} exists and is not empty", file=sys.stderr)
        return 2
    out.mkdir(parents=True, exist_ok=True)

    code = 0

    def error(path, message):
        nonlocal code
        code = 1
        print(f"::error file=NetKAN/{path.name}::{message}")

    loaded = []
    for path in sorted(Path(netkan_dir).glob("*.netkan")):
        try:
            spec = load_netkan(path)
            if not isinstance(spec, dict) or not isinstance(spec.get("identifier"), str) \
                    or not re.fullmatch(r"[A-Za-z0-9_.-]+", spec["identifier"]):
                raise SpecError("no usable identifier")
        except Exception as e:
            error(path, f"cannot read: {' '.join(str(e).split())}")
            continue
        loaded.append((path, spec))
    catalog = Catalog({spec["identifier"]: spec for _, spec in loaded})

    for path, spec in loaded:
        try:
            if FLAG not in spec:
                shutil.copyfile(path, out / path.name)
                hidden = catalog.hidden_on_game_pass(spec)
                if hidden:
                    name = hidden[0]
                    print(f"::warning file=NetKAN/{path.name}::{spec['identifier']} is hidden on Game Pass: "
                          f"if it ships no DLL, depend on any_of [{name}, {name}{SUFFIX}]")
                continue
            steam = {k: v for k, v in spec.items() if k != FLAG}
            try:
                twin = twin_of(catalog, spec, netkan_dir)
            except Skip as skip:
                print(f"::warning file=NetKAN/{path.name}::{spec['identifier']}{SUFFIX} not generated: {skip}")
                twin = None
            write_json(out / path.name, steam)
            if twin:
                write_json(out / f"{twin['identifier']}.netkan", twin)
        except SpecError as e:
            error(path, str(e))
        except Exception as e:  # a malformed spec must not stop the others
            error(path, f"cannot expand: {type(e).__name__}: {e}")
    return code


def prune(ckan_dir):
    code = 0
    for path in sorted(Path(ckan_dir).glob("*.ckan")):
        try:
            data = json.loads(path.read_text(encoding="utf-8-sig"))
            ident, version = data["identifier"], str(data["version"])
            floor = RELEASE_FLOORS.get(ident)
            if floor is None:
                continue
            version = version.removeprefix("v")
            if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version):
                raise ValueError(f"{ident} version {version} is not x.y.z")
        except Exception as e:
            path.unlink()
            code = 1
            print(f"::error::pruned {path.name}: cannot check it against the Game Pass floor: {e}")
            continue
        if version_tuple(version) < version_tuple(floor):
            path.unlink()
            print(f"::warning::pruned {path.name}: {ident} {version} is below the Game Pass floor {floor} "
                  "(D102: older toolkits can write Xbox cloud saves)")
    return code


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    p = commands.add_parser("expand")
    p.add_argument("--netkan-dir", required=True)
    p.add_argument("--out", required=True)
    p = commands.add_parser("prune")
    p.add_argument("--ckan-dir", required=True)
    args = parser.parse_args(argv)
    if args.command == "expand":
        return expand(args.netkan_dir, args.out)
    return prune(args.ckan_dir)


if __name__ == "__main__":
    sys.exit(main())
