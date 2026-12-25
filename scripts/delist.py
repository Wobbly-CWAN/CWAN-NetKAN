#!/usr/bin/env python3
"""Delisting: a mod's .netkan is replaced by a short stub.

Subcommands:
  list   print the delisted identifiers (stdlib only)
  apply  remove delisted mods from a CWAN-meta checkout, write delisted.json (stdlib only)
  mark   maintainer helper: turn a mod's .netkan into a stub (stdlib only)
  check  validate a pull request against the base commit (needs PyYAML)
"""
import argparse
import datetime
import json
import os
import re
import shutil
import stat
import sys
from pathlib import Path

ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]+")
STUB_RE = re.compile(r"""^status:\s*['"]?delisted['"]?\s*(#.*)?$""")
# netkan has none of these fields, so any of them means somebody meant to write a stub
INTENT_RE = re.compile(r"""^['"]?(status|reason|since)['"]?\s*:""", re.IGNORECASE)
LINE_RE = re.compile(r"([A-Za-z_]+):(.*)")
VALUE_RE = re.compile(r"""\s*(?:'([^'"]*)'|"([^'"]*)"|([^'"\s#]*))(?:\s+#.*|\s*)""")
KEYS = ("identifier", "status", "reason", "since")
REASONS = ("author", "harmful")
TWIN = "-IL2CPP"
REPO = Path(__file__).resolve().parent.parent


class StubError(Exception):
    pass


def parse_stub(text, stem=None):
    """The stub as a dict, or None for an ordinary netkan. Raises StubError for a broken stub."""
    lines = text.lstrip("\ufeff").splitlines()
    if not any(STUB_RE.match(l) or INTENT_RE.match(l) for l in lines):
        return None
    stub = {}
    for number, line in enumerate(lines, 1):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        m = LINE_RE.fullmatch(line.rstrip())
        v = VALUE_RE.fullmatch(m.group(2)) if m else None
        if not v or m.group(1) not in KEYS:
            raise StubError(f"line {number}: a delisting stub may only hold {', '.join(KEYS)}")
        key = m.group(1)
        if key in stub:
            raise StubError(f"line {number}: {key} appears twice")
        stub[key] = next(g for g in v.groups() if g is not None)
    if stub.get("status") != "delisted":
        raise StubError("status must be 'delisted'")
    ident = stub.get("identifier", "")
    if not ID_RE.fullmatch(ident):
        raise StubError(f"missing or invalid identifier {ident!r}")
    if stem is not None and ident != stem:
        raise StubError(f"identifier {ident!r} differs from the file name {stem!r}")
    stub.setdefault("reason", "author")
    if stub["reason"] not in REASONS:
        raise StubError(f"reason must be {' or '.join(REASONS)}, not {stub['reason']!r}")
    if "since" in stub:
        try:
            ok = re.fullmatch(r"\d{4}-\d{2}-\d{2}", stub["since"]) and datetime.date.fromisoformat(stub["since"])
        except ValueError:
            ok = False
        if not ok:
            raise StubError(f"since must be YYYY-MM-DD, not {stub['since']!r}")
    return stub


def read_stub(path):
    try:
        text = Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError as e:
        raise StubError(f"cannot read: {e}") from e
    return parse_stub(text, Path(path).stem)


def netkan_files(netkan_dir):
    if not os.path.isdir(netkan_dir):
        raise StubError(f"{netkan_dir} is not a directory")
    return sorted(Path(netkan_dir).glob("*.netkan"))


def load_stubs(netkan_dir):
    """{identifier: stub} for every stub. Raises StubError naming all the broken ones."""
    stubs, errors = {}, []
    for path in netkan_files(netkan_dir):
        try:
            stub = read_stub(path)
        except StubError as e:
            errors.append(f"{path.name}: {e}")
            continue
        if stub:
            stubs[path.stem] = stub
    if errors:
        raise StubError("; ".join(errors))
    return stubs


def with_twins(stubs):
    """Delisting X delists its Game Pass twin X-IL2CPP too (scripts/editions.py generates it, so it has no file here)."""
    twins = {i + TWIN: s for i, s in stubs.items() if not i.endswith(TWIN)}
    return {**twins, **stubs}


def _mode(path):
    try:
        return os.lstat(path).st_mode
    except FileNotFoundError:
        return None


def cmd_list(args):
    for ident in with_twins(load_stubs(args.netkan_dir)):
        print(ident)
    return 0


def cmd_apply(args):
    stubs = with_twins(load_stubs(args.netkan_dir))
    meta = Path(args.meta)
    if not meta.is_dir():
        raise StubError(f"{meta} is not a directory")
    # Look at everything before changing anything.
    doomed, folders = [], []
    for ident in stubs:
        folder = meta / ident
        mode = _mode(folder)
        if mode is None:
            continue
        if not stat.S_ISDIR(mode):
            raise StubError(f"{folder} is not a plain directory")
        for ckan in sorted(folder.glob("*.ckan")):
            if not stat.S_ISREG(_mode(ckan)):
                raise StubError(f"{ckan} is not a regular file")
            doomed.append(ckan)
        folders.append(folder)
    out = meta / "delisted.json"
    if _mode(out) is not None and not stat.S_ISREG(_mode(out)):
        raise StubError(f"{out} is not a regular file")
    for ckan in doomed:
        ckan.unlink()
        print(f"removed {ckan.parent.name}/{ckan.name}")
    for folder in folders:
        if not any(folder.iterdir()):
            folder.rmdir()
    mods = {i: {k: s[k] for k in ("status", "reason", "since") if k in s} for i, s in stubs.items()}
    out.write_text(json.dumps({"spec": 1, "mods": mods}, sort_keys=True, indent=2) + "\n",
                   encoding="utf-8", newline="\n")
    print(f"delisted.json: {len(mods)} mod(s)")
    return 0


def _names(rels):
    """Identifiers named by a netkan relationship list, any_of included."""
    for rel in rels if isinstance(rels, list) else []:
        if isinstance(rel, dict):
            if isinstance(rel.get("name"), str):
                yield rel["name"]
            yield from _names(rel.get("any_of"))


def dependents(netkan_dir, ident):
    """Files that name ident under depends. Reads just enough YAML or JSON to do without PyYAML."""
    found = []
    name_re = re.compile(rf"""\bname['"]?\s*:\s*['"]?{re.escape(ident)}(?![A-Za-z0-9-])""")
    for path in netkan_files(netkan_dir):
        text = path.read_text(encoding="utf-8", errors="replace")
        try:
            spec = json.loads(text)
            hit = ident in _names(spec.get("depends"))
        except (ValueError, AttributeError):
            inside, hit = False, False
            for line in text.splitlines():
                if line and line[0] not in " \t-#":
                    inside = line.startswith("depends:")
                if inside and name_re.search(line.split("#")[0]):
                    hit = True
        if hit and path.stem != ident:
            found.append(path.stem)
    return found


def cmd_mark(args):
    if not ID_RE.fullmatch(args.identifier):
        raise StubError(f"invalid identifier {args.identifier!r}")
    path = Path(args.netkan_dir) / f"{args.identifier}.netkan"
    mode = _mode(path)
    if mode is None or not stat.S_ISREG(mode):
        raise StubError(f"{path} not found (identifiers are case sensitive)")
    images = Path(args.media_dir) / args.identifier
    mode = _mode(images)
    if mode is not None and not stat.S_ISDIR(mode):
        raise StubError(f"{images} is not a plain directory")
    path.write_text(f"identifier: {args.identifier}\nstatus: delisted\nreason: {args.reason}\n"
                    f"since: {datetime.date.today().isoformat()}\n", encoding="utf-8", newline="\n")
    print(f"wrote {path}")
    if mode is not None:
        shutil.rmtree(images)
        print(f"deleted {images}")
    names = dependents(args.netkan_dir, args.identifier)
    print(f"mods that depend on it: {', '.join(names) if names else 'none'}")
    return 0


def cmd_check(args):
    import yaml

    errors, warnings, stubs, specs = [], [], set(), {}
    by_case = {}
    for path in netkan_files(args.netkan_dir):
        by_case.setdefault(path.stem.lower(), []).append(path.name)
        try:
            stub = read_stub(path)
        except StubError as e:
            errors.append((path.name, str(e)))
            continue
        if stub:
            stubs.add(path.stem)
            continue
        try:
            spec = yaml.safe_load(path.read_text(encoding="utf-8"))
        except Exception as e:
            errors.append((path.name, f"cannot parse ({type(e).__name__})"))
            continue
        if isinstance(spec, dict):
            specs[path.stem] = spec
    for names in by_case.values():
        if len(names) > 1:
            errors.append((names[0], f"these differ only in case: {', '.join(names)}"))
    for stem, spec in specs.items():
        provides = spec.get("provides")
        for name in provides if isinstance(provides, list) else []:
            if name in stubs:
                errors.append((f"{stem}.netkan", f"provides {name}, which is delisted"))
        for name in sorted(set(_names(spec.get("depends"))) & stubs):
            warnings.append((f"{stem}.netkan", f"{stem} depends on {name}, which is delisted"))
    was_listed = set()
    for path in netkan_files(Path(args.base) / "NetKAN"):
        try:
            was_stub = read_stub(path) is not None
        except StubError:
            was_stub = True
        if not was_stub:
            was_listed.add(path.stem)
        now = Path(args.netkan_dir) / path.name
        if was_stub and path.stem not in stubs:
            # a stub that is broken now is already an error above
            if not any(name == path.name for name, _ in errors):
                what = "" if now.exists() else " Its file was removed, which frees the identifier."
                warnings.append((path.name, f"{path.stem} was delisted. Only its author may relist it.{what}"))
    for stem in sorted(stubs):
        what = "This delists" if stem in was_listed else "This adds a stub for"
        if stem in was_listed or not (Path(args.base) / "NetKAN" / f"{stem}.netkan").exists():
            warnings.append((f"{stem}.netkan", f"{what} {stem}. Merge only if its author asked, or it is harmful."))
    for name, text in warnings:
        print(f"::warning file=NetKAN/{name}::{text}")
    for name, text in errors:
        print(f"::error file=NetKAN/{name}::{text}")
    print(f"delisting check: {len(errors)} error(s), {len(warnings)} warning(s)")
    return 1 if errors else 0


def main(argv=None):
    ap = argparse.ArgumentParser(prog="delist.py")
    sub = ap.add_subparsers(dest="cmd", required=True)
    l = sub.add_parser("list")
    l.add_argument("--netkan-dir", required=True)
    l.set_defaults(fn=cmd_list)
    a = sub.add_parser("apply")
    a.add_argument("--netkan-dir", required=True)
    a.add_argument("--meta", required=True)
    a.set_defaults(fn=cmd_apply)
    m = sub.add_parser("mark")
    m.add_argument("identifier")
    m.add_argument("--reason", choices=REASONS, default="author")
    m.add_argument("--netkan-dir", default=str(REPO / "NetKAN"))
    m.add_argument("--media-dir", default=str(REPO / "media"))
    m.set_defaults(fn=cmd_mark)
    c = sub.add_parser("check")
    c.add_argument("--netkan-dir", required=True)
    c.add_argument("--base", required=True)
    c.set_defaults(fn=cmd_check)
    args = ap.parse_args(argv)
    try:
        return args.fn(args)
    except StubError as e:
        print(f"::error::delisting: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
