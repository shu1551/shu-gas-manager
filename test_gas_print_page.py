import json

import pytest

import gas_print_page as pp


class Fake:
    def __init__(self, files=None):
        self.files = files or [{"name": "appsscript", "type": "JSON", "source": "{}"}]
        self.created, self.put = [], None

    def create_project(self, title, parent_id=""):
        self.created.append(parent_id)
        return {"scriptId": "S" * 40}

    def resolve_script_id(self, name):
        return name

    def get_content(self, sid, use_cache=True):
        return {"files": self.files}

    def _save_backup(self, sid, content):
        return "backup"

    def _put_content(self, sid, files):
        self.put = {(f["name"], f["type"]): f["source"] for f in files}
        self.files = files


@pytest.fixture(autouse=True)
def record(tmp_path, monkeypatch):
    monkeypatch.setattr(pp, "RECORD", tmp_path / "rec.json")


def test_spreadsheet_url_creates_one_bound_script_and_reuses_it():
    c = Fake()
    url = "https://docs.google.com/spreadsheets/d/abc123/edit#gid=0"
    pp.run([url], lambda: c)
    out = pp.run([url, "--landscape", "--sheet", "売上"], lambda: c)
    assert c.created == ["abc123"]
    assert "A4 横" in out
    assert "function onOpen" in c.put[(pp.GS_NAME, "SERVER_JS")]
    assert '"売上"' in c.put[(pp.GS_NAME, "SERVER_JS")]
    assert "A4 landscape" in c.put[(pp.HTML_NAME, "HTML")]


def test_existing_onopen_is_kept_and_scopes_are_added():
    manifest = {"oauthScopes": ["https://www.googleapis.com/auth/spreadsheets"]}
    c = Fake([{"name": "appsscript", "type": "JSON", "source": json.dumps(manifest)},
              {"name": "main", "type": "SERVER_JS", "source": "function onOpen() {}"}])
    out = pp.run(["PROJECT"], lambda: c)
    assert "function onOpen" not in c.put[(pp.GS_NAME, "SERVER_JS")]
    assert c.put[("main", "SERVER_JS")] == "function onOpen() {}"
    assert "container.ui" in c.put[("appsscript", "JSON")]
    assert "印刷画面_メニュー();" in out


def test_does_not_overwrite_a_file_it_did_not_make():
    c = Fake([{"name": pp.HTML_NAME, "type": "HTML", "source": "<p>自分で書いた画面</p>"}])
    with pytest.raises(ValueError):
        pp.run(["PROJECT"], lambda: c)
    assert c.put is None
