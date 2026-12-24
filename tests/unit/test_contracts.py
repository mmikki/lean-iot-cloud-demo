"""The code and its contracts agree, and the copies are true copies."""

import re
from pathlib import Path

import yaml
from demo.web import app

ROOT = Path(__file__).resolve().parents[2]
PINNED = Path("/pinned")        # from the devices' image: the client's release they run


def operations():
    spec = yaml.safe_load((ROOT / "api/openapi.yaml").read_text())
    return {(m, p) for p, ops in spec["paths"].items() for m in ops.keys() - {"parameters"}}


def test_the_api_is_what_the_contract_says():
    names = {"{ident}": "{id}"}
    ours = {(m.lower(), re.sub(r"\{ident\}", names["{ident}"], r.path.removeprefix("/api/v1")))
            for r in app().routes if r.path.startswith("/api/v1") for m in r.methods - {"HEAD"}}
    assert ours == operations()


def test_the_copies_are_the_pinned_releases():
    for ours, theirs in ((ROOT / "recon", PINNED / "poc"), (ROOT / "contract/schemas", PINNED / "schemas")):
        files = [f for f in ours.rglob("*") if f.suffix in (".py", ".json")]
        assert files
        for f in files:
            assert f.read_bytes() == (theirs / f.relative_to(ours)).read_bytes(), f


def test_no_script_makes_html_from_text():
    script = (ROOT / "demo/static/app.js").read_text()
    assert not re.search(r"\.(innerHTML|outerHTML)|insertAdjacentHTML|document\.write|eval\(", script)


def test_everything_listens_on_this_computer_only():
    """DEMO-5"""
    services = yaml.safe_load((ROOT / "compose.yaml").read_text())["services"]
    published = {n: s["ports"] for n, s in services.items() if "ports" in s}
    assert list(published) == ["web"] and all(p.startswith("127.0.0.1:") for p in published["web"])


def test_the_duty_table_names_tests_that_exist():
    """EVD-2"""
    tests = "".join(p.read_text() for p in (ROOT / "tests/system").glob("test_*.py"))
    named = re.findall(r"`([a-z_]+)`", "".join(line.rsplit("|", 2)[1] for line in
                                              (ROOT / "docs/duties.md").read_text().splitlines() if line.startswith("|")))
    assert len(named) > 20
    for name in named:
        assert f"def test_{name}(" in tests or (ROOT / f"tests/system/{name}.py").exists(), name


def test_every_operation_may_answer_503():
    """Each one uses the database."""
    spec = yaml.safe_load((ROOT / "api/openapi.yaml").read_text())
    for method, path in operations():
        assert "503" in spec["paths"][path][method]["responses"], (method, path)
