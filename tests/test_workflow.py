import json
from types import SimpleNamespace as NS

import httpx
import pytest

from brand_prospector import qa as qa_mod
from brand_prospector.research import BrandProfile, Research, research, structure
from brand_prospector.salesforce import Org, Salesforce

BRIEF = "name: Durban Coastal Arena\ntype: 28,000 seats\nopportunity: Naming rights (10 years)"
URL_A, URL_B = "https://news.example.com/brand-signs-rugby-deal", "https://brand.example.com/about"


def usage(i=1000, o=200, searches=0):
    return NS(input_tokens=i, output_tokens=o, server_tool_use=NS(web_search_requests=searches))


class FakeMessages:
    def __init__(self, responses):
        self.responses, self.calls = list(responses), []

    def create(self, **kw):
        self.calls.append(kw)
        return self.responses.pop(0)


def fake_client(responses):
    m = FakeMessages(responses)
    return NS(messages=m, beta=NS(messages=m)), m


def search_block(*urls):
    return NS(type="web_search_tool_result", content=[NS(type="web_search_result", url=u, title="t") for u in urls])


def good_profile(**over):
    data = dict(
        brand="Acme Bank", website="https://brand.example.com", industry="Banking", headquarters="Johannesburg",
        summary="Acme Bank sponsors rugby.",
        sponsorships=[dict(property="Sharks Rugby", kind="official partner", period="2024", source_url=URL_A)],
        marketing_priorities=[dict(point="Youth financial literacy", source_url=URL_B)], conflicts=[],
        fit_score=4, fit_rationale="Strong KZN fan overlap.", suggested_contact_role="Head of Sponsorship",
        outreach=dict(subject="Durban Coastal Arena naming rights", facts_used=[URL_A],
                      body=" ".join(["Acme Bank's partnership with Sharks Rugby shows how much KwaZulu-Natal fans matter to you."]
                                    + ["We would value a short conversation about the naming rights opportunity at the arena."] * 6)),
        unknowns=[], status_hint="promising")
    data.update(over)
    return BrandProfile(**data)


def notes_research():
    return Research(brand="Acme Bank", notes=f"Acme Bank is an official partner of Sharks Rugby since 2024 [{URL_A}].",
                    urls={URL_A, URL_B})


def test_research_keeps_search_urls_resumes_paused_turns_and_uses_fallbacks():
    paused = NS(content=[search_block(URL_A)], stop_reason="pause_turn", usage=usage(searches=2))
    done = NS(content=[search_block(URL_B), NS(type="text", text="Notes [x]")], stop_reason="end_turn", usage=usage(searches=1))
    client, m = fake_client([paused, done])
    r = research("Acme Bank", BRIEF, client=client, model="claude-opus-5-5")
    assert r.urls == {URL_A, URL_B} and r.searches == 3 and r.notes == "Notes [x]"
    assert len(m.calls) == 2 and m.calls[1]["messages"][-1]["role"] == "assistant"  # paused turn sent back as-is
    assert m.calls[0]["fallbacks"] == "default" and m.calls[0]["tools"][0]["type"] == "web_search_20260209"
    assert r.cost("claude-opus-5-5") == round((2000 * 4 + 400 * 20) / 1e6 + 3 * 0.01, 4)


def test_search_errors_and_refusals_are_handled():
    err = NS(content=[NS(type="web_search_tool_result", content=NS(error_code="max_uses_exceeded"))], stop_reason="refusal", usage=usage())
    client, _ = fake_client([err])
    r = research("Acme Bank", BRIEF, client=client, model="claude-haiku-5-5")
    assert r.refused and r.urls == set()


def test_structure_returns_problem_instead_of_partial_profile():
    m = NS(parse=lambda **kw: NS(stop_reason="max_tokens", parsed_output=None, usage=usage()))
    profile, problem = structure(notes_research(), BRIEF, client=NS(messages=m))
    assert profile is None and "incomplete" in problem


def test_a_sourced_specific_draft_passes():
    res = qa_mod.check(good_profile(), notes_research(), BRIEF)
    assert res.passed, res.problems


def test_invented_sources_numbers_placeholders_and_filler_are_caught():
    bad = good_profile(
        sponsorships=[dict(property="Made-up FC", kind="jersey", period="2023", source_url="https://invented.example.org/x")],
        outreach=dict(subject="Hi", facts_used=[URL_A],
                      body="I hope this email finds you well, [Name]. " + "Our arena reaches 2 million fans, a game-changer. " * 10))
    probs = " | ".join(qa_mod.check(bad, notes_research(), BRIEF).problems)
    for expected in ("never returned", "placeholder", "filler", "2", "never names the brand"):
        assert expected in probs, expected


def test_conflict_with_high_fit_needs_explaining():
    p = good_profile(conflicts=[dict(point="Rival bank holds stadium category exclusivity", source_url=URL_B)], fit_score=5)
    assert any("conflict" in x for x in qa_mod.check(p, notes_research(), BRIEF).problems)


def fake_salesforce(existing=None):
    seen = []

    def handler(req: httpx.Request):
        seen.append((req.method, req.url.path, req.url.params.get("q"), json.loads(req.content) if req.content else None))
        if req.url.path == "/services/data/":
            return httpx.Response(200, json=[{"version": "61.0", "url": "/services/data/v61.0"}, {"version": "66.0", "url": "/services/data/v66.0"}])
        if req.url.path.endswith("/query"):
            return httpx.Response(200, json={"records": [{"Id": existing}] if existing else []})
        if req.method == "POST" and req.url.path.endswith("/Account"):
            return httpx.Response(201, json={"id": "001NEW"})
        if req.method == "PATCH":
            return httpx.Response(204)
        if req.url.path.endswith("/Task"):
            return httpx.Response(201, json={"id": "00TNEW"})
        return httpx.Response(404, json=[{"message": "unexpected"}])

    return Salesforce(Org("https://example.my.salesforce.com", "tok"), transport=httpx.MockTransport(handler)), seen


def test_new_brand_creates_account_and_task_on_latest_api_version():
    sf, seen = fake_salesforce()
    ids = sf.sync(good_profile(), "Durban Coastal Arena", "Mosh")
    assert ids == {"account_id": "001NEW", "account_created": True, "task_id": "00TNEW"}
    assert all(p.startswith("/services/data/v66.0") for _, p, _, _ in seen[1:])
    task = next(b for m, p, _, b in seen if p.endswith("/Task"))
    assert task["WhatId"] == "001NEW" and "Acme Bank" in task["Description"] and URL_A in task["Description"]


def test_existing_brand_is_updated_not_duplicated_and_soql_is_escaped():
    sf, seen = fake_salesforce(existing="001OLD")
    ids = sf.sync(good_profile(brand="O'Brien & Co"), "Arena", "Mosh")
    assert ids["account_id"] == "001OLD" and not ids["account_created"]
    assert not any(m == "POST" and p.endswith("/Account") for m, p, _, _ in seen)
    q = next(q for _, p, q, _ in seen if p.endswith("/query"))
    assert "O\\'Brien" in q and "brand.example.com" in q


def test_unapproved_or_failed_drafts_cannot_reach_salesforce(tmp_path, monkeypatch):
    from brand_prospector import cli
    monkeypatch.setattr(cli, "PROFILES", tmp_path)
    monkeypatch.setattr(cli, "LOG", tmp_path / "log.jsonl")
    cli.save({"brand": "Acme Bank", "status": "needs_fix", "profile": good_profile().model_dump(), "property": "Arena",
              "qa": {"problems": ["x"], "warnings": []}, "cost_usd": 0})
    with pytest.raises(SystemExit, match="Only approved"):
        cli.cmd_sync(NS(brand="Acme Bank"))
    with pytest.raises(SystemExit, match="failed its checks"):
        cli.cmd_approve(NS(brand="Acme Bank", reviewer="Mosh", override=""))
    cli.cmd_approve(NS(brand="Acme Bank", reviewer="Mosh", override="checked the source by hand"))
    assert cli.load("Acme Bank")["status"] == "approved"


def test_profiles_are_found_by_the_name_researched_or_a_prefix(tmp_path, monkeypatch):
    from brand_prospector import cli
    monkeypatch.setattr(cli, "PROFILES", tmp_path)
    cli.save({"key": "Capitec Bank", "brand": "Capitec Bank (Capitec Limited)", "status": "ready_for_review"})
    assert cli.load("Capitec Bank")["brand"].startswith("Capitec") and cli.load("capitec")["key"] == "Capitec Bank"
    with pytest.raises(SystemExit, match="Profiles: capitec-bank"):
        cli.load("toyota")
