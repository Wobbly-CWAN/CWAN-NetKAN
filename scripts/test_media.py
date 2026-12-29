import io
import json
import os
import sys
import socket
import ssl
import struct
import threading
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest
from PIL import Image, ImageCms

sys.path.insert(0, os.path.dirname(__file__))
import media  # noqa: E402



def make_rgb_profile():
    """A small matrix/TRC RGB profile with Adobe RGB (1998) primaries, built in code."""
    def s15(v):
        return struct.pack(">i", round(v * 65536))

    def xyz(x, y, z):
        return b"XYZ \0\0\0\0" + s15(x) + s15(y) + s15(z)

    def text(t):
        return b"text\0\0\0\0" + t + b"\0"

    desc_txt = b"Test wide RGB\0"
    desc = (b"desc\0\0\0\0" + struct.pack(">I", len(desc_txt)) + desc_txt
            + b"\0" * 8 + b"\0" * 2 + b"\0" + b"\0" * 67)
    trc = b"curv\0\0\0\0" + struct.pack(">I", 1) + struct.pack(">H", 563)  # gamma 2.19921875
    tags = [
        (b"desc", desc), (b"cprt", text(b"CC0")),
        (b"wtpt", xyz(0.9642, 1.0, 0.8249)),
        (b"rXYZ", xyz(0.60974, 0.31111, 0.01947)),
        (b"gXYZ", xyz(0.20528, 0.62567, 0.06087)),
        (b"bXYZ", xyz(0.14919, 0.06322, 0.74457)),
        (b"rTRC", trc), (b"gTRC", trc), (b"bTRC", trc),
    ]
    off = 128 + 4 + 12 * len(tags)
    table, body = b"", b""
    for sig, data in tags:
        pad = data + b"\0" * (-len(data) % 4)
        table += sig + struct.pack(">II", off + len(body), len(data))
        body += pad
    header = bytearray(128)
    header[8:12] = struct.pack(">I", 0x02100000)
    header[12:16] = b"mntr"
    header[16:20] = b"RGB "
    header[20:24] = b"XYZ "
    header[36:40] = b"acsp"
    header[68:80] = s15(0.9642) + s15(1.0) + s15(0.8249)
    out = bytes(header) + struct.pack(">I", len(tags)) + table + body
    return struct.pack(">I", len(out)) + out[4:]


WIDE_ICC = make_rgb_profile()


# ---------------------------------------------------------------- helpers

def png(size=(64, 48), color=(200, 30, 30), mode="RGB", **kw):
    im = Image.new(mode, size, color)
    b = io.BytesIO()
    im.save(b, "PNG", **kw)
    return b.getvalue()


def jpeg_with_meta(orientation=None, gps=True, icc=None):
    im = Image.new("RGB", (200, 100), (10, 120, 200))
    ex = Image.Exif()
    ex[0x010F] = "TestCam"
    if orientation:
        ex[0x0112] = orientation
    if gps:
        ex.get_ifd(0x8825)[1] = "N"
        ex.get_ifd(0x8825)[2] = (50.0, 5.0, 3.0)
    b = io.BytesIO()
    kw = {"exif": ex}
    if icc:
        kw["icc_profile"] = icc
    im.save(b, "JPEG", **kw)
    return b.getvalue()


def bomb(pixels_w, pixels_h):
    im = Image.new("1", (pixels_w, pixels_h), 0)
    b = io.BytesIO()
    im.save(b, "PNG", optimize=False)
    return b.getvalue()


def write_netkan(d, ident, kref="#/ckan/github/Wobbly-CWAN/Repo/asset_match/x"):
    Path(d).mkdir(exist_ok=True)
    (Path(d) / f"{ident}.netkan").write_text(f"identifier: {ident}\n$kref: '{kref}'\n")


class Remote:
    """Stand-in for the network. url -> bytes | exception instance."""

    def __init__(self):
        self.files = {}
        self.calls = []
        self.headers = {}

    def __call__(self, url, headers=None):
        self.calls.append(url)
        self.headers[url] = headers
        if not url.startswith("https://"):
            raise media.EntryRejected(url)
        v = self.files.get(url, media.NotFound(url))
        if isinstance(v, Exception):
            raise v
        return v

    def repo(self, repo, root_files, shots=None):
        base = f"https://api.github.com/repos/Wobbly-CWAN/{repo}/contents/"
        def listing(files, prefix):
            items = []
            for name, data in files.items():
                u = f"{base}{prefix}{name}"
                self.files[u] = data
                items.append({"name": name, "type": "file", "url": u,
                              "download_url": f"https://raw.example/{repo}/{prefix}{name}"})
            return json.dumps(items).encode()
        extra = [{"name": "screenshots", "type": "dir", "url": base + "screenshots", "download_url": None}] \
            if shots is not None else []
        self.files[base] = json.dumps(json.loads(listing(root_files, "")) + extra).encode()
        if shots is not None:
            self.files[base + "screenshots"] = listing(shots, "screenshots/")


@pytest.fixture
def remote(monkeypatch):
    r = Remote()
    monkeypatch.setattr(media, "fetch", r)
    return r


@pytest.fixture
def env(tmp_path):
    class E:
        netkan = tmp_path / "NetKAN"
        media = tmp_path / "media"
        existing = tmp_path / "existing"
        out = tmp_path / "out"

        def build(self, out=None):
            out = out or self.out
            rc = media.main(["build", "--netkan-dir", str(self.netkan), "--media-dir", str(self.media),
                             "--existing", str(self.existing), "--out", str(out)])
            assert rc == 0
            return json.loads((Path(out) / "index.json").read_text())

        def apply(self):
            return media.main(["apply", "--out", str(self.out), "--repo", str(self.existing)])
    e = E()
    e.media.mkdir()
    e.existing.mkdir()
    return e


def files_under(d):
    return sorted(str(p.relative_to(d)) for p in Path(d).rglob("*") if p.is_file())


# ----------------------------------------------------- conversions (unit)

def test_wide_png_fits_and_is_clean():
    out = media.convert_shot(png((3440, 1440), mode="RGBA"))
    im = Image.open(io.BytesIO(out))
    assert im.format == "JPEG" and im.size[0] <= 1280 and im.size[1] <= 720
    assert im.size == (1280, 536)


def test_never_enlarges_and_1x1():
    im = Image.open(io.BytesIO(media.convert_shot(png((300, 200)))))
    assert im.size == (300, 200)
    im = Image.open(io.BytesIO(media.convert_shot(png((1, 1)))))
    assert im.size == (1, 1)


def test_webp_input():
    b = io.BytesIO()
    Image.new("RGB", (900, 900), (1, 2, 3)).save(b, "WEBP")
    im = Image.open(io.BytesIO(media.convert_shot(b.getvalue())))
    assert im.size == (720, 720)


def test_exif_gps_stripped_and_orientation_applied():
    data = jpeg_with_meta(orientation=6, gps=True)
    assert Image.open(io.BytesIO(data)).getexif().get_ifd(0x8825)
    im = Image.open(io.BytesIO(media.convert_shot(data)))
    assert im.size == (100, 200)  # 200x100 rotated by orientation 6
    assert im.getexif() == {} and not im.getexif().get_ifd(0x8825)
    assert b"TestCam" not in media.convert_shot(data)


def test_alpha_composited_on_white():
    im = Image.new("RGBA", (10, 10), (0, 0, 0, 0))
    b = io.BytesIO()
    im.save(b, "PNG")
    out = Image.open(io.BytesIO(media.convert_shot(b.getvalue())))
    assert out.getpixel((5, 5))[0] > 250


def test_lab_icc_removed_no_crash():
    lab = ImageCms.ImageCmsProfile(ImageCms.createProfile("LAB")).tobytes()
    out = media.convert_shot(jpeg_with_meta(icc=lab))
    assert "icc_profile" not in Image.open(io.BytesIO(out)).info


def test_wide_gamut_profile_converted_to_srgb():
    color = (120, 160, 90)
    b = io.BytesIO()
    Image.new("RGB", (64, 64), color).save(b, "PNG", icc_profile=WIDE_ICC)
    src = Image.open(io.BytesIO(b.getvalue()))
    expected = ImageCms.profileToProfile(
        src.convert("RGB"), ImageCms.ImageCmsProfile(io.BytesIO(WIDE_ICC)),
        ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")), outputMode="RGB").getpixel((10, 10))
    assert max(abs(a - c) for a, c in zip(expected, color)) > 5   # the profile really changes the colour
    out = Image.open(io.BytesIO(media.convert_shot(b.getvalue())))
    assert "icc_profile" not in out.info
    assert all(abs(a - c) <= 2 for a, c in zip(out.getpixel((10, 10)), expected))
    icon = Image.open(io.BytesIO(media.convert_icon(b.getvalue())))
    assert "icc_profile" not in icon.info
    assert all(abs(a - c) <= 2 for a, c in zip(icon.getpixel((64, 64))[:3], expected))


def test_animated_gif_first_frame():
    colors = [(255, 0, 0), (0, 255, 0), (0, 0, 255)]
    frames = [Image.new("RGB", (50, 50), c).convert("P", palette=Image.ADAPTIVE) for c in colors]
    b = io.BytesIO()
    frames[0].save(b, "GIF", save_all=True, append_images=frames[1:])
    assert Image.open(io.BytesIO(b.getvalue())).n_frames == 3
    im = Image.open(io.BytesIO(media.convert_shot(b.getvalue())))
    r, g, bl = im.getpixel((25, 25))
    assert im.size == (50, 50) and r > 220 and g < 40 and bl < 40


def test_icon_non_square_pads_to_128_rgba():
    ex = Image.Exif()
    ex[0x010F] = "TestCam"
    src = png((300, 100), color=(255, 0, 0), exif=ex, icc_profile=WIDE_ICC)
    assert "exif" in Image.open(io.BytesIO(src)).info
    data = media.convert_icon(src)
    im = Image.open(io.BytesIO(data))
    assert im.size == (128, 128) and im.mode == "RGBA" and im.format == "PNG"
    assert im.getpixel((64, 2))[3] == 0      # transparent padding at top
    assert im.getpixel((64, 64))[3] == 255   # content in the middle
    assert not im.info.get("icc_profile") and "exif" not in im.info
    assert b"TestCam" not in data


def test_icon_small_is_upscaled():
    im = Image.open(io.BytesIO(media.convert_icon(png((32, 32)))))
    assert im.size == (128, 128)


@pytest.mark.parametrize("size", [(8000, 7500), (10000, 10000)])
def test_bombs_rejected(size):
    data = bomb(*size)
    assert len(data) < 5_000_000
    errs = (Image.DecompressionBombError, Image.DecompressionBombWarning, media.ImageRejected)
    with pytest.raises(errs):
        media.convert_shot(data)
    with pytest.raises(errs):
        media.convert_icon(data)


def test_oversize_source_rejected():
    with pytest.raises(media.ImageRejected):
        media.open_guarded(b"\0" * (media.MAX_BYTES + 1), media.SHOT_FORMATS)


def test_corrupt_image_rejected():
    with pytest.raises(Image.UnidentifiedImageError):
        media.convert_shot(b"not an image")


# ------------------------------------------------------------ build (e2e)

def test_github_source_end_to_end(env, remote):
    write_netkan(env.netkan, "Mod")
    shots = {f"s{i}.png": png((400 + i, 300)) for i in range(7)}
    shots["README.md"] = b"# hi"
    shots["bomb.png"] = bomb(8000, 7500)
    remote.repo("Repo", {"icon.png": png((300, 100)), "README.md": b"x"}, shots)
    idx = env.build()
    e = idx["mods"]["Mod"]
    assert e["icon"].startswith("Mod/icon-") and len(e["screenshots"]) == 5
    names = []
    for rel in e["screenshots"]:
        im = Image.open(env.out / rel)
        assert im.format == "JPEG"
        names.append(im.size[0])
    assert names == [400, 401, 402, 403, 404]   # name order: bomb.png sorts first and is skipped
    assert media.main(["check", "--out", str(env.out), "--existing", str(env.existing)]) == 0


def test_idempotent(env, remote):
    write_netkan(env.netkan, "Mod")
    remote.repo("Repo", {"icon.png": png((128, 128))}, {"a.png": png((500, 500)), "b.jpg": jpeg_with_meta()})
    first = env.build()
    assert env.apply() == 0
    out2 = env.out.parent / "out2"
    second = env.build(out2)
    assert files_under(out2) == ["index.json"]
    assert (out2 / "index.json").read_text() == (env.existing / "index.json").read_text()
    assert first == second


def test_game_pass_twin_gets_its_own_copies(env, remote):
    write_netkan(env.netkan, "Mod")
    with open(env.netkan / "Mod.netkan", "a") as f:
        f.write("x_cwan_il2cpp:\n  game_version_min: '1.2'\n")
    write_netkan(env.netkan, "Plain")
    remote.repo("Repo", {"icon.png": png((128, 128))}, {"s.png": png((400, 300))})
    mods = env.build()["mods"]
    assert set(mods) == {"Mod", "Mod-IL2CPP", "Plain"}
    mod, twin = mods["Mod"], mods["Mod-IL2CPP"]
    assert twin["icon"] == mod["icon"].replace("Mod/", "Mod-IL2CPP/")
    assert twin["screenshots"] == [r.replace("Mod/", "Mod-IL2CPP/") for r in mod["screenshots"]]
    for a, b in zip([mod["icon"], *mod["screenshots"]], [twin["icon"], *twin["screenshots"]]):
        assert (env.out / a).read_bytes() == (env.out / b).read_bytes()
    check = ["check", "--out", str(env.out), "--existing", str(env.existing), "--netkan-dir", str(env.netkan)]
    assert media.main(check) == 0
    assert media.main(["apply", "--out", str(env.out), "--repo", str(env.existing),
                       "--netkan-dir", str(env.netkan)]) == 0
    # a second build finds everything in the repo and writes no image again
    out = env.out.parent / "again"
    assert env.build(out)["mods"] == mods
    assert files_under(out) == ["index.json"]
    # without the flag the twin goes, and check refuses an index that still names it
    write_netkan(env.netkan, "Mod")
    assert "Mod-IL2CPP" not in env.build(env.out.parent / "unflagged")["mods"]
    assert media.main(check) == 1


def test_transient_keeps_previous_and_404_removes(env, remote):
    write_netkan(env.netkan, "Mod")
    remote.repo("Repo", {"icon.png": png((128, 128))})
    env.build()
    env.apply()
    prev = json.loads((env.existing / "index.json").read_text())["mods"]["Mod"]
    base = "https://api.github.com/repos/Wobbly-CWAN/Repo/contents/"
    for exc in (media.Transient("HTTP 500"), media.Transient("timeout")):
        remote.files[base] = exc
        out = env.out.parent / f"o{id(exc)}"
        assert env.build(out)["mods"]["Mod"] == prev
    del remote.files[base]  # 404
    out = env.out.parent / "o404"
    assert "Mod" not in env.build(out)["mods"]


def test_transient_on_single_image_keeps_previous_and_writes_nothing(env, remote):
    write_netkan(env.netkan, "Mod")
    remote.repo("Repo", {"icon.png": png((128, 128))}, {"a.png": png((500, 500))})
    env.build(); env.apply()
    prev = json.loads((env.existing / "index.json").read_text())["mods"]["Mod"]
    remote.files["https://api.github.com/repos/Wobbly-CWAN/Repo/contents/screenshots/a.png"] = media.Transient("HTTP 503")
    remote.files["https://api.github.com/repos/Wobbly-CWAN/Repo/contents/icon.png"] = png((90, 90))   # would be a new icon
    out = env.out.parent / "o"
    assert env.build(out)["mods"]["Mod"] == prev
    assert files_under(out) == ["index.json"]


def test_removed_netkan_drops_out(env, remote):
    write_netkan(env.netkan, "Aa")
    write_netkan(env.netkan, "Bb", kref="#/ckan/github/Wobbly-CWAN/RepoB/x")
    remote.repo("Repo", {"icon.png": png((128, 128))})
    remote.repo("RepoB", {"icon.png": png((100, 100))})
    assert set(env.build()["mods"]) == {"Aa", "Bb"}
    env.apply()
    (env.netkan / "Bb.netkan").unlink()
    assert set(env.build(env.out.parent / "o2")["mods"]) == {"Aa"}


def test_invalid_identifier_skipped(env, remote):
    write_netkan(env.netkan, "ok-mod")
    (env.netkan / "bad.netkan").write_text("identifier: '../x'\n$kref: '#/ckan/github/Wobbly-CWAN/R/x'\n")
    remote.repo("Repo", {"icon.png": png((128, 128))})
    assert list(env.build()["mods"]) == ["ok-mod"]


def test_source_order_media_beats_links_beats_repo(env, remote):
    for i in ("Local", "Linked", "Remote"):
        write_netkan(env.netkan, i, kref=f"#/ckan/github/wobbly-cwan/{i}/x")   # owner case-insensitive
    remote.repo("Local", {"icon.png": png((128, 128), color=(1, 1, 1))})
    remote.repo("Linked", {"icon.png": png((128, 128), color=(2, 2, 2))})
    remote.repo("Remote", {"icon.png": png((128, 128), color=(3, 3, 3))})
    (env.media / "Local" / "screenshots").mkdir(parents=True)
    (env.media / "Local" / "icon.png").write_bytes(png((128, 128), color=(9, 9, 9)))
    (env.media / "Local" / "screenshots" / "z.png").write_bytes(png((200, 100)))
    (env.media / "Local" / "links.yml").write_text("icon: https://x.example/never.png\n")
    (env.media / "Linked").mkdir()
    (env.media / "Linked" / "links.yml").write_text(
        "icon: https://x.example/i.png\nscreenshots:\n  - https://x.example/1.png\n  - https://x.example/2.png\n")
    remote.files["https://x.example/i.png"] = png((128, 128), color=(7, 7, 7))
    remote.files["https://x.example/1.png"] = png((300, 200))
    remote.files["https://x.example/2.png"] = png((301, 200))
    idx = env.build()["mods"]
    assert Image.open(env.out / idx["Local"]["icon"]).getpixel((64, 64))[:3] == (9, 9, 9)
    assert len(idx["Local"]["screenshots"]) == 1
    assert Image.open(env.out / idx["Linked"]["icon"]).getpixel((64, 64))[:3] == (7, 7, 7)
    assert len(idx["Linked"]["screenshots"]) == 2
    assert Image.open(env.out / idx["Remote"]["icon"]).getpixel((64, 64))[:3] == (3, 3, 3)
    assert "https://x.example/never.png" not in remote.calls
    # media/ replaces the repo's images; CHANGELOG.md still comes from the repo
    assert not any(("repos/Wobbly-CWAN/Local/" in c or "repos/Wobbly-CWAN/Linked/" in c)
                   and not c.endswith("/CHANGELOG.md") for c in remote.calls)


def test_non_github_kref_only_media_dir(env, remote):
    write_netkan(env.netkan, "Ext", kref="#/ckan/http/https://example.com/mod.zip")
    write_netkan(env.netkan, "Other", kref="#/ckan/github/SomeoneElse/Repo/x")
    assert env.build()["mods"] == {}
    assert remote.calls == []
    (env.media / "Ext").mkdir()
    b = io.BytesIO(); Image.new("RGB", (128, 128), (5, 5, 5)).save(b, "WEBP")
    (env.media / "Ext" / "icon.webp").write_bytes(b.getvalue())
    assert "icon" in env.build(env.out.parent / "o2")["mods"]["Ext"]


def test_links_yml_http_and_oversize_skipped(env, remote):
    write_netkan(env.netkan, "Mod", kref="#/ckan/http/https://example.com/m.zip")
    (env.media / "Mod").mkdir()
    (env.media / "Mod" / "links.yml").write_text(
        "icon: http://insecure.example/i.png\nscreenshots:\n"
        "  - http://insecure.example/1.png\n  - https://x.example/big.png\n  - https://x.example/ok.png\n"
        "  - https://x.example/missing.png\n")
    remote.files["https://x.example/big.png"] = media.EntryRejected("too big")
    remote.files["https://x.example/ok.png"] = png((300, 200))
    idx = env.build()["mods"]["Mod"]
    assert "icon" not in idx and len(idx["screenshots"]) == 1


def test_real_fetch_refuses_http():
    with pytest.raises(media.EntryRejected):
        media.fetch("http://127.0.0.1:1/x")


def test_screenshot_404_means_absent(env, remote):
    write_netkan(env.netkan, "Mod")
    remote.repo("Repo", {"icon.png": png((128, 128))})   # no screenshots dir: 404
    assert list(env.build()["mods"]["Mod"]) == ["icon"]


def test_icon_missing_file_404(env, remote):
    write_netkan(env.netkan, "Mod")
    remote.repo("Repo", {"icon.png": png((128, 128))}, {"a.png": png((300, 200))})
    del remote.files["https://api.github.com/repos/Wobbly-CWAN/Repo/contents/icon.png"]
    assert list(env.build()["mods"]["Mod"]) == ["screenshots"]


def test_media_symlink_ignored(env, remote, tmp_path):
    write_netkan(env.netkan, "Mod", kref="#/ckan/http/https://example.com/m.zip")
    (env.media / "Mod").mkdir()
    secret = tmp_path / "secret.png"
    secret.write_bytes(png((128, 128)))
    os.symlink(secret, env.media / "Mod" / "icon.png")
    assert env.build()["mods"] == {}


# ------------------------------------------------------------ redirect handler

def test_redirect_handler_refuses_http():
    class H(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(302)
            self.send_header("Location", f"http://127.0.0.1:{self.server.server_port}/b")
            self.end_headers()
        def log_message(self, *a):
            pass
    srv = HTTPServer(("127.0.0.1", 0), H)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        with pytest.raises(media.InsecureRedirect):
            media.build_opener().open(f"http://127.0.0.1:{srv.server_port}/a", timeout=5)
    finally:
        srv.shutdown()


# ------------------------------------------------------------------- check

HASH12 = "0123456789ab"


def make_out(tmp_path, with_files=True):
    out = tmp_path / "o"
    (out / "Mod").mkdir(parents=True)
    (out / "Mod" / f"icon-{HASH12}.png").write_bytes(png((128, 128)))
    (out / "Mod" / f"{HASH12}.jpg").write_bytes(jpeg_with_meta(gps=False))
    idx = {"spec": 1, "mods": {"Mod": {"icon": f"Mod/icon-{HASH12}.png", "screenshots": [f"Mod/{HASH12}.jpg"]}}}
    (out / "index.json").write_text(json.dumps(idx))
    return out, idx


def run_check(out, tmp_path):
    ex = tmp_path / "ex"
    ex.mkdir(exist_ok=True)
    return media.check_tree(str(out), str(ex))


def test_check_accepts_good_tree(tmp_path):
    out, _ = make_out(tmp_path)
    assert run_check(out, tmp_path) == []


@pytest.mark.parametrize("rel", ["../icon-0123456789ab.png", "../../icon-0123456789ab.png",
                                 "./x", "index.html", "CNAME", "Mod/icon-0123456789.png",
                                 "../Mod/0123456789ab.jpg", "Mod/sub/0123456789ab.jpg",
                                 "Mod/0123456789ab.jpg\n", "x/0123456789ab.jpg", ".github/workflows/x.yml",
                                 "../index.json"])
def test_validate_rel_path_rejects(rel):
    assert media.validate_rel_path(rel), rel


def test_check_rejects_stray_files_on_disk(tmp_path):
    for name in ("index.html", "CNAME"):
        out, _ = make_out(tmp_path / name)
        (out / name).write_text("x")
        assert run_check(out, tmp_path), name
    out, _ = make_out(tmp_path / "short")
    (out / "Mod" / "0123456789.jpg").write_bytes(jpeg_with_meta())
    assert run_check(out, tmp_path)


def test_check_rejects_symlink(tmp_path):
    out, _ = make_out(tmp_path)
    target = tmp_path / "t.jpg"
    target.write_bytes(jpeg_with_meta())
    os.symlink(target, out / "Mod" / "aaaaaaaaaaaa.jpg")
    assert any("not a regular file" in e for e in run_check(out, tmp_path))
    out2, _ = make_out(tmp_path / "d")
    os.symlink(tmp_path, out2 / "Linkdir")
    assert run_check(out2, tmp_path)


def test_check_rejects_png_named_jpg(tmp_path):
    out, _ = make_out(tmp_path)
    (out / "Mod" / f"{HASH12}.jpg").write_bytes(png())
    assert any("magic" in e for e in run_check(out, tmp_path))


def test_check_size_caps(tmp_path):
    out, _ = make_out(tmp_path)
    (out / "Mod" / f"{HASH12}.jpg").write_bytes(b"\xff\xd8\xff" + b"\0" * media.SHOT_CAP)
    assert any("cap" in e for e in run_check(out, tmp_path))


def _with_index(tmp_path, mutate):
    out, idx = make_out(tmp_path)
    mutate(idx)
    (out / "index.json").write_text(json.dumps(idx))
    return run_check(out, tmp_path)


def test_check_index_rules(tmp_path):
    n = [0]
    def case(m):
        n[0] += 1
        return _with_index(tmp_path / f"c{n[0]}", m)
    assert case(lambda i: i["mods"]["Mod"].update(icon="Mod/icon-bbbbbbbbbbbb.png"))             # missing file
    assert case(lambda i: i["mods"]["Mod"].update(screenshots=[f"Mod/{HASH12}.jpg"] * 6))        # 6 shots
    assert case(lambda i: i["mods"]["Mod"].update(icon=f"Other/icon-{HASH12}.png"))              # id mismatch
    assert case(lambda i: i["mods"]["Mod"].update(icon=f"Mod/{HASH12}.jpg"))                     # wrong kind
    assert case(lambda i: i["mods"]["Mod"].update(screenshots=[f"Mod/icon-{HASH12}.png"]))       # wrong kind
    assert case(lambda i: i["mods"]["Mod"].update(extra=1))
    assert case(lambda i: i.update(spec=2))
    assert case(lambda i: i.update(spec=True))
    assert case(lambda i: i.update(extra=1))
    assert case(lambda i: i["mods"].update({"../x": {"icon": f"Mod/icon-{HASH12}.png"}}))
    assert case(lambda i: i["mods"].update({"a": {}}))
    assert case(lambda i: i.update(mods=[]))
    assert case(lambda i: i["mods"]["Mod"].update(icon=["x"]))
    # index pointing at a file that only exists in --existing is fine
    out, idx = make_out(tmp_path / "ex_ok")
    (out / "Mod" / f"{HASH12}.jpg").unlink()
    ex = tmp_path / "ex"
    (ex / "Mod").mkdir(parents=True, exist_ok=True)
    (ex / "Mod" / f"{HASH12}.jpg").write_bytes(jpeg_with_meta())
    assert media.check_tree(str(out), str(ex)) == []


def test_check_bad_json_and_missing_index(tmp_path):
    out, _ = make_out(tmp_path)
    (out / "index.json").write_text("{nope")
    assert run_check(out, tmp_path)
    (out / "index.json").unlink()
    assert run_check(out, tmp_path)


def test_check_cli_exit_codes(tmp_path):
    out, _ = make_out(tmp_path)
    ex = tmp_path / "ex"; ex.mkdir()
    assert media.main(["check", "--out", str(out), "--existing", str(ex)]) == 0
    (out / "CNAME").write_text("x")
    assert media.main(["check", "--out", str(out), "--existing", str(ex)]) == 1


# ------------------------------------------------------------------- apply

def test_apply_copies_only_validated(tmp_path):
    out, _ = make_out(tmp_path)
    repo = tmp_path / "repo"; repo.mkdir()
    (repo / "keep.txt").write_text("k")
    assert media.main(["apply", "--out", str(out), "--repo", str(repo)]) == 0
    assert files_under(repo) == sorted(["keep.txt", "index.json", f"Mod/icon-{HASH12}.png", f"Mod/{HASH12}.jpg"])
    # invalid tree: nothing copied
    (out / "CNAME").write_text("x")
    repo2 = tmp_path / "repo2"; repo2.mkdir()
    assert media.main(["apply", "--out", str(out), "--repo", str(repo2)]) == 1
    assert files_under(repo2) == []


def test_apply_refuses_symlinked_destination(tmp_path):
    out, _ = make_out(tmp_path)
    repo = tmp_path / "repo"; (repo / "Mod").mkdir(parents=True)
    victim = tmp_path / "victim"; victim.write_text("keep me")
    os.symlink(victim, repo / "Mod" / f"{HASH12}.jpg")
    assert media.main(["apply", "--out", str(out), "--repo", str(repo)]) == 1
    assert victim.read_text() == "keep me"
    assert not (repo / "index.json").exists()
    # symlinked index.json and symlinked id directory
    repo2 = tmp_path / "repo2"; repo2.mkdir()
    os.symlink(victim, repo2 / "index.json")
    assert media.main(["apply", "--out", str(out), "--repo", str(repo2)]) == 1
    repo3 = tmp_path / "repo3"; repo3.mkdir()
    elsewhere = tmp_path / "elsewhere"; elsewhere.mkdir()
    os.symlink(elsewhere, repo3 / "Mod")
    assert media.main(["apply", "--out", str(out), "--repo", str(repo3)]) == 1
    assert files_under(elsewhere) == []


# ---------------------------------------------------------------- delisting

STUB = "identifier: Mod\nstatus: delisted\n"


def publish(env, out):
    env.build(out)
    return media.main(["apply", "--out", str(out), "--repo", str(env.existing), "--netkan-dir", str(env.netkan)])


def test_delisted_has_no_entry_and_files_are_deleted_then_relisted(env, remote, tmp_path):
    write_netkan(env.netkan, "Mod")
    write_netkan(env.netkan, "Bb", kref="#/ckan/github/Wobbly-CWAN/RepoB/x")
    remote.repo("Repo", {"icon.png": png((128, 128))}, {"a.png": png((500, 500))})
    remote.repo("RepoB", {"icon.png": png((100, 100))})
    assert publish(env, tmp_path / "o1") == 0
    first = json.loads((env.existing / "index.json").read_text())["mods"]
    files = files_under(env.existing)
    spec = (env.netkan / "Mod.netkan").read_text()

    (env.netkan / "Mod.netkan").write_text(STUB)
    remote.calls.clear()
    assert publish(env, tmp_path / "o2") == 0
    assert list(json.loads((env.existing / "index.json").read_text())["mods"]) == ["Bb"]
    assert not (env.existing / "Mod").exists()
    assert not any("repos/Wobbly-CWAN/Repo/" in c for c in remote.calls)
    assert publish(env, tmp_path / "o3") == 0
    assert not (env.existing / "Mod").exists()

    (env.netkan / "Mod.netkan").write_text(spec)
    assert publish(env, tmp_path / "o4") == 0
    assert json.loads((env.existing / "index.json").read_text())["mods"] == first
    assert files_under(env.existing) == files


@pytest.mark.parametrize("stub, gone, left", [
    ("Mod", {"Mod", "Mod-IL2CPP"}, set()),
    ("Mod-IL2CPP", {"Mod-IL2CPP"}, {"Mod"}),
])
def test_delisting_removes_the_game_pass_images(env, remote, tmp_path, stub, gone, left):
    write_netkan(env.netkan, "Mod")
    with open(env.netkan / "Mod.netkan", "a") as f:
        f.write("x_cwan_il2cpp: true\n")
    remote.repo("Repo", {"icon.png": png((128, 128))})
    assert publish(env, tmp_path / "o1") == 0
    assert (env.existing / "Mod-IL2CPP").is_dir()
    (env.netkan / f"{stub}.netkan").write_text(f"identifier: {stub}\nstatus: delisted\n")
    assert publish(env, tmp_path / "o2") == 0
    assert set(json.loads((env.existing / "index.json").read_text())["mods"]) == left
    assert not any((env.existing / i).exists() for i in gone)


@pytest.mark.parametrize("broken", [STUB + "reason: typo\n", "identifier: Mod\nstatus: delsited\n"])
def test_broken_stub_fails_build_and_apply(env, remote, tmp_path, broken):
    write_netkan(env.netkan, "Mod")
    remote.repo("Repo", {"icon.png": png((128, 128))})
    assert publish(env, tmp_path / "o1") == 0
    before = files_under(env.existing)
    env.build(tmp_path / "o2")
    (env.netkan / "Mod.netkan").write_text(broken)
    assert media.main(["build", "--netkan-dir", str(env.netkan), "--media-dir", str(env.media),
                       "--existing", str(env.existing), "--out", str(tmp_path / "o3")]) == 1
    assert not (tmp_path / "o3").exists()
    assert media.main(["apply", "--out", str(tmp_path / "o2"), "--repo", str(env.existing),
                       "--netkan-dir", str(env.netkan)]) == 1
    assert files_under(env.existing) == before


def test_delisting_refuses_symlinked_folder(tmp_path):
    out, _ = make_out(tmp_path)
    repo = tmp_path / "repo"; repo.mkdir()
    victim = tmp_path / "victim"; victim.mkdir()
    (victim / "f").write_text("keep")
    os.symlink(victim, repo / "Gone")
    nk = tmp_path / "nk"; nk.mkdir()
    (nk / "Mod.netkan").write_text("identifier: Mod\n")
    (nk / "Gone.netkan").write_text("identifier: Gone\nstatus: delisted\n")
    argv = ["apply", "--out", str(out), "--repo", str(repo), "--netkan-dir", str(nk)]
    assert media.main(argv) == 1
    assert (victim / "f").read_text() == "keep" and not (repo / "index.json").exists()
    (repo / "Gone").unlink()
    (repo / "Gone").mkdir()
    os.symlink(victim / "f", repo / "Gone" / "link")
    assert media.main(argv) == 1
    assert (victim / "f").read_text() == "keep" and not (repo / "index.json").exists()


# ----------------------------------------------------------------- prepare

def test_prepare(tmp_path):
    src = tmp_path / "in"
    (src / "screenshots").mkdir(parents=True)
    (src / "icon.jpg").write_bytes(jpeg_with_meta(gps=True))
    (src / "screenshots" / "shot-one.png").write_bytes(png((3440, 1440)))
    (src / "screenshots" / "shot-two.jpg").write_bytes(jpeg_with_meta(gps=True))
    (src / "screenshots" / "README.md").write_text("x")
    dst = tmp_path / "out"
    assert media.main(["prepare", str(src), str(dst)]) == 0
    assert files_under(dst) == ["icon.png", "screenshots/shot-one.jpg", "screenshots/shot-two.jpg"]
    icon = Image.open(dst / "icon.png")
    assert icon.format == "PNG" and icon.size == (200, 200) and icon.mode == "RGBA"
    s = Image.open(dst / "screenshots" / "shot-one.jpg")
    assert s.format == "JPEG" and s.size == (1280, 536) and s.info.get("progressive")
    assert "exif" not in s.info and "icc_profile" not in s.info
    s2 = Image.open(dst / "screenshots" / "shot-two.jpg")
    assert not s2.getexif().get_ifd(0x8825) and "exif" not in s2.info


def test_prepare_flat_dir_and_icon_cap(tmp_path):
    src = tmp_path / "in"; src.mkdir()
    (src / "icon.png").write_bytes(png((1000, 500)))
    (src / "a.png").write_bytes(png((300, 200)))
    dst = tmp_path / "out"
    media.main(["prepare", str(src), str(dst)])
    assert Image.open(dst / "icon.png").size == (256, 256)
    assert files_under(dst) == ["icon.png", "screenshots/a.jpg"]


def test_prepare_quality_90(tmp_path):
    src = tmp_path / "in"; src.mkdir()
    (src / "a.png").write_bytes(png((300, 200)))
    media.main(["prepare", str(src), str(tmp_path / "o")])
    im = Image.open(tmp_path / "o" / "screenshots" / "a.jpg")
    # q90 luminance table starts with 3 (q85 gives 5)
    assert im.quantization[0][0] == 3


# ------------------------------------------------- format allowlist (item 1)

def _fmt(fmt, **kw):
    b = io.BytesIO()
    Image.new("RGB", (40, 30), (9, 9, 9)).save(b, fmt, **kw)
    return b.getvalue()


@pytest.mark.parametrize("fmt", ["TIFF", "TGA", "PPM", "ICO"])
def test_other_formats_rejected(fmt):
    data = _fmt(fmt)
    with pytest.raises(Image.UnidentifiedImageError):
        media.convert_shot(data)
    with pytest.raises(Image.UnidentifiedImageError):
        media.convert_icon(data)


def test_gif_allowed_for_screenshots_not_icons():
    data = _fmt("GIF")
    assert media.convert_shot(data)
    with pytest.raises(Image.UnidentifiedImageError):
        media.convert_icon(data)


def test_bad_format_in_links_yml_is_skipped(env, remote):
    write_netkan(env.netkan, "Mod", kref="#/ckan/http/https://example.com/m.zip")
    (env.media / "Mod").mkdir()
    (env.media / "Mod" / "links.yml").write_text(
        "screenshots:\n  - https://x.example/a.png\n  - https://x.example/b.png\n")
    remote.files["https://x.example/a.png"] = _fmt("TIFF")
    remote.files["https://x.example/b.png"] = png((300, 200))
    assert len(env.build()["mods"]["Mod"]["screenshots"]) == 1


# ---------------------------------------------- strict check / apply (item 2)

def _good(tmp_path):
    out, idx = make_out(tmp_path)
    return out, idx


def _errs(out, tmp_path, ids=None):
    ex = tmp_path / "ex"
    ex.mkdir(exist_ok=True)
    return media.check_tree(str(out), str(ex), ids)


def test_check_duplicate_keys_nan_and_size(tmp_path):
    out, _ = _good(tmp_path)
    (out / "index.json").write_text('{"spec": 1, "mods": {"Mod": {"icon": "Mod/icon-0123456789ab.png"}, '
                                    '"Mod": {"icon": "Mod/icon-0123456789ab.png"}}}')
    assert any("duplicate" in e for e in _errs(out, tmp_path))
    (out / "index.json").write_text('{"spec": 1, "mods": {}, "spec": 1}')
    assert any("cannot parse" in e for e in _errs(out, tmp_path))
    (out / "index.json").write_text('{"spec": 1, "mods": {"Mod": {"screenshots": [NaN]}}}')
    assert any("cannot parse" in e for e in _errs(out, tmp_path))
    (out / "index.json").write_text('{"spec": Infinity, "mods": {}}')
    assert any("cannot parse" in e for e in _errs(out, tmp_path))
    (out / "index.json").write_text('{"spec": 1, "mods": {}, "pad": "' + "x" * (media.INDEX_CAP + 1) + '"}')
    assert any("1 MB" in e for e in _errs(out, tmp_path))


def test_check_orphan_and_too_many_files(tmp_path):
    out, _ = _good(tmp_path)
    (out / "Mod" / "aaaaaaaaaaaa.jpg").write_bytes(jpeg_with_meta())
    assert any("not referenced" in e for e in _errs(out, tmp_path))
    out2, idx = make_out(tmp_path / "many")
    shots = [f"Mod/{i:012x}.jpg" for i in range(1, 6)]
    for r in shots:
        (out2 / r).write_bytes(jpeg_with_meta())
    (out2 / "Mod" / "ffffffffffff.jpg").write_bytes(jpeg_with_meta())
    idx["mods"]["Mod"]["screenshots"] = shots
    (out2 / "index.json").write_text(json.dumps(idx))
    errs = _errs(out2, tmp_path)
    assert any("at most 6" in e for e in errs)


def test_check_unknown_identifier(tmp_path):
    out, _ = _good(tmp_path)
    assert _errs(out, tmp_path, {"Mod"}) == []
    assert any("no NetKAN spec" in e for e in _errs(out, tmp_path, {"Other"}))


def test_check_dimensions(tmp_path):
    out, _ = _good(tmp_path)
    (out / "Mod" / f"icon-{HASH12}.png").write_bytes(png((256, 256)))
    assert any("128x128" in e for e in _errs(out, tmp_path))
    out2, _ = make_out(tmp_path / "b")
    b = io.BytesIO(); Image.new("RGB", (1920, 1080)).save(b, "JPEG")
    (out2 / "Mod" / f"{HASH12}.jpg").write_bytes(b.getvalue())
    assert any("1280x720" in e for e in _errs(out2, tmp_path))
    out3, _ = make_out(tmp_path / "c")
    b = io.BytesIO(); Image.new("RGB", (1280, 720)).save(b, "JPEG", progressive=True)
    (out3 / "Mod" / f"{HASH12}.jpg").write_bytes(b.getvalue())
    assert _errs(out3, tmp_path) == []


def test_jpeg_size_parser():
    for kw in ({}, {"progressive": True}):
        b = io.BytesIO(); Image.new("RGB", (123, 45)).save(b, "JPEG", **kw)
        assert media.jpeg_size(b.getvalue()) == (123, 45)
    assert media.jpeg_size(b"\xff\xd8\xff") is None


def test_apply_writes_canonical_index_and_netkan_subset(tmp_path):
    out, idx = make_out(tmp_path)
    (out / "index.json").write_text(json.dumps(idx, indent=8, sort_keys=False) + "\n\n\n")
    repo = tmp_path / "repo"; repo.mkdir()
    nk = tmp_path / "nk"; nk.mkdir()
    (nk / "Other.netkan").write_text("identifier: Other\n")
    assert media.main(["apply", "--out", str(out), "--repo", str(repo), "--netkan-dir", str(nk)]) == 1
    assert files_under(repo) == []
    (nk / "Mod.netkan").write_text("identifier: Mod\n")
    assert media.main(["apply", "--out", str(out), "--repo", str(repo), "--netkan-dir", str(nk)]) == 0
    assert (repo / "index.json").read_text() == json.dumps(idx, sort_keys=True, indent=2) + "\n"


def _git_repo(path):
    import subprocess
    path.mkdir()
    env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t", GIT_COMMITTER_NAME="t",
               GIT_COMMITTER_EMAIL="t@t")
    subprocess.run(["git", "init", "-q", str(path)], check=True)
    subprocess.run(["git", "-C", str(path), "commit", "-q", "--allow-empty", "-m", "x"], check=True, env=env)
    return media.repo_head(str(path))


def test_apply_base_check(tmp_path):
    out, _ = make_out(tmp_path)
    repo = tmp_path / "repo"
    head = _git_repo(repo)
    argv = ["apply", "--out", str(out), "--repo", str(repo)]
    assert media.main(argv + ["--require-base"]) == 1           # no base.txt
    (out / "base.txt").write_text("0" * 40 + "\n")
    assert media.main(argv) == 1                                # stale base
    assert not (repo / "index.json").exists()
    (out / "base.txt").write_text(head + "\n")
    assert media.main(argv + ["--require-base"]) == 0
    assert not (repo / "base.txt").exists()
    (out / "base.txt").write_text("nonsense")
    assert media.main(argv) == 1


# -------------------------------------------------- real fetch (items 3, 5, 6)

class FakeResp:
    def __init__(self, body=b"", headers=None, chunk=65536):
        self.body, self.headers, self.chunk, self.pos = body, headers or {}, chunk, 0

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def read(self, n):
        out = self.body[self.pos:self.pos + min(n, self.chunk)]
        self.pos += len(out)
        return out


class FakeOpener:
    def __init__(self, result):
        self.result = result
        self.requests = []

    def open(self, req, timeout=None):
        self.requests.append((req, timeout))
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


def use_opener(monkeypatch, result):
    op = FakeOpener(result)
    monkeypatch.setattr(media, "build_opener", lambda: op)
    return op


def http_error(code):
    return urllib.error.HTTPError("https://x.example/a", code, "msg", {}, None)


def test_real_fetch_error_mapping(monkeypatch):
    url = "https://x.example/a.png"
    use_opener(monkeypatch, FakeResp(b"abc"))
    assert media.fetch(url) == b"abc"
    cases = [
        (http_error(404), media.NotFound), (http_error(500), media.Transient),
        (http_error(403), media.Transient), (urllib.error.URLError("dns"), media.Transient),
        (socket.timeout("t"), media.Transient), (ssl.SSLError("tls"), media.Transient),
        (ConnectionResetError(), media.Transient), (media.InsecureRedirect("http"), media.EntryRejected),
        (ValueError("bad"), media.EntryRejected),
    ]
    for exc, want in cases:
        use_opener(monkeypatch, exc)
        with pytest.raises(want):
            media.fetch(url)


def test_real_fetch_oversize_is_entry_rejected(monkeypatch):
    monkeypatch.setattr(media, "MAX_BYTES", 100)
    use_opener(monkeypatch, FakeResp(b"x" * 500, chunk=60))
    with pytest.raises(media.EntryRejected):
        media.fetch("https://x.example/a.png")
    use_opener(monkeypatch, FakeResp(b"x", headers={"Content-Length": "5000"}))
    with pytest.raises(media.EntryRejected):
        media.fetch("https://x.example/a.png")


def test_real_fetch_deadline(monkeypatch):
    monkeypatch.setattr(media, "FETCH_DEADLINE", -1)
    use_opener(monkeypatch, FakeResp(b"x" * 10))
    with pytest.raises(media.Transient):
        media.fetch("https://x.example/a.png")


@pytest.mark.parametrize("url", ["https://[oops/x.png", "http://x.example/a.png", "ftp://x.example/a", "", "https:///x"])
def test_real_fetch_bad_urls(url):
    with pytest.raises(media.EntryRejected):
        media.fetch(url)


def test_malformed_url_does_not_crash_build(env, monkeypatch):
    write_netkan(env.netkan, "Mod", kref="#/ckan/http/https://example.com/m.zip")
    (env.media / "Mod").mkdir()
    (env.media / "Mod" / "links.yml").write_text(
        "icon: 'https://[oops/x.png'\nscreenshots:\n  - 'https://[oops/y.png'\n  - https://x.example/ok.png\n")

    class Op:
        def open(self, req, timeout=None):
            assert req.full_url == "https://x.example/ok.png"
            return FakeResp(png((300, 200)))
    monkeypatch.setattr(media, "build_opener", lambda: Op())
    e = env.build()["mods"]["Mod"]
    assert "icon" not in e and len(e["screenshots"]) == 1


def test_only_first_10_screenshot_candidates(env, remote):
    write_netkan(env.netkan, "Mod")
    shots = {f"{i:02d}.png": b"garbage" for i in range(10)}
    shots.update({f"{i:02d}.png": png((300, 200)) for i in range(10, 15)})
    remote.repo("Repo", {}, shots)
    assert env.build()["mods"] == {}


# ------------------------------------------- transparency, 16-bit (items 4, 9)

def test_palette_transparency_kept_for_icon():
    im = Image.new("P", (64, 64), 0)
    im.putpalette([0, 0, 0, 255, 0, 0] + [0] * 762)
    im.paste(1, (16, 16, 48, 48))
    b = io.BytesIO(); im.save(b, "PNG", transparency=0)
    icon = Image.open(io.BytesIO(media.convert_icon(b.getvalue())))
    assert icon.getpixel((2, 2))[3] == 0 and icon.getpixel((64, 64)) == (255, 0, 0, 255)


def test_transparent_gif_screenshot_over_white():
    im = Image.new("P", (20, 20), 0)
    im.putpalette([0, 0, 0, 255, 0, 0] + [0] * 762)
    b = io.BytesIO(); im.save(b, "GIF", transparency=0)
    out = Image.open(io.BytesIO(media.convert_shot(b.getvalue())))
    assert all(v > 250 for v in out.getpixel((10, 10)))


@pytest.mark.parametrize("kind", ["shot", "icon"])
def test_16_bit_grey_stays_mid_grey(kind):
    b = io.BytesIO()
    Image.new("I;16", (50, 50), 32768).save(b, "PNG")
    assert Image.open(io.BytesIO(b.getvalue())).mode.startswith("I")
    if kind == "shot":
        px = Image.open(io.BytesIO(media.convert_shot(b.getvalue()))).getpixel((25, 25))
    else:
        px = Image.open(io.BytesIO(media.convert_icon(b.getvalue()))).getpixel((64, 64))
    assert all(abs(v - 128) <= 2 for v in px[:3])


# ------------------------------------------------- GitHub raw fetch (item 10)

def test_github_entries_fetched_via_api_url_with_token(env, remote, monkeypatch):
    monkeypatch.setenv("GITHUB_TOKEN", "tok-123")
    write_netkan(env.netkan, "Mod")
    remote.repo("Repo", {"icon.png": png((128, 128))}, {"a.png": png((300, 200))})
    env.build()
    for u in ("https://api.github.com/repos/Wobbly-CWAN/Repo/contents/icon.png",
              "https://api.github.com/repos/Wobbly-CWAN/Repo/contents/screenshots/a.png"):
        h = remote.headers[u]
        assert h["Accept"] == "application/vnd.github.raw" and h["Authorization"] == "Bearer tok-123"
    assert not any("raw.example" in c for c in remote.calls)


def test_github_entry_with_foreign_url_ignored(env, remote):
    write_netkan(env.netkan, "Mod")
    base = "https://api.github.com/repos/Wobbly-CWAN/Repo/contents/"
    remote.files[base] = json.dumps([{"name": "icon.png", "type": "file", "url": "https://evil.example/i.png"}]).encode()
    assert env.build()["mods"] == {}
    assert "https://evil.example/i.png" not in remote.calls


def test_authorization_dropped_on_cross_host_redirect():
    h = media.HttpsOnlyRedirectHandler()
    req = urllib.request.Request("https://api.github.com/x", headers={"Authorization": "Bearer secret"})
    other = h.redirect_request(req, None, 302, "Found", {}, "https://objects.example.com/y")
    assert not other.has_header("Authorization")
    same = h.redirect_request(req, None, 302, "Found", {}, "https://api.github.com/z")
    assert same.get_header("Authorization") == "Bearer secret"
    with pytest.raises(media.InsecureRedirect):
        h.redirect_request(req, None, 302, "Found", {}, "http://api.github.com/z")


# --------------------------------------------------------------- warnings

def test_loose_images_in_media_dir_warn(env, remote, capsys):
    write_netkan(env.netkan, "Mod", kref="#/ckan/http/https://example.com/m.zip")
    (env.media / "Mod").mkdir()
    (env.media / "Mod" / "shot1.png").write_bytes(png())
    env.build()
    assert "screenshots/ folder" in capsys.readouterr().err


# ------------------------------------------------------------ release notes

LOG_URL = "https://api.github.com/repos/Wobbly-CWAN/Repo/contents/CHANGELOG.md"
LOG = b"# Changelog\n\n## 1.1.0 (2026-12-29)\n\n- New: `thing`.\n\n## 1.0.0\n\n- First version.\n"
NOTES = [{"version": "1.1.0", "text": "\u2022 New: thing."}, {"version": "1.0.0", "text": "\u2022 First version."}]


def versions(text):
    return [c["version"] for c in media.parse_changelog(text)]


def only_text(body):
    [c] = media.parse_changelog("## 1.0.0\n\n" + body)
    return c["text"]


def test_changelog_versions_dates_and_order():
    log = ("# Changelog\n\n## 0.3.1 (2026-12-29)\n- a\n## 0.3.0\n- b\n"
           "## v0.2.0 - 2026-12-01\n- c\n## [0.1.0]\n- d\n")
    assert versions(log) == ["0.3.1", "0.3.0", "0.2.0", "0.1.0"]


def test_changelog_skips_unreleased():
    log = ("## Unreleased\n- a\n## 1.1.0 (not released yet)\n- b\n"
           "## 1.0.0 (unreleased)\n- c\n## 1.0.0\n- d\n")
    assert media.parse_changelog(log) == [{"version": "1.0.0", "text": "\u2022 d"}]


def test_changelog_bullets_nested_and_wrapped_lines():
    body = ("Additions, and two changes: a bound key\nno longer runs.\n\n"
            "- A wrapped bullet that\n  goes on here.\n  - nested one\n    also wrapped\n* star\n+ plus\n")
    assert only_text(body) == ("Additions, and two changes: a bound key no longer runs.\n"
                               "\u2022 A wrapped bullet that goes on here.\n"
                               "   \u2022 nested one also wrapped\n\u2022 star\n\u2022 plus")


def test_changelog_markdown_taken_out():
    body = ("- `code` **bold** *em* [a link](https://x.example/a) ![pic](p.png) <https://y.example>\n"
            "- snake_case_name and 2 * 3 * 4 and bans/<id>.json and \\#1 and a\\_b\n"
            "```\nfenced\n```\n")
    assert only_text(body) == ("\u2022 code bold em a link https://y.example\n"
                               "\u2022 snake_case_name and 2 * 3 * 4 and bans/<id>.json and #1 and a_b fenced")


@pytest.mark.parametrize("raw, expected", [
    (r"`LocalLow\RubberBandGames\Wobbly Life\CWAN\<id>\Save\` (installs without CWAN: `CWAN\GamePass\Save\`)",
     r"LocalLow\RubberBandGames\Wobbly Life\CWAN\<id>\Save\ (installs without CWAN: CWAN\GamePass\Save\)"),
    (r"\*x\*", r"*x*"),
    (r"2 \* 3 \* 4", r"2 * 3 * 4"),
    (r"C:\Games\Wobbly Life", r"C:\Games\Wobbly Life"),
    (r"a\\b and `a\\b`", r"a\b and a\\b"),
    (r"\`not code\`", r"`not code`"),
    (r"``a`b``", r"a`b"),
    (r"**`Api.Ban`** and *`x`*", r"Api.Ban and x"),
    (r"[`Foo`](https://example.org)", r"Foo"),
    (r"`*not em*` and `**not bold**`", r"*not em* and **not bold**"),
    (r"`[x](y)`", r"[x](y)"),
    (r"\<id\> and <id> and `<id>`", r"<id> and <id> and <id>"),
    (r"a ` b", r"a b"),
    (r"snake\_case, \# no heading", r"snake_case, # no heading"),
    (r"` x `", r"x"),
    (r"\\*x*", r"\x"),
    (r"end\\", "end\\"),
    ("x\\", "x\\"),
    ("a\ue0000\ue001b \ue0007\ue001", "a0b 7"),
])
def test_changelog_code_spans_and_escapes(raw, expected):
    assert media.plain(raw) == expected


def test_changelog_invisible_characters_removed():
    raw = "a\u200eb\u200fc\u061cd\u200be\ufefff\u00a0g\u2003\u2003h\U000e0041i \u2022 \u2026 caf\u00e9 \U0001F600"
    assert media.plain(raw) == "abcdef g hi \u2022 \u2026 caf\u00e9 \U0001F600"


def test_changelog_long_item_is_bounded(monkeypatch):
    seen, real = [], media.plain

    def recording(s):
        seen.append(len(s))
        return real(s)

    monkeypatch.setattr(media, "plain", recording)
    for log in ("## 1.0\n- " + "[" * 200_000, "## 1.0\n- a\n" + "wrapped [ line\n" * 50_000):
        [c] = media.parse_changelog(log)
        assert len(c["text"]) <= media.CHANGE_TEXT_MAX
    assert seen and max(seen) <= media.CHANGE_ITEM_RAW_CAP


def test_changelog_truncated_item_says_so():
    [c] = media.parse_changelog("## 1.0\n- short\n- " + "[x](http://e.example/" + "a" * 5000 + ")")
    lines = c["text"].split("\n")
    assert len(lines) == 2 and lines[1].endswith("\u2026")


def test_changelog_for_players_section_only():
    body = "Intro.\n\n### For players and hosts\n\n- for you\n\n### For mod authors\n\n- api\n"
    assert only_text(body) == "\u2022 for you"
    assert only_text("- a\n### Fixes\n- b\n") == "\u2022 a\nFixes\n\u2022 b"


def test_changelog_caps():
    lines = only_text("".join(f"- item {i}\n" for i in range(20))).split("\n")
    assert len(lines) == 13 and lines[-2:] == ["\u2022 item 11", "\u2026"]
    text = only_text("".join(f"- {'word ' * 60}\n" for _ in range(8)))
    lines = text.split("\n")
    assert len(lines) == 5 and lines[-1] == "\u2026" and len(text) <= media.CHANGE_TEXT_CAP + 2
    text = only_text("- " + "abcd " * 600 + "\n")
    assert text.endswith("abcd\u2026") and "\n" not in text and 1490 < len(text) <= media.CHANGE_TEXT_CAP + 1
    text = only_text("- " + "x" * 3000 + "\n- next\n")
    assert text == "\u2022 " + "x" * (media.CHANGE_TEXT_CAP - 2) + "\u2026\n\u2026"
    log = "".join(f"## {i}.0.0\n- a\n" for i in range(8, 0, -1))
    assert versions(log) == ["8.0.0", "7.0.0", "6.0.0", "5.0.0", "4.0.0"]


def test_changelog_empty_and_garbage():
    assert media.parse_changelog("") == []
    assert media.parse_changelog("# Changelog\n\n- loose\n") == []
    assert media.parse_changelog("## 1.0.0\n\n   \n\n") == []
    assert media.parse_changelog("## 1.0.0\n- first\n## 1.0.0\n- second\n") == [
        {"version": "1.0.0", "text": "\u2022 first"}]
    assert media.parse_changelog("\ufeff## 1.0.0\r\n\r\n- a\r\n- b\r\n") == [
        {"version": "1.0.0", "text": "\u2022 a\n\u2022 b"}]
    assert only_text("- a\x00\x1b\u202e\u2066b\tc\n") == "\u2022 ab c"


def test_changelog_real_shapes():
    disasters = ("# Changelog\n\n## 0.3.1 (2026-12-29)\n\n"
                 "- Fixed: the city tunnel looked flooded in a storm and after a flood, and cars lost their engine in it.\n"
                 "- New fine-tuning: `tsunamisea` and `tsunamiland`, the wave's speed.\n")
    host = ("# Changelog\n\n## 0.2.0 (2026-12-27)\n\n"
            "Needs ModdingToolkit 0.6.0. Game 1.2: the Steam exe, the Crossplay exe and PC Game Pass.\n"
            "- PC Game Pass build (`HostTools-IL2CPP` zip), so a Game Pass player can host.\n")
    toolkit = ("# Changelog\n\n## 0.7.0 (2026-12-27)\n\nAdditions, and two changes to `bind`: a bound key.\n\n"
               "- `bind` says when the game or a mod's key setting already uses the key (both happen).\n")
    first = [media.parse_changelog(x)[0]["text"].split("\n")[0] for x in (disasters, host, toolkit)]
    assert first == [
        "\u2022 Fixed: the city tunnel looked flooded in a storm and after a flood, and cars lost their engine in it.",
        "Needs ModdingToolkit 0.6.0. Game 1.2: the Steam exe, the Crossplay exe and PC Game Pass.",
        "Additions, and two changes to bind: a bound key.",
    ]


def test_build_adds_changes_and_check_accepts(env, remote):
    write_netkan(env.netkan, "Mod")
    remote.repo("Repo", {"icon.png": png((128, 128))})
    remote.files[LOG_URL] = LOG
    idx = env.build()
    assert idx["mods"]["Mod"]["changes"] == NOTES
    assert media.check_tree(str(env.out), str(env.existing)) == []
    assert remote.headers[LOG_URL]["Accept"] == "application/vnd.github.raw"


def test_changes_only_mod_gets_an_entry(env, remote):
    write_netkan(env.netkan, "Mod")
    remote.repo("Repo", {"README.md": b"hi"})
    remote.files[LOG_URL] = LOG
    assert env.build()["mods"] == {"Mod": {"changes": NOTES}}
    assert media.check_tree(str(env.out), str(env.existing)) == []
    assert env.apply() == 0
    assert json.loads((env.existing / "index.json").read_text())["mods"] == {"Mod": {"changes": NOTES}}


def test_no_changelog_no_field(env, remote):
    write_netkan(env.netkan, "Mod")
    remote.repo("Repo", {"icon.png": png((128, 128))})
    assert set(env.build()["mods"]["Mod"]) == {"icon"}
    assert LOG_URL in remote.calls


def test_changelog_transient_keeps_previous_notes_and_pictures(env, remote, tmp_path):
    write_netkan(env.netkan, "Mod")
    remote.repo("Repo", {"icon.png": png((128, 128))}, {"a.png": png((500, 500))})
    remote.files[LOG_URL] = LOG
    first = env.build()
    assert env.apply() == 0
    remote.files[LOG_URL] = media.Transient("HTTP 500")
    assert env.build(tmp_path / "o2") == first
    assert files_under(tmp_path / "o2") == ["index.json"]


@pytest.mark.parametrize("data", [b"## 1.0.0\n- \xff\xfe\n",
                                  b"## 1.0.0\n- a\n" + b"x" * (600 * 1024),
                                  b"# nothing here\n",
                                  media.EntryRejected("too big")])
def test_changelog_unparsable_or_huge_dropped(env, remote, data):
    write_netkan(env.netkan, "Mod")
    remote.repo("Repo", {"icon.png": png((128, 128))})
    remote.files[LOG_URL] = data
    assert set(env.build()["mods"]["Mod"]) == {"icon"}


def test_changelog_parser_fault_keeps_pictures(env, remote, monkeypatch):
    write_netkan(env.netkan, "Mod")
    remote.repo("Repo", {"icon.png": png((128, 128))})
    remote.files[LOG_URL] = LOG

    def broken(text):
        raise RuntimeError("boom")

    monkeypatch.setattr(media, "parse_changelog", broken)
    assert set(env.build()["mods"]["Mod"]) == {"icon"}
    assert LOG_URL in remote.calls


@pytest.mark.parametrize("kref", ["#/ckan/github/BepInEx/BepInEx/asset_match/x",
                                  "#/ckan/spacedock/1"])
def test_non_org_kref_no_changelog_request(env, remote, kref):
    write_netkan(env.netkan, "Mod", kref=kref)
    env.build()
    assert not any("CHANGELOG" in c for c in remote.calls)


def test_twin_copies_changes(env, remote):
    write_netkan(env.netkan, "Mod")
    with open(env.netkan / "Mod.netkan", "a") as f:
        f.write("x_cwan_il2cpp: true\n")
    remote.repo("Repo", {"icon.png": png((128, 128))})
    remote.files[LOG_URL] = LOG
    mods = env.build()["mods"]
    assert mods["Mod-IL2CPP"]["changes"] == NOTES
    assert media.check_tree(str(env.out), str(env.existing), media.netkan_ids_from(env.netkan)) == []


def test_idempotent_with_changes(env, remote, tmp_path):
    write_netkan(env.netkan, "Mod")
    remote.repo("Repo", {"icon.png": png((128, 128))})
    remote.files[LOG_URL] = LOG
    env.build()
    assert env.apply() == 0
    env.build(tmp_path / "o2")
    assert (tmp_path / "o2" / "index.json").read_bytes() == (env.existing / "index.json").read_bytes()


def test_check_changes_rules(tmp_path):
    good = {"version": "1.0.0", "text": "\u2022 a\n\u2022 b"}
    n = [0]

    def case(changes):
        n[0] += 1
        return _with_index(tmp_path / f"c{n[0]}", lambda i: i["mods"]["Mod"].update(changes=changes))

    assert case([good]) == []
    assert case([good, dict(good, version="0.9")]) == []
    assert case([dict(good, text="\u2022 \u2026 \u00e9 \U0001F600")]) == []
    bad = [
        [dict(good, version=f"{i}.0") for i in range(6)],
        [dict(good, extra=1)],
        [{"version": "1.0"}],
        ["1.0"],
        [dict(good, version="v1.0")],
        [dict(good, version="")],
        [dict(good, version="1" * 40)],
        [dict(good, version=1)],
        [dict(good, text="")],
        [dict(good, text="x" * 1601)],
        [dict(good, text="a\tb")],
        [dict(good, text="a\u202eb")],
        [dict(good, text="a\u200fb")],
        [dict(good, text="a\u200bb")],
        [dict(good, text="a\ue000b")],
        [dict(good, text="a\ud800b")],
        [dict(good, text=["a"])],
        [good, good],
        [],
        good,
    ]
    for changes in bad:
        errors = case(changes)
        assert len(errors) == 1 and "Mod" in errors[0], (changes, errors)


def test_changes_subcommand(tmp_path, capsys):
    p = tmp_path / "CHANGELOG.md"
    p.write_bytes(LOG)
    assert media.main(["changes", str(p)]) == 0
    out = capsys.readouterr()
    assert out.out == "== 1.1.0\n\u2022 New: thing.\n== 1.0.0\n\u2022 First version.\n"
    assert "2 version(s)" in out.err
    p.write_bytes(b"")
    assert media.main(["changes", str(p)]) == 1
    assert media.main(["changes", str(tmp_path / "missing")]) == 1
