import json
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(__file__))
import published  # noqa: E402

BASE = {
    "spec_version": "v1.37", "identifier": "Alpha", "name": "Alpha", "abstract": "a", "version": "1.0",
    "depends": [{"name": "BepInEx"}, {"name": "Kit", "min_version": "0.7.0"}],
    "recommends": [{"any_of": [{"name": "A"}, {"name": "B"}]}],
    "provides": ["X", "Y"],
    "install": [{"find": "Alpha", "install_to": "BepInEx/plugins", "filter": "a.txt"}],
    "download": "https://example.com/1", "download_size": 1, "install_size": 10,
    "download_hash": {"sha256": "AA", "sha1": "BB"}, "release_date": "2026-12-01",
}


class Env:
    def __init__(self, tmp_path, capsys):
        self.out, self.meta, self.summary = tmp_path / "out", tmp_path / "meta", tmp_path / "summary"
        self.out.mkdir()
        (self.meta / "Alpha").mkdir(parents=True)
        self.capsys = capsys
        self.publish(BASE)

    def publish(self, entry):
        (self.meta / "Alpha" / "Alpha-1.0.ckan").write_text(json.dumps(entry), encoding="utf-8")

    def run(self, entry, code=0, allow=""):
        self.new = self.out / f"Alpha-{entry['version']}.ckan"
        self.text = json.dumps(entry)
        self.new.write_text(self.text, encoding="utf-8")
        assert published.main(["keep", "--ckan-dir", str(self.out), "--meta", str(self.meta),
                               "--allow", allow, "--summary", str(self.summary)]) == code
        return self.capsys.readouterr().out

    def result(self):
        return json.loads(self.new.read_text(encoding="utf-8"))

    def untouched(self):
        return self.new.read_text(encoding="utf-8") == self.text


@pytest.fixture
def env(tmp_path, capsys):
    return Env(tmp_path, capsys)


@pytest.mark.parametrize("field,value", [
    ("depends", [{"name": "BepInEx"}, {"name": "Kit", "min_version": "0.7.2"}]),
    ("depends", None),
    ("recommends", [{"any_of": [{"name": "B"}, {"name": "A"}]}]),
    ("conflicts", [{"name": "Other"}]),
    ("replaced_by", {"name": "Beta"}),
    ("provides", ["X"]),
    ("install", [{"find": "Alpha", "install_to": "BepInEx/patchers", "filter": "a.txt"}]),
    ("install_size", 11),
])
def test_change_that_cwan_sees_is_kept_out(env, field, value):
    new = {**BASE, field: value, "abstract": "better", "game_version_max": "1.3"}
    if value is None:
        del new[field]
    out = env.run(new)
    assert "::warning::Kept as published: Alpha 1.0: " + field in out
    assert env.result() == {**BASE, "abstract": "better", "game_version_max": "1.3"}
    assert field in env.summary.read_text()
    assert published.changed_fields(BASE, env.result()) == []


@pytest.mark.parametrize("change", [
    {"abstract": "b"}, {"suggests": [{"name": "Z"}]}, {"game_version_max": "1.3"}, {"x_cwan_network": "host"},
    {"depends": list(reversed(BASE["depends"]))}, {"provides": ["Y", "X"]},
    {"install": [{"find": "Alpha", "install_to": "BepInEx/plugins", "filter": ["a.txt"]}]},
    {"download_hash": {"sha256": "aa"}},
])
def test_change_that_cwan_ignores_goes_through(env, change):
    assert env.run({**BASE, **change}) == ""
    assert env.untouched()


def test_new_version_goes_through(env):
    assert env.run({**BASE, "version": "1.1", "depends": []}) == ""
    assert env.untouched()


def test_replaced_zip_fails_and_keeps_the_old_download(env):
    new = {**BASE, "download_hash": {"sha256": "CC"}, "download_size": 2, "install_size": 20,
           "release_date": "2026-12-05", "abstract": "b"}
    assert "::error::The zip of Alpha 1.0 was replaced" in env.run(new, code=3)
    assert env.result() == {**BASE, "abstract": "b"}


def test_allowed_change_goes_through(env):
    new = {**BASE, "depends": []}
    assert "Changed on request: Alpha 1.0: depends" in env.run(new, allow="Beta=1.0 Alpha=1.0")
    assert env.untouched()


def test_allow_is_for_one_version(env):
    assert "Kept as published" in env.run({**BASE, "depends": []}, allow="Alpha=1.1")


def test_bad_allow_publishes_nothing(env):
    assert "::error::bad allow_change" in env.run({**BASE, "depends": []}, code=3, allow="Alpha")
    assert not env.new.exists()


def test_unreadable_published_entry_publishes_nothing(env):
    (env.meta / "Alpha" / "Alpha-1.0.ckan").write_text("{", encoding="utf-8")
    assert "::error::Alpha-1.0.ckan not published" in env.run(BASE, code=3)
    assert not env.new.exists()


def test_higher_published_spec_version_stays(env):
    env.publish({**BASE, "spec_version": "v1.38"})
    env.run({**BASE, "depends": []})
    assert env.result()["spec_version"] == "v1.38"
