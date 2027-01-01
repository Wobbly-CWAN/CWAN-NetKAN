#!/usr/bin/env python3
"""Keeps a published version's entry as it is where players' CWAN would notice a change (CC0-1.0).

  published.py keep --ckan-dir out --meta meta [--allow "MapOverlay=0.3.0 ..."] [--summary FILE]

CWAN offers an "update" to the same version if one of these fields of an installed mod's entry
changed (CkanModule.MetadataEquals), and CWAN 1.36.5-cwan.13 and older never get rid of it.
Exit codes: 0 fine (also with kept fields), 3 somebody has to look, anything else a crash.
"""
import argparse
import json
import re
import sys
from pathlib import Path

RELATIONSHIPS = ("depends", "recommends", "conflicts")
FILE_FIELDS = ("download", "download_size", "download_hash", "download_content_type",
               "install_size", "release_date")
LISTS = ("filter", "filter_regexp", "include_only", "include_only_regexp")


def relation(entry):
    if "any_of" in entry:
        return {"any_of": [relation(e) for e in entry["any_of"]]}  # CWAN minds the order here
    return {k: str(entry[k]) for k in ("name", "version", "min_version", "max_version")
            if entry.get(k) is not None}


def relations(entries):
    return None if entries is None else sorted(json.dumps(relation(e), sort_keys=True) for e in entries)


def stanza(s):
    return {k: [v] if k in LISTS and isinstance(v, str) else v for k, v in s.items() if v is not None}


def same_hash(a, b):
    a, b = a or {}, b or {}
    return all(a[k].upper() == b[k].upper() for k in ("sha256", "sha1") if a.get(k) and b.get(k))


def changed_fields(old, new):
    """The fields that CWAN compares and that differ."""
    def differs(field, read):
        return [field] if read(old.get(field)) != read(new.get(field)) else []

    changed = differs("install", lambda v: v and [stanza(s) for s in v])
    changed += differs("install_size", lambda v: v or 0)
    if not same_hash(old.get("download_hash"), new.get("download_hash")):
        changed.append("download_hash")
    for field in RELATIONSHIPS:
        changed += differs(field, relations)
    changed += differs("replaced_by", lambda v: v and relation(v))
    changed += differs("provides", lambda v: None if v is None else sorted([v] if isinstance(v, str) else v))
    return changed


def spec_number(entry):
    return [int(n) for n in re.findall(r"[0-9]+", str(entry.get("spec_version", 1)))]


def with_published(old, new, changed):
    """The new entry with the published values of the changed fields."""
    fields = set(changed)
    if "download_hash" in fields:
        fields.update(FILE_FIELDS)
    merged = {k: old[k] if k in fields else v for k, v in new.items() if k not in fields or k in old}
    merged.update({k: old[k] for k in fields if k in old})
    if spec_number(old) > spec_number(new):
        merged["spec_version"] = old["spec_version"]
    return merged


def parse_allow(text):
    allowed = text.split()
    for a in allowed:
        if not re.fullmatch(r"[A-Za-z0-9_.-]+=[^\s=]+", a):
            raise ValueError(f"bad allow_change value {a!r}, write <Identifier>=<version>")
    return set(allowed)


def keep(ckan_dir, meta, allow="", summary=None):
    try:
        allowed = parse_allow(allow)
    except ValueError as e:
        print(f"::error::{e}")
        for path in Path(ckan_dir).glob("*.ckan"):
            path.unlink()
        return 3
    code, lines = 0, []
    for path in sorted(Path(ckan_dir).glob("*.ckan")):
        try:
            new = json.loads(path.read_text(encoding="utf-8-sig"))
            ident, version = new["identifier"], str(new["version"])
            published = Path(meta) / ident / path.name
            if not published.exists():
                continue
            old = json.loads(published.read_text(encoding="utf-8-sig"))
            changed = changed_fields(old, new)
            if not changed:
                continue
            what = f"{ident} {version}: {', '.join(changed)}"
            if f"{ident}={version}" in allowed:
                lines.append(f"Changed on request: {what}")
                print(f"::warning::{lines[-1]}")
                continue
            path.write_text(json.dumps(with_published(old, new, changed), indent=4, ensure_ascii=False) + "\n",
                            encoding="utf-8")
            if "download_hash" in changed:
                code = 3
                lines.append(f"The zip of {ident} {version} was replaced. The catalog still has the old one's "
                             "checksum, so nobody can install it now. Put the old zip back or release a new version.")
                print(f"::error::{lines[-1]}")
            else:
                lines.append(f"Kept as published: {what}. Players get the change with the next release.")
                print(f"::warning::{lines[-1]}")
        except Exception as e:  # never publish what couldn't be compared
            path.unlink()
            code = 3
            print(f"::error::{path.name} not published, cannot compare it with the published entry: "
                  f"{type(e).__name__}: {' '.join(str(e).split())}")
    if summary and lines:
        with open(summary, "a", encoding="utf-8") as f:
            f.writelines(f"- {line}\n" for line in lines)
    return code


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    p = commands.add_parser("keep")
    p.add_argument("--ckan-dir", required=True)
    p.add_argument("--meta", required=True)
    p.add_argument("--allow", default="")
    p.add_argument("--summary")
    args = parser.parse_args(argv)
    return keep(args.ckan_dir, args.meta, args.allow, args.summary)


if __name__ == "__main__":
    sys.exit(main())
