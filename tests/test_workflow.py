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


def fake_salesforce(by_domain=None, legacy=None, opp_exists=False):
    seen = []

    def handler(req: httpx.Request):
        body = json.loads(req.content) if req.content else None
        seen.append((req.method, req.url.path, req.url.params.get("q"), body))
        if req.url.path == "/services/data/":
            return httpx.Response(200, json=[{"version": "61.0", "url": "/services/data/v61.0"}, {"version": "66.0", "url": "/services/data/v66.0"}])
        if req.url.path.endswith("/query"):
            q = req.url.params["q"]
            if "FROM RecordType" in q:
                hit = "012SPONSOR"
            elif "FROM Pricebook2" in q:
                hit = "01sSTD"
            elif "Prospector_Key__c =" in q:
                hit = "006OPP" if opp_exists else None
            else:
                hit = by_domain if "Website_Domain__c =" in q else legacy
            return httpx.Response(200, json={"records": [{"Id": hit}] if hit else []})
        if req.method == "PATCH" and "/sobjects/Account/" in req.url.path:
            return httpx.Response(204)
        if req.url.path.endswith("/composite"):
            acc_new = not (by_domain or legacy)
            return httpx.Response(200, json={"compositeResponse": [
                {"referenceId": "acc", "httpStatusCode": 201 if acc_new else 200, "body": {"id": by_domain or legacy or "001NEW", "created": acc_new}},
                {"referenceId": "opp", "httpStatusCode": 200 if opp_exists else 201, "body": {"id": "006OPP", "created": not opp_exists}}]})
        if req.url.path.endswith("/Task"):
            return httpx.Response(201, json={"id": "00TNEW"})
        return httpx.Response(404, json=[{"message": "unexpected"}])

    return Salesforce(Org("https://example.my.salesforce.com", "tok"), transport=httpx.MockTransport(handler)), seen


def test_new_brand_upserts_account_and_opportunity_in_one_composite_call():
    sf, seen = fake_salesforce()
    ids = sf.sync(good_profile(), "Durban Coastal Arena", "Mosh", [URL_A])
    assert ids["account_created"] and ids["opportunity_created"] and ids["task_id"] == "00TNEW"
    assert all(p.startswith("/services/data/v66.0") for _, p, _, _ in seen[1:])  # newest API version
    comp = next(b for m, p, _, b in seen if p.endswith("/composite"))
    acc, opp = comp["compositeRequest"]
    assert comp["allOrNone"] and acc["url"].endswith("/Account/Website_Domain__c/brand.example.com")
    assert acc["body"]["Research_Status__c"] == "Approved" and acc["body"]["Reviewed_By__c"] == "Mosh"
    assert opp["url"].endswith("/Opportunity/Prospector_Key__c/brand.example.com--durban-coastal-arena")
    assert opp["body"]["AccountId"] == "@{acc.id}" and opp["body"]["StageName"] == "Research"
    assert opp["body"]["RecordTypeId"] == "012SPONSOR" and opp["body"]["Pricebook2Id"] == "01sSTD"
    task = next(b for m, p, _, b in seen if p.endswith("/Task"))
    assert task["WhatId"] == "006OPP" and URL_A in task["Description"]


def test_resync_updates_and_adds_no_second_task():
    sf, seen = fake_salesforce(by_domain="001OLD", opp_exists=True)
    ids = sf.sync(good_profile(), "Durban Coastal Arena", "Mosh")
    assert ids["account_id"] == "001OLD" and not ids["account_created"] and not ids["opportunity_created"] and ids["task_id"] is None
    assert not any(p.endswith("/Task") for _, p, _, _ in seen)
    opp = next(b for m, p, _, b in seen if p.endswith("/composite"))["compositeRequest"][1]["body"]
    assert "StageName" not in opp and "RecordTypeId" not in opp  # a progressed deal is never reset


def test_record_created_before_the_domain_field_is_adopted_not_duplicated():
    sf, seen = fake_salesforce(legacy="001LEGACY")
    ids = sf.sync(good_profile(brand="O'Brien & Co"), "Arena", "Mosh")
    assert ids["adopted_existing"] and ids["account_id"] == "001LEGACY" and not ids["account_created"]
    stamp = next(b for m, p, _, b in seen if m == "PATCH" and p.endswith("/Account/001LEGACY"))
    assert stamp == {"Website_Domain__c": "brand.example.com"}
    q = next(q for _, p, q, _ in seen if p.endswith("/query") and "Name =" in (q or ""))
    assert "O\\'Brien" in q  # SOQL-escaped


def test_brand_without_a_website_is_refused():
    sf, _ = fake_salesforce()
    with pytest.raises(ValueError, match="no website"):
        sf.sync(good_profile(website=""), "Arena", "Mosh")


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


def fake_queue(requests):
    seen = []

    def handler(req: httpx.Request):
        body = json.loads(req.content) if req.content else None
        seen.append((req.method, req.url.path, body))
        if req.url.path == "/services/data/":
            return httpx.Response(200, json=[{"version": "66.0", "url": "/services/data/v66.0"}])
        if req.url.path.endswith("/query"):
            return httpx.Response(200, json={"records": requests})
        if req.method == "PATCH":
            return httpx.Response(204)
        if req.url.path.endswith("/Task"):
            return httpx.Response(201, json={"id": "00TREV"})
        return httpx.Response(404, json=[{"message": "unexpected"}])

    return Salesforce(Org("https://example.my.salesforce.com", "tok"), transport=httpx.MockTransport(handler)), seen


def queued(brand="Acme Bank", prop="Durban Coastal Arena"):
    return {"Id": "a00REQ", "Name": "RR-0001", "Brand__c": brand, "Property__c": prop, "Account__c": "001ACC", "CreatedById": "005USR"}


def test_worker_reuses_recent_research_at_no_cost(tmp_path, monkeypatch):
    from brand_prospector import cli, worker
    monkeypatch.setattr(cli, "PROFILES", tmp_path)
    monkeypatch.setattr(cli, "LOG", tmp_path / "log.jsonl")
    cli.save({"key": "Acme Bank", "brand": "Acme Bank", "property": "Durban Coastal Arena", "status": "ready_for_review",
              "researched_at": cli.now(), "cost_usd": 0.6, "sources": [URL_A], "profile": good_profile().model_dump(),
              "qa": {"problems": [], "warnings": []}})
    sf, seen = fake_queue([queued()])
    called = []
    out = worker.run_once(sf, research=lambda *a: called.append(a))
    assert out == [{"request": "RR-0001", "brand": "Acme Bank", "reused": True, "status": "Ready for Review", "cost_usd": 0.0}]
    assert not called  # no paid research
    patches = [b for m, p, b in seen if m == "PATCH"]
    assert patches[0] == {"Status__c": "In Progress"}  # claimed first
    assert patches[1]["Status__c"] == "Ready for Review" and "Draft email (not sent)" in patches[1]["Result__c"]
    assert patches[2]["Research_Status__c"] == "Researched"  # the account needs a fresh human approval
    task = next(b for m, p, b in seen if p.endswith("/Task"))
    assert task["OwnerId"] == "005USR" and task["WhatId"] == "001ACC"


def test_worker_marks_failures_instead_of_leaving_requests_stuck(tmp_path, monkeypatch):
    from brand_prospector import cli, worker
    monkeypatch.setattr(cli, "PROFILES", tmp_path)
    monkeypatch.setattr(cli, "LOG", tmp_path / "log.jsonl")
    sf, seen = fake_queue([queued(prop="Unknown Stadium")])
    out = worker.run_once(sf, research=lambda *a: pytest.fail("must not research without a property brief"))
    assert out[0]["status"] == "Failed" and "No brief" in out[0]["error"]
    assert [b for m, p, b in seen if m == "PATCH"][-1]["Status__c"] == "Failed"


def test_worker_handles_profiles_already_approved_or_synced(tmp_path, monkeypatch):
    from brand_prospector import cli, worker
    monkeypatch.setattr(cli, "PROFILES", tmp_path)
    monkeypatch.setattr(cli, "LOG", tmp_path / "log.jsonl")
    cli.save({"key": "Acme Bank", "brand": "Acme Bank", "property": "Durban Coastal Arena", "status": "synced",
              "researched_at": cli.now(), "cost_usd": 0.6, "sources": [], "profile": good_profile().model_dump(),
              "qa": {"problems": [], "warnings": []}})
    sf, _ = fake_queue([queued()])
    assert worker.run_once(sf, research=lambda *a: None)[0]["status"] == "Ready for Review"
