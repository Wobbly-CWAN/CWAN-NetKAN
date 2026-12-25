import json
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(__file__))
import delist  # noqa: E402

STUB = "identifier: AlphaMod\nstatus: delisted\nreason: author\nsince: 2026-12-23\n"
ORDINARY = "identifier: {0}\n$kref: '#/ckan/github/a/{0}'\n"


def files_under(root):
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()}


@pytest.fixture
def env(tmp_path):
    class E:
        root = tmp_path
        netkan = tmp_path / "NetKAN"
        meta = tmp_path / "meta"

        def spec(self, ident, text=None):
            (self.netkan / f"{ident}.netkan").write_text(text or ORDINARY.format(ident))

        def ckan(self, ident, version):
            d = self.meta / ident
            d.mkdir(exist_ok=True)
            (d / f"{ident}-{version}.ckan").write_text(json.dumps({"identifier": ident, "version": version}))

        def apply(self):
            return delist.main(["apply", "--netkan-dir", str(self.netkan), "--meta", str(self.meta)])

        def check(self, base):
            return delist.main(["check", "--netkan-dir", str(self.netkan), "--base", str(base)])

        def listed(self):
            return json.loads((self.meta / "delisted.json").read_text())
    e = E()
    e.netkan.mkdir()
    e.meta.mkdir()
    return e


# ---------------------------------------------------------------- parse_stub

def test_parse_valid_and_defaults():
    assert delist.parse_stub(STUB, "AlphaMod") == {
        "identifier": "AlphaMod", "status": "delisted", "reason": "author", "since": "2026-12-23"}
    assert delist.parse_stub("identifier: AlphaMod\nstatus: delisted\n") == {
        "identifier": "AlphaMod", "status": "delisted", "reason": "author"}


@pytest.mark.parametrize("text", [
    "identifier: 'AlphaMod'\nstatus: \"delisted\"\nreason: 'harmful'\nsince: '2026-12-23'\n",
    "# gone\n\nidentifier: AlphaMod # x\nstatus: delisted   # y\nreason: harmful\n",
    "identifier: AlphaMod\r\nstatus: delisted\r\nreason: harmful\r\n",
    "\ufeffidentifier: AlphaMod\nstatus: delisted\nreason: harmful\n",
])
def test_parse_quotes_comments_crlf(text):
    assert delist.parse_stub(text, "AlphaMod")["reason"] == "harmful"


@pytest.mark.parametrize("text", [
    "identifier: AlphaMod\nstatus: delisted\nauthor: Ann\n",
    "identifier: AlphaMod\nstatus: delisted\n  reason: harmful\n",
    "identifier: AlphaMod\nstatus: delisted\nreason: harmfull\n",
    "identifier: AlphaMod\nstatus: delisted\nreson: harmful\n",
    "identifier: AlphaMod\nstatus: delisted\nsince: yesterday\n",
    "identifier: AlphaMod\nstatus: delisted\nsince: 2026-13-01\n",
    "identifier: AlphaMod\nstatus: delisted\nstatus: delisted\n",
    "status: delisted\nreason: author\n",
    "identifier: ../x\nstatus: delisted\n",
    "identifier: BetaMod\nstatus: delisted\n",
    # a typo in "status" or its value must not turn into an ordinary netkan
    "identifier: AlphaMod\nstatus: delsited\nreason: author\n",
    "identifier: AlphaMod\nstaus: delisted\nreason: author\n",
    "identifier: AlphaMod\nStatus: delisted\n",
    "identifier: AlphaMod\nreason: author\nsince: 2026-12-23\n",
    "identifier: AlphaMod\nstatus: delisted\n$kref: '#/ckan/github/a/b'\n",
])
def test_parse_broken(text):
    with pytest.raises(delist.StubError):
        delist.parse_stub(text, "AlphaMod")


def test_parse_ordinary():
    assert delist.parse_stub(ORDINARY.format("AlphaMod")) is None
    assert delist.parse_stub("identifier: AlphaMod\nx_note:\n  status: delisted\n  reason: x\n") is None
    for name in os.listdir(os.path.join(os.path.dirname(__file__), "..", "NetKAN")):
        delist.read_stub(os.path.join(os.path.dirname(__file__), "..", "NetKAN", name))


# ---------------------------------------------------------------- apply

def test_apply_and_list(env, capsys):
    env.spec("AlphaMod", STUB)
    env.spec("BetaMod")
    env.ckan("AlphaMod", "1.0.0")
    env.ckan("AlphaMod", "1.1.0")
    env.ckan("BetaMod", "1.0.0")
    (env.meta / "builds.json").write_text("[]")
    before = {k: v for k, v in files_under(env.meta).items() if not k.startswith("AlphaMod/")}
    assert env.apply() == 0
    after = files_under(env.meta)
    listed = after.pop("delisted.json")
    assert after == before and not (env.meta / "AlphaMod").exists()
    gone = {"status": "delisted", "reason": "author", "since": "2026-12-23"}
    assert json.loads(listed) == {"spec": 1, "mods": {"AlphaMod": gone, "AlphaMod-IL2CPP": gone}}
    assert listed.endswith(b"}\n")
    snapshot = files_under(env.meta)
    assert env.apply() == 0
    assert files_under(env.meta) == snapshot
    capsys.readouterr()
    assert delist.main(["list", "--netkan-dir", str(env.netkan)]) == 0
    assert capsys.readouterr().out == "AlphaMod-IL2CPP\nAlphaMod\n"


def test_apply_writes_empty_list(env):
    env.spec("BetaMod")
    assert env.apply() == 0
    assert env.listed() == {"spec": 1, "mods": {}}


def test_apply_never_listed_and_keeps_other_files(env):
    env.spec("NeverMod", "identifier: NeverMod\nstatus: delisted\n")
    env.spec("AlphaMod", STUB)
    env.ckan("AlphaMod", "1.0.0")
    (env.meta / "AlphaMod" / "note.txt").write_text("keep")
    assert env.apply() == 0
    assert sorted(files_under(env.meta)) == ["AlphaMod/note.txt", "delisted.json"]
    assert set(env.listed()["mods"]) == {"AlphaMod", "AlphaMod-IL2CPP", "NeverMod", "NeverMod-IL2CPP"}


def test_apply_steam_entry_delisted_twin_removed(env):
    env.spec("AlphaMod", STUB)
    env.spec("BetaMod")
    for ident in ("AlphaMod", "AlphaMod-IL2CPP", "BetaMod", "BetaMod-IL2CPP"):
        env.ckan(ident, "1.0.0")
    assert env.apply() == 0
    assert sorted(files_under(env.meta)) == [
        "BetaMod-IL2CPP/BetaMod-IL2CPP-1.0.0.ckan", "BetaMod/BetaMod-1.0.0.ckan", "delisted.json"]
    assert not (env.meta / "AlphaMod-IL2CPP").exists()
    assert set(env.listed()["mods"]) == {"AlphaMod", "AlphaMod-IL2CPP"}


def test_apply_bad_stub_writes_nothing(env):
    env.spec("AlphaMod", STUB)
    env.spec("ZetaMod", "identifier: ZetaMod\nstatus: delisted\nreason: typo\n")
    env.ckan("AlphaMod", "1.0.0")
    env.ckan("ZetaMod", "1.0.0")
    before = files_under(env.meta)
    assert env.apply() == 1
    assert delist.main(["list", "--netkan-dir", str(env.netkan)]) == 1
    assert files_under(env.meta) == before


def test_apply_refuses_symlinks(env):
    outside = env.root / "outside"
    outside.mkdir()
    (outside / "x.ckan").write_text("keep")
    env.spec("AlphaMod", STUB)
    env.spec("BetaMod", "identifier: BetaMod\nstatus: delisted\n")
    env.ckan("AlphaMod", "1.0.0")
    os.symlink(outside, env.meta / "BetaMod")
    assert env.apply() == 1
    (env.meta / "BetaMod").unlink()
    (env.meta / "BetaMod").mkdir()
    os.symlink(outside / "x.ckan", env.meta / "BetaMod" / "x.ckan")
    assert env.apply() == 1
    assert (outside / "x.ckan").read_text() == "keep"
    assert (env.meta / "AlphaMod" / "AlphaMod-1.0.0.ckan").exists()
    assert not (env.meta / "delisted.json").exists()


def test_apply_missing_netkan_dir(env):
    env.netkan.rmdir()
    assert env.apply() == 1
    assert not (env.meta / "delisted.json").exists()


# ---------------------------------------------------------------- check

def make_base(env, specs):
    base = env.root / "base"
    (base / "NetKAN").mkdir(parents=True)
    for ident, text in specs.items():
        (base / "NetKAN" / f"{ident}.netkan").write_text(text or ORDINARY.format(ident))
    return base


def test_check_ok(env, capsys):
    env.spec("AlphaMod", STUB)
    env.spec("BetaMod")
    assert env.check(make_base(env, {"AlphaMod": STUB, "BetaMod": None})) == 0
    assert "::" not in capsys.readouterr().out


@pytest.mark.parametrize("base, text", [({"AlphaMod": None}, "This delists AlphaMod"), ({}, "adds a stub for AlphaMod")])
def test_check_warns_on_delisting(env, capsys, base, text):
    env.spec("AlphaMod", STUB)
    assert env.check(make_base(env, base)) == 0
    assert text in capsys.readouterr().out


def test_unreadable_text_is_not_a_stub(env):
    env.spec("AlphaMod", STUB)
    (env.netkan / "BetaMod.netkan").write_bytes(b"identifier: BetaMod\nname: \xff\n")
    assert list(delist.load_stubs(env.netkan)) == ["AlphaMod"]


def test_check_errors(env, capsys):
    env.spec("AlphaMod", STUB)
    env.spec("BetaMod", ORDINARY.format("BetaMod") + "provides:\n  - AlphaMod\n")
    env.spec("Gamma")
    env.spec("gamma")
    env.spec("Broken", "identifier: Broken\nstatus: delisted\nauthor: x\n")
    assert env.check(make_base(env, {})) == 1
    out = capsys.readouterr().out
    assert "provides AlphaMod" in out and "differ only in case" in out and "NetKAN/Broken.netkan" in out


@pytest.mark.parametrize("removed", [False, True])
def test_check_warns_on_relist(env, capsys, removed):
    if not removed:
        env.spec("AlphaMod")
    assert env.check(make_base(env, {"AlphaMod": STUB})) == 0
    out = capsys.readouterr().out
    assert "::warning" in out and "AlphaMod was delisted" in out


def test_check_warns_on_dependent(env, capsys):
    env.spec("AlphaMod", STUB)
    env.spec("BetaMod", ORDINARY.format("BetaMod") + "depends:\n  - any_of:\n      - name: AlphaMod\n      - name: X1\n")
    assert env.check(make_base(env, {})) == 0
    assert "BetaMod depends on AlphaMod" in capsys.readouterr().out


# ---------------------------------------------------------------- mark

def test_mark(env, capsys):
    media = env.root / "media"
    (media / "AlphaMod").mkdir(parents=True)
    (media / "AlphaMod" / "icon.png").write_bytes(b"x")
    (media / "BetaMod").mkdir()
    env.spec("AlphaMod")
    env.spec("BetaMod", ORDINARY.format("BetaMod") + "depends:\n- name: BepInEx\n- name: AlphaMod # why\ninstall:\n  - find: x\n")
    env.spec("Flow", ORDINARY.format("Flow") + "depends: [{name: 'AlphaMod'}]\n")
    env.spec("Json", '{"identifier": "Json", "depends": [{"name": "AlphaMod"}]}')
    env.spec("Longer", ORDINARY.format("Longer") + "depends:\n  - name: AlphaMod-Extra\n")
    env.spec("Other", ORDINARY.format("Other") + "recommends:\n  - name: AlphaMod\n")
    args = ["mark", "AlphaMod", "--netkan-dir", str(env.netkan), "--media-dir", str(media)]
    assert delist.main(args + ["--reason", "harmful"]) == 0
    stub = delist.read_stub(env.netkan / "AlphaMod.netkan")
    assert stub["reason"] == "harmful" and "since" in stub
    assert not (media / "AlphaMod").exists() and (media / "BetaMod").is_dir()
    assert "mods that depend on it: BetaMod, Flow, Json\n" in capsys.readouterr().out


@pytest.mark.parametrize("ident", ["NoSuchMod", "alphamod", "..", "../AlphaMod"])
def test_mark_refuses(env, ident):
    env.spec("AlphaMod")
    before = files_under(env.netkan)
    assert delist.main(["mark", ident, "--netkan-dir", str(env.netkan), "--media-dir", str(env.root)]) == 1
    assert files_under(env.netkan) == before
