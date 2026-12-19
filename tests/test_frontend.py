"""Static checks on the single-page UI: it parses, and every element it looks up exists."""
import re
import shutil
import subprocess
from pathlib import Path

import pytest

HTML = (Path(__file__).resolve().parents[1] / "puppytrinity" / "static" / "index.html").read_text(encoding="utf-8")
SCRIPT = HTML[HTML.index("<script>") + 8:HTML.rindex("</script>")]
BODY = HTML[:HTML.index("<script>")]


def test_every_looked_up_id_exists_in_the_page():
    ids = set(re.findall(r'\bid="([A-Za-z0-9_\-]+)"', BODY))
    # ids the script creates itself (inside template strings) count too
    ids |= set(re.findall(r'\bid="([A-Za-z0-9_\-]+)"', SCRIPT))
    used = set(re.findall(r'\$\("#([A-Za-z0-9_\-]+)"\)', SCRIPT))
    assert sorted(used - ids) == []


def test_ranking_modes_match_the_server():
    from puppytrinity import ranking
    ui = set(re.findall(r'<option value="([a-z]+)"', HTML[HTML.index('id="mode"'):HTML.index('id="fHideLow"')]))
    assert ui == {m["key"] for m in ranking.MODE_INFO}


def test_secret_settings_are_never_read_back_as_text():
    from puppytrinity import credentials
    text_keys = set(re.findall(r'"([a-z0-9_]+)"', re.search(r"const TEXT_KEYS=\[(.*?)\];", SCRIPT, re.S).group(1)))
    assert not [k for k in text_keys if credentials.is_secret(k)]
    secret_keys = set(re.findall(r'"([a-z0-9_]+)"', re.search(r"const SECRET_KEYS=\[(.*?)\];", SCRIPT, re.S).group(1)))
    assert secret_keys <= {k for k in secret_keys if credentials.is_secret(k)}


def test_no_secret_goes_into_local_storage():
    for m in re.finditer(r"LS\.set\(([^;]*)\)", SCRIPT):
        assert not re.search(r"api_key|passphrase|secret|token|password", m.group(1), re.I), m.group(0)


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_inline_script_parses(tmp_path):
    f = tmp_path / "inline.js"
    f.write_text(SCRIPT, encoding="utf-8")
    r = subprocess.run(["node", "--check", str(f)], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
