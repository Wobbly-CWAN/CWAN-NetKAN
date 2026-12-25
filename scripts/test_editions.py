import json
import os
import shutil
import sys
from pathlib import Path

import pytest

sys.path.insert(0, os.path.dirname(__file__))
import editions  # noqa: E402

REPO_NETKAN = Path(__file__).resolve().parent.parent / "NetKAN"


def spec(ident, depends=("BepInEx", "ModdingToolkit"), flag="true", extra="", kref=None):
    kref = kref or f"#/ckan/github/Wobbly-CWAN/{ident}/asset_match/{ident}-[0-9][^/]*\\.zip$"
    text = f"identifier: {ident}\n$kref: '{kref}'\n"
    if depends:
        text += "depends:\n" + "".join(
            f"  - {d}\n" if d.startswith(("any_of", "{")) else f"  - name: {d}\n" for d in depends)
    if flag:
        text += f"x_cwan_il2cpp: {flag}\n"
    return text + extra


class Env:
    def __init__(self, tmp_path, capsys):
        self.netkan = tmp_path / "NetKAN"
        self.out = tmp_path / "build" / "NetKAN"
        self.netkan.mkdir()
        self.capsys = capsys
        self.write("BepInEx", "identifier: BepInEx\ndepends:\n  - name: WobblyLife-Mono\n")
        self.write("ModdingToolkit", spec("ModdingToolkit", depends=("BepInEx",)))

    def write(self, ident, text):
        (self.netkan / f"{ident}.netkan").write_text(text, encoding="utf-8")

    def run(self, code=0):
        shutil.rmtree(self.out, ignore_errors=True)
        assert editions.main(["expand", "--netkan-dir", str(self.netkan), "--out", str(self.out)]) == code
        return self.capsys.readouterr().out

    def read(self, name):
        return json.loads((self.out / f"{name}.netkan").read_text(encoding="utf-8"))

    def names(self):
        return sorted(p.stem for p in self.out.glob("*.netkan"))


@pytest.fixture
def env(tmp_path, capsys):
    return Env(tmp_path, capsys)


def test_plain_spec_is_byte_copied(env):
    text = "# a comment\nidentifier: Plain\ndepends:\n  - name: BepInEx\n"
    env.write("Plain", text)
    env.run()
    assert (env.out / "Plain.netkan").read_text() == text
    assert "Plain-IL2CPP" not in env.names()


def test_modding_toolkit_twin(env):
    shutil.copy(REPO_NETKAN / "ModdingToolkit.netkan", env.netkan)
    env.run()
    repo = "https://github.com/Wobbly-CWAN/ModdingToolkit"
    assert env.read("ModdingToolkit-IL2CPP") == {
        "identifier": "ModdingToolkit-IL2CPP",
        "name": "Modding Toolkit",
        "abstract": "Base library and BepInEx plugin that Wobbly-CWAN mods build on",
        "author": "Wobbly-CWAN",
        "license": "LGPL-3.0",
        "game_version_min": "1.2",
        "game_version_max": "1.2",
        "tags": ["plugin", "library"],
        "resources": {"homepage": repo, "repository": repo, "bugtracker": repo + "/issues"},
        "$kref": "#/ckan/github/Wobbly-CWAN/ModdingToolkit/asset_match/ModdingToolkit-IL2CPP-[0-9][^/]*\\.zip$",
        "x_netkan_github": {"prereleases": False},
        "x_netkan_version_edit": {"find": "^v", "replace": "", "strict": False},
        "depends": [{"name": "BepInEx-IL2CPP", "min_version": "6.0.0-be.794-cwan.2"},
                    {"name": "WobblyLife-IL2CPP"}],
        "install": [{"find": "ModdingToolkit", "install_to": "BepInEx/plugins"}],
    }


def test_cheats_menu_overrides_and_floor(env):
    for name in ("ModdingToolkit", "CheatsMenu"):
        shutil.copy(REPO_NETKAN / f"{name}.netkan", env.netkan)
    env.run()
    twin = env.read("CheatsMenu-IL2CPP")
    assert twin["game_version_min"] == "1.2" and twin["game_version_max"] == "1.2"
    assert "Weather can't be changed on Game Pass yet." in twin["abstract"]
    assert {"name": "ModdingToolkit-IL2CPP", "min_version": "0.4.10"} in twin["depends"]
    assert env.read("CheatsMenu")["depends"][1]["min_version"] == "0.4.9"
    assert twin["x_cwan_network"] == "host"


ANY_OF = ("any_of:\n      - name: ModdingToolkit\n        min_version: 0.4.9\n"
          "      - name: ModdingToolkit-IL2CPP\n        min_version: 0.4.10")


def test_content_mod_any_of_is_copied_without_warning(env):
    text = spec("Maps", depends=(ANY_OF,), flag=None)
    env.write("Maps", text)
    out = env.run()
    assert (env.out / "Maps.netkan").read_text() == text
    assert "::warning" not in out


def test_paired_dependency_is_mapped(env):
    env.write("Lib", spec("Lib"))
    env.write("Mod", spec("Mod", depends=("BepInEx", "ModdingToolkit", "Lib", "Maps")))
    env.run()
    assert [d["name"] for d in env.read("Mod-IL2CPP")["depends"]] == [
        "BepInEx-IL2CPP", "ModdingToolkit-IL2CPP", "Lib-IL2CPP", "Maps", "WobblyLife-IL2CPP"]


@pytest.mark.parametrize("through", [False, True])
def test_steam_only_dependency_skips(env, through):
    env.write("SteamOnly", spec("SteamOnly", flag=None))
    env.write("Middle", spec("Middle", depends=("SteamOnly",), flag=None))
    env.write("Mod", spec("Mod", depends=("BepInEx", "ModdingToolkit", "Middle" if through else "SteamOnly")))
    out = env.run()
    assert "Mod-IL2CPP" not in env.names()
    assert "Mod" in env.names()
    assert "::warning file=NetKAN/Mod.netkan::Mod-IL2CPP not generated" in out


def test_bad_kref_is_an_error_and_others_are_written(env):
    env.write("Bad", spec("Bad", kref="#/ckan/github/Wobbly-CWAN/Bad/asset_match/Bad-.*\\.zip$"))
    out = env.run(1)
    assert "::error file=NetKAN/Bad.netkan::" in out
    assert "ModdingToolkit-IL2CPP" in env.names() and "Bad" not in env.names()


def test_provides_is_an_error(env):
    env.write("Mod", spec("Mod", extra="provides:\n  - Other\n"))
    assert "provides" in env.run(1)


def test_steam_copy_is_the_source_without_the_flag(env):
    env.write("Mod", spec("Mod"))
    env.run()
    source = editions.load_netkan(env.netkan / "Mod.netkan")
    del source["x_cwan_il2cpp"]
    assert env.read("Mod") == source


def test_out_not_empty(env):
    env.out.mkdir(parents=True)
    (env.out / "x").write_text("x")
    assert editions.main(["expand", "--netkan-dir", str(env.netkan), "--out", str(env.out)]) == 2


def test_loader_bound_is_kept(env):
    env.write("Mod", spec("Mod", depends=(
        "{name: BepInEx, min_version: 6.0.0-be.794-cwan.3}", "ModdingToolkit")))
    env.run()
    assert env.read("Mod-IL2CPP")["depends"][0] == {
        "name": "BepInEx-IL2CPP", "min_version": "6.0.0-be.794-cwan.3"}


def test_yaml_typing_follows_ckan(env):
    env.write("Mod", spec("Mod", extra="min_version: 1.0\nx: yes\ny: 2026-12-23\nz: 'true'\nn: 5\nq: '5'\n"))
    env.run()
    data = env.read("Mod")
    assert [data[k] for k in ("min_version", "x", "y", "z", "n", "q")] == [
        "1.0", "yes", "2026-12-23", True, 5, "5"]


@pytest.mark.parametrize("bound, expected", [
    (", min_version: 0.4.8", "0.4.10"), (", min_version: 0.4.11", "0.4.11"), ("", "0.4.10")])
def test_toolkit_floor(env, bound, expected):
    env.write("Mod", spec("Mod", depends=("BepInEx", "{name: ModdingToolkit%s}" % bound)))
    env.run()
    assert {"name": "ModdingToolkit-IL2CPP", "min_version": expected} in env.read("Mod-IL2CPP")["depends"]


def test_toolkit_max_below_floor_is_an_error(env):
    env.write("Mod", spec("Mod", depends=("BepInEx", "{name: ModdingToolkit, max_version: 0.4.9}")))
    assert "below 0.4.10" in env.run(1)


def test_flagged_mod_needs_the_toolkit(env):
    env.write("Mod", spec("Mod", depends=("BepInEx",)))
    assert "Game Pass mods must depend on ModdingToolkit" in env.run(1)


def test_flagged_spec_needs_the_steam_loader(env):
    env.write("Maps", spec("Maps", depends=(ANY_OF,)))
    assert "doesn't need the Steam loader" in env.run(1)


def test_content_mod_dependency_does_not_count_as_steam_only(env):
    env.write("Maps", spec("Maps", depends=(ANY_OF,), flag=None))
    env.write("Mod", spec("Mod", depends=("BepInEx", "ModdingToolkit", "Maps")))
    env.run()
    assert {"name": "Maps"} in env.read("Mod-IL2CPP")["depends"]


def test_plain_dependency_without_flag_warns(env):
    text = spec("Maps", depends=("ModdingToolkit",), flag=None)
    env.write("Maps", text)
    out = env.run()
    assert "::warning file=NetKAN/Maps.netkan::Maps is hidden on Game Pass" in out
    assert (env.out / "Maps.netkan").read_text() == text


STUB = "identifier: {0}\nstatus: delisted\nreason: author\nsince: 2026-12-25\n"


def test_delisted_mod_is_passed_over_without_a_twin(env):
    env.write("Foo", STUB.format("Foo"))
    out = env.run()
    assert "::" not in out
    assert (env.out / "Foo.netkan").read_text() == STUB.format("Foo")  # the workflow skips it by name
    assert "Foo-IL2CPP" not in env.names()
    assert "ModdingToolkit-IL2CPP" in env.names()


def test_only_the_game_pass_entry_delisted(env):
    env.write("Foo", spec("Foo"))
    env.write("Foo-IL2CPP", STUB.format("Foo-IL2CPP"))
    out = env.run()
    assert "::error" not in out and "Foo-IL2CPP not generated: it is delisted" in out
    assert env.read("Foo")["identifier"] == "Foo"
    assert (env.out / "Foo-IL2CPP.netkan").read_text() == STUB.format("Foo-IL2CPP")


def test_relisted_mod_gets_its_twin_back(env):
    env.write("Foo", STUB.format("Foo"))
    env.run()
    env.write("Foo", spec("Foo"))
    env.run()
    assert {"Foo", "Foo-IL2CPP"} <= set(env.names())


def test_dependency_on_a_delisted_mod(env):
    env.write("Foo", STUB.format("Foo"))
    env.write("Needs", spec("Needs", depends=("BepInEx", "ModdingToolkit", "Foo")))
    env.write("Likes", spec("Likes", extra="recommends:\n  - name: Foo\n"))
    out = env.run()
    assert "::error" not in out and "Needs-IL2CPP not generated: depends on Foo, which is delisted" in out
    assert "Needs" in env.names() and "Needs-IL2CPP" not in env.names()
    assert "recommends" not in env.read("Likes-IL2CPP")


def test_prune(tmp_path, capsys):
    def ckan(ident, version):
        path = tmp_path / f"{ident}-{version}.ckan"
        path.write_text(json.dumps({"identifier": ident, "version": version}))
        return path

    old = [ckan("ModdingToolkit-IL2CPP", "0.4.9"), ckan("ModdingToolkit-IL2CPP", "0.4.8")]
    kept = [ckan("ModdingToolkit-IL2CPP", "0.4.10"), ckan("CheatsMenu-IL2CPP", "0.6.0")]
    assert editions.main(["prune", "--ckan-dir", str(tmp_path)]) == 0
    assert not any(p.exists() for p in old) and all(p.exists() for p in kept)
    assert "below the Game Pass floor 0.4.10" in capsys.readouterr().out
    beta = ckan("ModdingToolkit-IL2CPP", "0.4.10-beta")
    assert editions.main(["prune", "--ckan-dir", str(tmp_path)]) == 1
    assert not beta.exists() and all(p.exists() for p in kept)
