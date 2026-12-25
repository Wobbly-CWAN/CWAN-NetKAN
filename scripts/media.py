#!/usr/bin/env python3
"""Image pipeline for the CWAN catalog.

Subcommands:
  build    convert mod images into out/ (needs Pillow and PyYAML)
  check    validate out/ (stdlib only)
  apply    check, then copy out/ into a CWAN-media checkout (stdlib only)
  prepare  author helper: convert a folder of images the way build would
"""
import argparse
import hashlib
import io
import json
import os
import re
import shutil
import stat
import struct
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import quote, urlsplit

import delist

ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]+")
HASH = r"[0-9a-f]{12}"
ICON_RE = re.compile(rf"icon-{HASH}\.png")
SHOT_RE = re.compile(rf"{HASH}\.jpg")
KREF_RE = re.compile(r"#/ckan/github/([^/]+)/([A-Za-z0-9._-]+)(?:/|$)")

ORG = "Wobbly-CWAN"
USER_AGENT = "CWAN-media-indexer"
TIMEOUT = 30
MAX_BYTES = 25 * 1024 * 1024
MAX_PIXELS = 40_000_000
MAX_SHOTS = 5
ICON_EXTS = ("png", "jpg", "jpeg", "webp", "bmp")
ICON_FORMATS = ["PNG", "JPEG", "WEBP", "BMP"]
SHOT_FORMATS = ICON_FORMATS + ["GIF"]
MAX_SHOT_CANDIDATES = 10
FETCH_DEADLINE = 60
INDEX_CAP = 1024 * 1024
MAX_NEW_PER_MOD = 6
SHOT_EXTS = ("png", "jpg", "jpeg", "webp", "bmp", "gif")
ICON_CAP = 256 * 1024
SHOT_CAP = int(1.5 * 1024 * 1024)
ICON_RECIPE = b"cwan-icon-v1\0"
SHOT_RECIPE = b"cwan-shot-v1\0"
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
JPEG_MAGIC = b"\xff\xd8\xff"


def log(msg):
    print(msg, file=sys.stderr)


# ---------------------------------------------------------------- fetching

class NotFound(Exception):
    """HTTP 404: the thing is absent."""


class EntryRejected(Exception):
    """Too big, or not https: skip this one entry only."""


class Transient(Exception):
    """Any other fetch failure: keep the mod's previous entry."""


class InsecureRedirect(urllib.error.URLError):
    pass


class HttpsOnlyRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if urlsplit(newurl).scheme != "https":
            raise InsecureRedirect(f"redirect to non-https URL refused: {newurl}")
        new = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new is not None and urlsplit(newurl).hostname != urlsplit(req.full_url).hostname:
            new.remove_header("Authorization")
        return new


def build_opener():
    return urllib.request.build_opener(HttpsOnlyRedirectHandler)


def fetch(url, headers=None):
    """GET url over https and return the body. Raises NotFound, EntryRejected or Transient."""
    try:
        parts = urlsplit(url)
        host = parts.hostname
    except ValueError as e:
        raise EntryRejected(f"malformed URL: {url!r}") from e
    if parts.scheme != "https" or not host:
        raise EntryRejected(f"not an https URL: {url}")
    hdrs = {"User-Agent": USER_AGENT}
    hdrs.update(headers or {})
    deadline = time.monotonic() + FETCH_DEADLINE
    try:
        req = urllib.request.Request(url, headers=hdrs)
        with build_opener().open(req, timeout=TIMEOUT) as resp:
            length = resp.headers.get("Content-Length")
            if length and length.isdigit() and int(length) > MAX_BYTES:
                raise EntryRejected(f"too big: {url}")
            chunks, total = [], 0
            while True:
                if time.monotonic() > deadline:
                    raise Transient(f"took longer than {FETCH_DEADLINE} s: {url}")
                chunk = resp.read(65536)
                if not chunk:
                    break
                total += len(chunk)
                if total > MAX_BYTES:
                    raise EntryRejected(f"too big: {url}")
                chunks.append(chunk)
            return b"".join(chunks)
    except (EntryRejected, Transient):
        raise
    except InsecureRedirect as e:
        raise EntryRejected(str(e)) from e
    except urllib.error.HTTPError as e:
        if e.code == 404:
            raise NotFound(url) from e
        raise Transient(f"HTTP {e.code} for {url}") from e
    except ValueError as e:
        raise EntryRejected(f"bad URL {url!r}: {e}") from e
    except OSError as e:
        # URLError, timeouts and TLS errors are OSError subclasses
        raise Transient(f"{type(e).__name__} for {url}: {e}") from e
    except Exception as e:  # http.client.HTTPException and friends
        raise Transient(f"{type(e).__name__} for {url}: {e}") from e


def gh_headers():
    token = os.environ.get("GITHUB_TOKEN")
    h = {"Accept": "application/vnd.github+json"}
    if token:
        h["Authorization"] = f"Bearer {token}"
    return h


def gh_raw_headers():
    h = gh_headers()
    h["Accept"] = "application/vnd.github.raw"
    return h


def gh_list(url):
    """List a contents API directory. None when absent."""
    try:
        body = fetch(url, gh_headers())
    except NotFound:
        return None
    except EntryRejected as e:
        raise Transient(str(e)) from e
    try:
        data = json.loads(body)
    except ValueError as e:
        raise Transient(f"bad JSON from {url}") from e
    return data if isinstance(data, list) else None


# ---------------------------------------------------------- image handling

class ImageRejected(Exception):
    pass


def _ext(name):
    return name.rsplit(".", 1)[-1].lower() if "." in name else ""


def open_guarded(data, formats):
    """Decode the first frame with bomb guards. Returns a loaded PIL image."""
    import warnings
    from PIL import Image

    Image.MAX_IMAGE_PIXELS = MAX_PIXELS
    if len(data) > MAX_BYTES:
        raise ImageRejected("source file over 25 MB")
    with warnings.catch_warnings():
        warnings.simplefilter("error", Image.DecompressionBombWarning)
        im = Image.open(io.BytesIO(data), formats=formats)
        w, h = im.size
        if w * h > MAX_PIXELS:
            raise ImageRejected(f"{w}x{h} is over 40 megapixels")
        im.seek(0)
        im.load()
    return im


def to_srgb(im):
    """Convert an embedded ICC profile to sRGB. On any ImageCms error return the image as is."""
    icc = im.info.get("icc_profile")
    if not icc:
        return im
    from PIL import ImageCms

    try:
        src = ImageCms.ImageCmsProfile(io.BytesIO(icc))
        dst = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB"))
        work = im
        if work.mode in ("P", "PA"):
            work = work.convert("RGBA" if "transparency" in im.info or work.mode == "PA" else "RGB")
        elif work.mode == "LA":
            work = work.convert("RGBA")
        out_mode = "RGBA" if work.mode == "RGBA" else "RGB"
        return ImageCms.profileToProfile(work, src, dst, outputMode=out_mode)
    except Exception as e:  # any ImageCms error: drop the profile
        log(f"  note: dropping unusable ICC profile ({type(e).__name__})")
        return im


def load_normalised(data, formats):
    from PIL import ImageOps

    im = open_guarded(data, formats)
    im = ImageOps.exif_transpose(im)
    if im.mode in ("I", "I;16", "I;16L", "I;16B", "I;16N"):
        im = im.point(lambda v: v / 256).convert("L")
    im = to_srgb(im)
    if "transparency" in im.info:
        im = im.convert("RGBA")
    im.info = {}
    return im


def _has_alpha(im):
    return "A" in im.mode or "transparency" in im.info


def convert_shot(data, quality=85, subsampling=2):
    from PIL import Image

    im = load_normalised(data, SHOT_FORMATS)
    if im.mode not in ("RGB", "RGBA"):
        im = im.convert("RGBA" if _has_alpha(im) else "RGB")
    if im.mode == "RGBA":
        bg = Image.new("RGB", im.size, (255, 255, 255))
        bg.paste(im, mask=im.getchannel("A"))
        im = bg
    im.thumbnail((1280, 720), Image.LANCZOS)
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=quality, optimize=True, progressive=True, subsampling=subsampling)
    return buf.getvalue()


def _square_rgba(im):
    from PIL import Image

    im = im.convert("RGBA")
    w, h = im.size
    s = max(w, h)
    canvas = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    canvas.paste(im, ((s - w) // 2, (s - h) // 2))
    return canvas, min(w, h)


def convert_icon(data, size=128):
    from PIL import Image

    im = load_normalised(data, ICON_FORMATS)
    canvas, short = _square_rgba(im)
    if short < size:
        log(f"  warning: icon is only {short} px on its short side, upscaling to {size}")
    canvas = canvas.resize((size, size), Image.LANCZOS)
    canvas.info = {}
    buf = io.BytesIO()
    canvas.save(buf, "PNG", optimize=True)
    return buf.getvalue()


# ------------------------------------------------------------------- build

def short_hash(recipe, data):
    return hashlib.sha256(recipe + data).hexdigest()[:12]


def load_yaml(path_or_text):
    import yaml

    if isinstance(path_or_text, Path):
        path_or_text = path_or_text.read_text(encoding="utf-8")
    return yaml.safe_load(path_or_text)


def read_local(path):
    def get():
        st = os.lstat(path)
        if not stat.S_ISREG(st.st_mode):
            raise EntryRejected(f"not a regular file: {path}")
        if st.st_size > MAX_BYTES:
            raise EntryRejected(f"too big: {path}")
        with open(path, "rb") as f:
            return f.read()
    return get


def is_real_dir(p):
    try:
        return stat.S_ISDIR(os.lstat(p).st_mode)
    except OSError:
        return False


def local_files(d):
    """Regular files (no symlinks) directly in d, as {name: path}."""
    out = {}
    try:
        names = sorted(os.listdir(d))
    except OSError:
        return out
    for n in names:
        p = os.path.join(d, n)
        try:
            if stat.S_ISREG(os.lstat(p).st_mode):
                out[n] = p
        except OSError:
            pass
    return out


def pick_icon(names):
    """names: iterable of file names. Returns the preferred icon name or None."""
    found = {}
    for n in names:
        base, _, ext = n.rpartition(".")
        if base.lower() == "icon" and ext.lower() in ICON_EXTS:
            found.setdefault(ext.lower(), n)
    for ext in ICON_EXTS:
        if ext in found:
            return found[ext]
    return None


def source_local(mod_dir):
    """Returns (icon_getter, [shot_getters]) or None when the dir has no image files."""
    files = local_files(mod_dir)
    icon_name = pick_icon(files)
    icon = read_local(files[icon_name]) if icon_name else None
    shots = []
    sdir = os.path.join(mod_dir, "screenshots")
    if is_real_dir(sdir):
        sf = local_files(sdir)
        shots = [read_local(sf[n]) for n in sorted(sf) if _ext(n) in SHOT_EXTS]
    loose = [n for n in files if _ext(n) in SHOT_EXTS and n != icon_name]
    if loose:
        log(f"  warning: {', '.join(loose)} directly in media/{os.path.basename(mod_dir)}/ ignored; "
            "screenshots must go in a screenshots/ folder")
    if icon is None and not shots:
        return None
    return icon, shots


def source_links(mod_dir):
    p = os.path.join(mod_dir, "links.yml")
    if not (os.path.lexists(p) and stat.S_ISREG(os.lstat(p).st_mode)):
        return None
    if os.lstat(p).st_size > 1024 * 1024:
        log("  links.yml is over 1 MB, ignoring")
        return None
    try:
        data = load_yaml(Path(p))
    except Exception as e:
        log(f"  links.yml unreadable: {e}")
        return None
    if not isinstance(data, dict):
        return None
    icon = None
    if isinstance(data.get("icon"), str):
        u = data["icon"]
        icon = lambda u=u: fetch(u)
    shots = []
    if isinstance(data.get("screenshots"), list):
        shots = [(lambda u=u: fetch(u)) for u in data["screenshots"] if isinstance(u, str)]
    return icon, shots


def source_github(repo):
    """Returns (icon_getter, [shot_getters]) from the org repo. May raise Transient."""
    base = f"https://api.github.com/repos/{ORG}/{quote(repo)}/contents/"
    root = gh_list(base)
    if root is None:
        return None, []

    def entries(items):
        return {i["name"]: i for i in items
                if isinstance(i, dict) and i.get("type") == "file"
                and isinstance(i.get("name"), str) and isinstance(i.get("url"), str)
                and i["url"].startswith("https://api.github.com/")}

    rootf = entries(root)
    icon = None
    icon_name = pick_icon(rootf)
    if icon_name:
        u = rootf[icon_name]["url"]
        icon = lambda u=u: fetch(u, gh_raw_headers())
    shots = []
    sitems = gh_list(base + "screenshots")
    if sitems:
        sf = entries(sitems)
        shots = [(lambda u=sf[n]["url"]: fetch(u, gh_raw_headers())) for n in sorted(sf) if _ext(n) in SHOT_EXTS]
    return icon, shots


def resolve_source(ident, kref, media_dir):
    """Returns (label, icon_getter, shot_getters)."""
    mod_dir = os.path.join(media_dir, ident)
    if is_real_dir(mod_dir):
        local = source_local(mod_dir)
        if local:
            return ("media", *local)
        links = source_links(mod_dir)
        if links:
            return ("links.yml", *links)
        return ("media (empty)", None, [])
    if isinstance(kref, str):
        m = KREF_RE.match(kref)
        if m and m.group(1).lower() == ORG.lower():
            icon, shots = source_github(m.group(2))
            return ("github", icon, shots)
    return ("none", None, [])


def try_get(getter, what):
    """Run a getter. Absent or rejected entries give None; Transient propagates."""
    try:
        return getter()
    except NotFound:
        log(f"  {what}: not found, skipping")
    except EntryRejected as e:
        log(f"  {what}: skipped ({e})")
    return None


def convert_one(data, kind, ident, existing, writes, what):
    """Returns the relative output path, or None when the image is skipped."""
    if kind == "icon":
        h = short_hash(ICON_RECIPE, data)
        rel, cap, conv = f"{ident}/icon-{h}.png", ICON_CAP, convert_icon
    else:
        h = short_hash(SHOT_RECIPE, data)
        rel, cap, conv = f"{ident}/{h}.jpg", SHOT_CAP, convert_shot
    if rel in writes or os.path.isfile(os.path.join(existing, rel)):
        return rel
    try:
        out = conv(data)
    except Exception as e:
        log(f"  {what}: cannot convert ({type(e).__name__}: {e}), skipping")
        return None
    if len(out) > cap:
        log(f"  {what}: output {len(out)} bytes is over the {cap} byte cap, skipping")
        return None
    writes[rel] = out
    return rel


def process_mod(ident, icon_getter, shot_getters, existing):
    writes, entry = {}, {}
    if icon_getter:
        data = try_get(icon_getter, "icon")
        if data is not None:
            rel = convert_one(data, "icon", ident, existing, writes, "icon")
            if rel:
                entry["icon"] = rel
    shots = []
    for i, getter in enumerate(shot_getters[:MAX_SHOT_CANDIDATES]):
        if len(shots) >= MAX_SHOTS:
            break
        data = try_get(getter, f"screenshot #{i + 1}")
        if data is None:
            continue
        rel = convert_one(data, "shot", ident, existing, writes, f"screenshot #{i + 1}")
        if rel and rel not in shots:
            shots.append(rel)
    if shots:
        entry["screenshots"] = shots
    return entry, writes


def load_existing_index(existing):
    try:
        with open(os.path.join(existing, "index.json"), encoding="utf-8") as f:
            data = json.load(f)
        mods = data["mods"]
        if isinstance(mods, dict):
            return {k: v for k, v in mods.items() if isinstance(v, dict)}
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return {}


# A netkan with x_cwan_il2cpp gets a Game Pass twin (editions.py), <Identifier>-IL2CPP, which has no file in NetKAN/.
# Its images are the same, stored again under its own folder: the client wants folder == identifier.
TWIN_SUFFIX = "-IL2CPP"
TWIN_FLAG_RE = re.compile(r"^x_cwan_il2cpp[ \t]*:(?![ \t]*(?:false|null|~)?[ \t]*$)|^x_cwan_il2cpp[ \t]*:[ \t]*\n[ \t]+\S",
                          re.MULTILINE)  # stdlib only: check and apply run without PyYAML


def twin_ids(netkan_dir):
    """{identifier: twin identifier} for the flagged netkans without a hand-written twin."""
    found = {}
    for p in Path(netkan_dir).glob("*.netkan"):
        try:
            text = p.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        if TWIN_FLAG_RE.search(text) and not p.with_name(f"{p.stem}{TWIN_SUFFIX}.netkan").exists():
            found[p.stem] = p.stem + TWIN_SUFFIX
    return found


def copy_to_twin(ident, twin, entry, existing, out):
    """The twin's index entry: the same images under <twin>/. Returns (entry, number of new files)."""
    n = 0

    def one(rel):
        nonlocal n
        new = f"{twin}/{rel.split('/', 1)[1]}"
        dest = os.path.join(out, new)
        if not os.path.isfile(os.path.join(existing, new)) and not os.path.isfile(dest):
            src = os.path.join(out, rel)
            if not os.path.isfile(src):
                src = os.path.join(existing, rel)
            with open(src, "rb") as f:
                blob = f.read()
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            with open(dest, "wb") as f:
                f.write(blob)
            n += 1
        return new

    copy = {}
    if "icon" in entry:
        copy["icon"] = one(entry["icon"])
    if "screenshots" in entry:
        copy["screenshots"] = [one(r) for r in entry["screenshots"]]
    return copy, n


def cmd_build(args):
    netkan_dir, media_dir, existing, out = args.netkan_dir, args.media_dir, args.existing, args.out
    if os.path.isdir(out) and os.listdir(out):
        log(f"error: --out {out} exists and is not empty")
        return 2
    try:
        stubs = delist.load_stubs(netkan_dir)
    except delist.StubError as e:
        log(f"error: broken delisting stub: {e}")
        return 1
    prev = load_existing_index(existing)
    mods, summary = {}, []
    n_new = 0
    for path in sorted(Path(netkan_dir).glob("*.netkan")):
        if path.stem in stubs:
            log(f"{path.stem}: delisted")
            continue
        try:
            spec = load_yaml(path)
        except Exception as e:
            log(f"skip {path.name}: cannot parse ({e})")
            continue
        ident = spec.get("identifier") if isinstance(spec, dict) else None
        if not isinstance(ident, str) or not ID_RE.fullmatch(ident):
            log(f"skip {path.name}: invalid identifier {ident!r}")
            continue
        if ident in stubs:
            log(f"skip {path.name}: {ident} is delisted")
            continue
        log(f"{ident}:")
        try:
            label, icon_getter, shot_getters = resolve_source(ident, spec.get("$kref"), media_dir)
            entry, writes = process_mod(ident, icon_getter, shot_getters, existing)
        except Transient as e:
            log(f"  warning: {e}; keeping previous entry")
            if ident in prev:
                mods[ident] = prev[ident]
            summary.append((ident, "fetch error, kept previous" if ident in prev else "fetch error, no previous", 0))
            continue
        for rel, blob in writes.items():
            dest = os.path.join(out, rel)
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            with open(dest, "wb") as f:
                f.write(blob)
        n_new += len(writes)
        if entry:
            mods[ident] = entry
        summary.append((ident, f"{label}: icon={'yes' if 'icon' in entry else 'no'} "
                               f"screenshots={len(entry.get('screenshots', []))}", len(writes)))
    for ident, twin in sorted(twin_ids(netkan_dir).items()):
        if ident not in mods:
            continue
        try:
            entry, n = copy_to_twin(ident, twin, mods[ident], existing, out)
        except OSError as e:   # a kept previous entry whose file is gone
            log(f"{twin}: warning: {e}; no images")
            continue
        mods[twin] = entry
        n_new += n
        summary.append((twin, f"copy of {ident}", n))
    os.makedirs(out, exist_ok=True)
    with open(os.path.join(out, "index.json"), "w", encoding="utf-8") as f:
        f.write(canonical_index({"spec": 1, "mods": mods}))
    print("Summary:")
    for ident, text, n in summary:
        print(f"  {ident}: {text}, new files={n}")
    print(f"{len(mods)} mods in index, {n_new} new image files")
    return 0


# ------------------------------------------------------------------- check

BASE_RE = re.compile(r"[0-9a-f]{40}\n?")


def validate_rel_path(rel):
    """Error text for a path under out/, or None when allowed."""
    if rel in ("index.json", "base.txt"):
        return None
    parts = rel.split("/")
    if len(parts) != 2 or not ID_RE.fullmatch(parts[0]):
        return "path not allowed"
    if not (ICON_RE.fullmatch(parts[1]) or SHOT_RE.fullmatch(parts[1])):
        return "file name not allowed"
    return None


def _walk(root):
    """Yield (rel, lstat) for every entry under root, without following symlinks."""
    stack = [""]
    while stack:
        rel_dir = stack.pop()
        with os.scandir(os.path.join(root, rel_dir) if rel_dir else root) as it:
            entries = sorted(it, key=lambda e: e.name)
        for e in entries:
            rel = f"{rel_dir}/{e.name}" if rel_dir else e.name
            st = e.stat(follow_symlinks=False)
            if stat.S_ISDIR(st.st_mode):
                stack.append(rel)
            else:
                yield rel, st


def _is_file(p):
    try:
        return stat.S_ISREG(os.lstat(p).st_mode)
    except OSError:
        return False


def png_size(b):
    if len(b) < 24 or b[12:16] != b"IHDR":
        return None
    return struct.unpack(">II", b[16:24])


def jpeg_size(b):
    """(width, height) from the first SOF0/SOF2 marker, else None."""
    n, i = len(b), 2
    while i < n:
        if b[i] != 0xFF:
            return None
        while i < n and b[i] == 0xFF:
            i += 1
        if i >= n:
            return None
        m = b[i]
        i += 1
        if m == 0x01 or 0xD0 <= m <= 0xD8:
            continue
        if m in (0xD9, 0xDA) or i + 2 > n:
            return None
        length = int.from_bytes(b[i:i + 2], "big")
        if m in (0xC0, 0xC2):
            if i + 7 > n:
                return None
            return int.from_bytes(b[i + 5:i + 7], "big"), int.from_bytes(b[i + 3:i + 5], "big")
        if m in (0xC1, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
            return None
        i += length
    return None


def _strict_pairs(pairs):
    d = {}
    for k, v in pairs:
        if k in d:
            raise ValueError(f"duplicate key {k!r}")
        d[k] = v
    return d


def _no_constant(name):
    raise ValueError(f"{name} is not allowed")


def read_index(path):
    """Parse index.json strictly. Raises ValueError."""
    if os.lstat(path).st_size > INDEX_CAP:
        raise ValueError("over 1 MB")
    with open(path, "rb") as f:
        raw = f.read()
    try:
        return json.loads(raw.decode("utf-8"), object_pairs_hook=_strict_pairs, parse_constant=_no_constant)
    except (RecursionError, UnicodeDecodeError) as e:
        raise ValueError(str(e)) from e


def canonical_index(data):
    return json.dumps(data, sort_keys=True, indent=2) + "\n"


def check_full(out, existing, netkan_ids=None):
    """Returns (errors, parsed_index_or_None, files_to_copy)."""
    errors = []
    if not is_real_dir(out):
        return [f"{out} is not a directory"], None, []
    files = []
    for rel, st in _walk(out):
        if not stat.S_ISREG(st.st_mode):
            errors.append(f"{rel}: not a regular file")
            continue
        err = validate_rel_path(rel)
        if err:
            errors.append(f"{rel}: {err}")
            continue
        if rel == "index.json":
            continue
        with open(os.path.join(out, rel), "rb") as f:
            blob = f.read(SHOT_CAP + 1)
        if rel == "base.txt":
            if not BASE_RE.fullmatch(blob.decode("ascii", "replace")):
                errors.append("base.txt: must be a 40 digit commit id")
            continue
        name = rel.split("/")[1]
        is_icon = bool(ICON_RE.fullmatch(name))
        magic = PNG_MAGIC if is_icon else JPEG_MAGIC
        cap = ICON_CAP if is_icon else SHOT_CAP
        if not blob.startswith(magic):
            errors.append(f"{rel}: wrong magic bytes")
            continue
        if st.st_size > cap:
            errors.append(f"{rel}: {st.st_size} bytes is over the {cap} byte cap")
            continue
        if is_icon:
            size = png_size(blob)
            if size != (128, 128):
                errors.append(f"{rel}: icon must be 128x128, found {size}")
        else:
            size = jpeg_size(blob)
            if not size or not (0 < size[0] <= 1280 and 0 < size[1] <= 720):
                errors.append(f"{rel}: screenshot must fit 1280x720, found {size}")
        files.append(rel)
    idx = os.path.join(out, "index.json")
    if not _is_file(idx):
        return errors + ["index.json missing"], None, files
    try:
        data = read_index(idx)
    except (ValueError, OSError) as e:
        return errors + [f"index.json: cannot parse ({e})"], None, files
    if not isinstance(data, dict) or set(data) != {"spec", "mods"}:
        return errors + ["index.json: top level must have exactly spec and mods"], None, files
    if type(data["spec"]) is not int or data["spec"] != 1:
        errors.append("index.json: spec must be 1")
    if not isinstance(data["mods"], dict):
        return errors + ["index.json: mods must be an object"], None, files

    def present(rel):
        return _is_file(os.path.join(out, rel)) or _is_file(os.path.join(existing, rel))

    referenced = set()
    for ident, val in data["mods"].items():
        if not ID_RE.fullmatch(ident):
            errors.append(f"index.json: bad identifier {ident!r}")
            continue
        if netkan_ids is not None and ident not in netkan_ids:
            errors.append(f"index.json: {ident} has no NetKAN spec")
        if not isinstance(val, dict) or not val or not set(val) <= {"icon", "screenshots"}:
            errors.append(f"index.json: {ident}: value must have icon and/or screenshots only")
            continue
        refs = []
        if "icon" in val:
            if not isinstance(val["icon"], str):
                errors.append(f"index.json: {ident}: icon must be a string")
            else:
                refs.append((val["icon"], ICON_RE, "icon"))
        if "screenshots" in val:
            s = val["screenshots"]
            if not isinstance(s, list) or len(s) > MAX_SHOTS or not all(isinstance(x, str) for x in s):
                errors.append(f"index.json: {ident}: screenshots must be a list of at most {MAX_SHOTS} strings")
            else:
                refs += [(x, SHOT_RE, "screenshot") for x in s]
        for rel, pat, kind in refs:
            parts = rel.split("/")
            if len(parts) != 2 or parts[0] != ident or not pat.fullmatch(parts[1]):
                errors.append(f"index.json: {ident}: bad {kind} path {rel!r}")
            elif not present(rel):
                errors.append(f"index.json: {ident}: {rel} exists neither in out nor in the repo")
            else:
                referenced.add(rel)
    per_mod = {}
    for rel in files:
        if rel not in referenced:
            errors.append(f"{rel}: not referenced by index.json")
        ident = rel.split("/")[0]
        per_mod[ident] = per_mod.get(ident, 0) + 1
    for ident, n in per_mod.items():
        if n > MAX_NEW_PER_MOD:
            errors.append(f"{ident}: {n} new files, at most {MAX_NEW_PER_MOD} allowed")
    return errors, data, files


def check_tree(out, existing, netkan_ids=None):
    return check_full(out, existing, netkan_ids)[0]


def netkan_ids_from(d):
    if not d:
        return None
    return {p.stem for p in Path(d).glob("*.netkan")} | set(twin_ids(d).values())


def cmd_check(args):
    errors = check_tree(args.out, args.existing, netkan_ids_from(args.netkan_dir))
    for e in errors:
        print(f"check: {e}", file=sys.stderr)
    if errors:
        print(f"check failed: {len(errors)} problem(s)", file=sys.stderr)
        return 1
    print("check ok")
    return 0


# ------------------------------------------------------------------- apply

def repo_head(repo):
    import subprocess
    r = subprocess.run(["git", "-C", repo, "rev-parse", "HEAD"], capture_output=True, text=True)
    return r.stdout.strip() if r.returncode == 0 else None


def cmd_apply(args):
    errors, data, files = check_full(args.out, args.repo, netkan_ids_from(args.netkan_dir))
    if errors:
        for e in errors:
            print(f"check: {e}", file=sys.stderr)
        print("apply refused: check failed", file=sys.stderr)
        return 1
    base_file = os.path.join(args.out, "base.txt")
    if os.path.lexists(base_file):
        want = Path(base_file).read_text().strip()
        have = repo_head(args.repo)
        if have != want:
            print(f"apply refused: images were built against CWAN-media {want}, it is now at {have}",
                  file=sys.stderr)
            return 1
    elif args.require_base:
        print("apply refused: base.txt missing", file=sys.stderr)
        return 1
    repo = args.repo
    try:
        stubs = delist.with_twins(delist.load_stubs(args.netkan_dir)) if args.netkan_dir else {}
    except delist.StubError as e:
        print(f"apply refused: broken delisting stub: {e}", file=sys.stderr)
        return 1
    doomed = [d for d in (os.path.join(repo, ident) for ident in stubs) if os.path.lexists(d)]
    for d in doomed:
        if not is_real_dir(d) or not all(_is_file(os.path.join(d, n)) for n in os.listdir(d)):
            print(f"apply refused: {os.path.basename(d)} in the repo is not a plain directory of files",
                  file=sys.stderr)
            return 1
    copy = sorted(files) + ["index.json"]
    # Refuse before copying anything.
    for rel in copy:
        d = os.path.join(repo, os.path.dirname(rel)) if "/" in rel else repo
        if os.path.lexists(d) and not is_real_dir(d):
            print(f"apply refused: {os.path.dirname(rel)} in the repo is not a plain directory", file=sys.stderr)
            return 1
        dest = os.path.join(repo, rel)
        if os.path.islink(dest) or (os.path.lexists(dest) and not _is_file(dest)):
            print(f"apply refused: {rel} in the repo is a symlink or not a regular file", file=sys.stderr)
            return 1
    copied = 0
    for rel in copy:
        dest = os.path.join(repo, rel)
        if rel != "index.json" and os.path.lexists(dest):
            continue  # content-addressed: already there
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        if rel == "index.json":
            blob = canonical_index(data).encode()
        else:
            src_fd = os.open(os.path.join(args.out, rel), os.O_RDONLY | os.O_NOFOLLOW)
            with os.fdopen(src_fd, "rb") as src:
                blob = src.read()
        fd = os.open(dest, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o644)
        with os.fdopen(fd, "wb") as dst:
            dst.write(blob)
        copied += 1
    for d in doomed:
        shutil.rmtree(d)
        print(f"apply: removed {os.path.basename(d)} (delisted)")
    print(f"apply: copied {copied} file(s)")
    return 0


# ----------------------------------------------------------------- prepare

IMG_EXTS = ICON_EXTS + ("gif",)


def cmd_prepare(args):
    from PIL import Image

    src, dst = Path(args.indir), Path(args.outdir)
    files = {p.name: p for p in sorted(src.iterdir()) if p.is_file() and not p.is_symlink()}
    icon_name = pick_icon(files)
    sdir = src / "screenshots"
    if sdir.is_dir():
        shots = [p for p in sorted(sdir.iterdir()) if p.is_file() and not p.is_symlink()]
    else:
        shots = [p for n, p in files.items() if n != icon_name]
    shots = [p for p in shots if _ext(p.name) in SHOT_EXTS]
    dst.mkdir(parents=True, exist_ok=True)
    if icon_name:
        try:
            im = load_normalised(files[icon_name].read_bytes(), ICON_FORMATS)
            canvas, _ = _square_rgba(im)
            canvas.thumbnail((256, 256), Image.LANCZOS)
            canvas.info = {}
            target = dst / "icon.png"
            canvas.save(target, "PNG", optimize=True)
            print(f"icon.png {canvas.size[0]}x{canvas.size[1]} {target.stat().st_size} bytes")
            if min(im.size) < 128:
                print("warning: icon is smaller than 128 px; the catalog will upscale it")
        except Exception as e:
            print(f"icon skipped: {type(e).__name__}: {e}", file=sys.stderr)
    else:
        print("no icon.* found")
    (dst / "screenshots").mkdir(exist_ok=True)
    used = set()
    for p in shots:
        if p.stem in used:
            print(f"{p.name}: another file has the same name, skipping", file=sys.stderr)
            continue
        used.add(p.stem)
        try:
            data = convert_shot(p.read_bytes(), quality=90, subsampling=2)
        except Exception as e:
            print(f"{p.name}: skipped ({type(e).__name__}: {e})", file=sys.stderr)
            continue
        target = dst / "screenshots" / f"{p.stem}.jpg"
        target.write_bytes(data)
        print(f"screenshots/{target.name} {len(data)} bytes")
    if len(used) > MAX_SHOTS:
        print(f"note: only the first {MAX_SHOTS} screenshots by name are published")
    return 0


# --------------------------------------------------------------------- cli

def main(argv=None):
    ap = argparse.ArgumentParser(prog="media.py")
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build")
    b.add_argument("--netkan-dir", required=True)
    b.add_argument("--media-dir", required=True)
    b.add_argument("--existing", required=True)
    b.add_argument("--out", required=True)
    b.set_defaults(fn=cmd_build)
    c = sub.add_parser("check")
    c.add_argument("--out", required=True)
    c.add_argument("--existing", required=True)
    c.add_argument("--netkan-dir")
    c.set_defaults(fn=cmd_check)
    a = sub.add_parser("apply")
    a.add_argument("--out", required=True)
    a.add_argument("--repo", required=True)
    a.add_argument("--netkan-dir")
    a.add_argument("--require-base", action="store_true")
    a.set_defaults(fn=cmd_apply)
    p = sub.add_parser("prepare")
    p.add_argument("indir")
    p.add_argument("outdir")
    p.set_defaults(fn=cmd_prepare)
    args = ap.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
