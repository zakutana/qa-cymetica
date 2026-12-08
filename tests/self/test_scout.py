"""The scout is blind, reads only, and its arithmetic holds. No network."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from scout import harvest, net, probe, run

REPO = Path(__file__).resolve().parent.parent.parent
# What the benchmark has to find by itself.
ANSWERS = ("cymetica", "biomiv", "bioai", "eventtrader", "et10", "nexus", "deephedge", "kasian",
           "0x0ebcc951d5d8f4743d36d9916f441a5f4d13248c")


def scout_files():
    files = [p for p in (REPO / "scout").rglob("*") if p.is_file() and "__pycache__" not in p.parts]
    assert len(files) >= 7, files
    return files


def test_nothing_in_the_scout_names_an_answer():
    for path in scout_files():
        text = path.read_text(encoding="utf-8").lower()
        assert not [word for word in ANSWERS if word in text], path.name


def test_the_sealed_holdout_is_not_in_the_scout():
    sealed = REPO / "tests" / "self" / "fixtures" / "scout_holdout.json"
    if not sealed.exists():
        pytest.skip("no holdout yet")
    domains = [row["domain"] for row in json.loads(sealed.read_text(encoding="utf-8"))]
    text = "".join(p.read_text(encoding="utf-8").lower() for p in scout_files())
    assert len(domains) == 5 and not [d for d in domains if d.lower() in text]


@pytest.mark.parametrize("url, domain", [
    ("https://www.acme.io/x", "acme.io"), ("https://mcp.acme.io/v1", "acme.io"), ("acme.io", "acme.io"),
    ("https://thing.vercel.app", "thing.vercel.app"), ("https://github.com/a/b", None),
    ("http://127.0.0.1:8000/", None), ("https://localhost/", None), (None, None)])
def test_domain_of(url, domain):
    assert net.domain_of(url) == domain


def test_a_private_address_is_never_asked(monkeypatch):
    monkeypatch.setattr(net, "_client", lambda: pytest.fail("a request would have left"))
    for url in ("http://127.0.0.1/", "http://192.168.1.1/admin", "http://169.254.169.254/", "file:///etc/passwd"):
        assert net.get(url)[0] == 0


@pytest.mark.parametrize("sentence", [
    "Our company is run entirely by AI agents.", "We are an AI-native company.",
    "About 90% of all commits carry a co-author trailer from an AI.", "Acme is a zero-employee business."])
def test_a_claim_about_who_does_the_work_is_seen(sentence):
    assert probe.STRONG.search(sentence)


@pytest.mark.parametrize("sentence", ["We sell AI to enterprises.", "Our AI agents help your team book flights."])
def test_selling_ai_is_not_that_claim(sentence):
    assert not probe.STRONG.search(sentence)


def found(**kw):
    return {"alive": True, "strong": 0, "weak": 0, "surfaces": [], "org": {}, "output": [], "invest": []} | kw


def test_worth_asks_for_a_reason():
    assert probe.worth(found(weak=2, surfaces=["llms.txt"])) == 0
    assert probe.worth(found(strong=1)) > 0
    assert probe.worth(found(org={"numberOfEmployees": 1})) > 0
    assert probe.worth(found(alive=False, strong=5)) == 0


def test_a_skipped_source_says_nothing():
    net.write_rows("candidates_alchemy.jsonl", [harvest.row("alchemy", "a.io")])
    net.write_rows("candidates_yc.jsonl", [harvest.row("yc", "b.io")])
    assert set(harvest.candidates()) == {"a.io", "b.io"}
    assert set(harvest.candidates(("alchemy",))) == {"b.io"}


def test_the_line_is_the_lower_anchor_and_only_when_both_were_scored():
    verdicts = {"x.io": {"a": 3, "b": 3}, "y.io": {"a": 2, "b": 2}}
    assert run.line_of(verdicts, ["x.io", "y.io"]) == (4, True)
    assert run.line_of(verdicts, ["x.io", "z.io"]) == (run.DEFAULT_LINE, False)


def test_one_parent_groups_two_sites():
    a = run.group_key("a.io", {}, {"org": {"name": "Acme"}})
    b = run.group_key("b.io", {}, {"org": {"name": "Acme Bio", "parentOrganization": "Acme"}})
    assert a == b == "acme"
