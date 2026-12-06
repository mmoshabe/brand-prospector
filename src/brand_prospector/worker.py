"""Process Research Requests queued in Salesforce.

A salesperson clicks "Request Brand Research" on an Account (a screen flow), which creates a Research_Request__c with
Status New. This worker claims each new request, researches the brand (or reuses a profile researched in the last
`reuse_days`, at no cost), writes the result back to the request and the Account, and gives the requester a review
task. Approval then happens in Salesforce: setting Research Status = Approved needs a reviewer's name (validation
rule), and only then can the opportunity move past Prospecting.

Run it on a schedule (cron, n8n, a GitHub Action) or by hand: `prospect worker`.
"""

from __future__ import annotations

from datetime import date, datetime, timezone
from pathlib import Path

import yaml

from . import cli

STATUS = {"ready_for_review": ("Ready for Review", "Researched"), "needs_fix": ("Needs Fix", "Needs Fix")}


def property_brief(name: str) -> tuple[str, str] | None:
    for f in sorted((cli.ROOT / "properties").glob("*.yaml")):
        data = yaml.safe_load(f.read_text())
        if data.get("name", "").strip().lower() == name.strip().lower():
            return data["name"], yaml.safe_dump(data, sort_keys=False, allow_unicode=True)
    return None


def recent_profile(brand: str, property_name: str, reuse_days: int) -> dict | None:
    try:
        rec = cli.load(brand)
    except SystemExit:
        return None
    when = datetime.fromisoformat(rec.get("researched_at", "1970-01-01T00:00:00+00:00"))
    fresh = (datetime.now(timezone.utc) - when).days <= reuse_days
    return rec if fresh and rec.get("profile") and rec.get("property", "").lower() == property_name.lower() else None


def result_text(rec: dict) -> str:
    p = rec["profile"] or {}
    lines = [p.get("summary", ""), "", f"Fit: {p.get('fit_score', '?')}/5. {p.get('fit_rationale', '')}",
             f"Approach: {p.get('suggested_contact_role', '')}", "", "Sponsorships:"]
    lines += [f"- {s['property']} ({s['kind']}, {s['period']}) {s['source_url']}" for s in p.get("sponsorships", [])]
    if p.get("conflicts"):
        lines += ["", "Conflicts:"] + [f"- {c['point']} {c['source_url']}" for c in p["conflicts"]]
    if rec["qa"]["problems"]:
        lines += ["", "FAILED CHECKS (fix before approving):"] + [f"- {x}" for x in rec["qa"]["problems"]]
    if p.get("outreach"):
        lines += ["", "Draft email (not sent):", f"Subject: {p['outreach']['subject']}", "", p["outreach"]["body"]]
    return "\n".join(lines)[:32000]


def run_once(sf, reuse_days: int = 30, max_requests: int = 5, research=cli.research_one) -> list[dict]:
    v = sf.base
    q = ("SELECT Id, Name, Brand__c, Property__c, Account__c, CreatedById FROM Research_Request__c "
         f"WHERE Status__c = 'New' ORDER BY CreatedDate LIMIT {int(max_requests)}")
    done = []
    for req in sf._ok(sf.http.get(f"{v}/query", params={"q": q}))["records"]:
        rid, brand, prop = req["Id"], req["Brand__c"], req["Property__c"]
        sf._ok(sf.http.patch(f"{v}/sobjects/Research_Request__c/{rid}", json={"Status__c": "In Progress"}))  # claim it
        out = {"request": req["Name"], "brand": brand}
        try:
            found = property_brief(prop)
            if not found:
                raise ValueError(f"No brief for property '{prop}': add properties/<name>.yaml")
            rec = recent_profile(brand, prop, reuse_days)
            out["reused"] = rec is not None
            if rec is None:
                rec = research(brand, *found)
            passed = rec.get("profile") and not rec["qa"]["problems"]  # approved/synced profiles passed their checks too
            req_status, acc_status = STATUS["ready_for_review" if passed else "needs_fix"]
            cost = 0.0 if out["reused"] else rec["cost_usd"]
            sf._ok(sf.http.patch(f"{v}/sobjects/Research_Request__c/{rid}", json={
                "Status__c": req_status, "Result__c": result_text(rec), "Cost_USD__c": cost,
                "Fit_Score__c": (rec["profile"] or {}).get("fit_score")}))
            if req["Account__c"]:
                p = rec["profile"] or {}
                sf._ok(sf.http.patch(f"{v}/sobjects/Account/{req['Account__c']}", json={
                    "Research_Status__c": acc_status, "Fit_Score__c": p.get("fit_score"),
                    "Last_Researched__c": rec["researched_at"][:10], "Research_Sources__c": "\n".join(rec.get("sources", []))[:32000]}))
            sf._ok(sf.http.post(f"{v}/sobjects/Task", json={
                "WhatId": req["Account__c"] or rid, "OwnerId": req["CreatedById"], "Status": "Not Started",
                "Subject": f"Review AI brand research: {brand} ({req['Name']})"[:255], "ActivityDate": date.today().isoformat(),
                "Description": (f"{req['Name']} is {req_status}. Read the result on the request. To approve, set Research Status "
                                "to Approved and enter your name in Research Reviewed By on the account.")}))
            out.update(status=req_status, cost_usd=cost)
            cli.log("worker", request=req["Name"], brand=brand, status=req_status, reused=out["reused"], cost_usd=cost)
        except Exception as e:  # never leave a request stuck In Progress
            sf.http.patch(f"{v}/sobjects/Research_Request__c/{rid}", json={"Status__c": "Failed", "Result__c": f"Error: {e}"[:32000]})
            out.update(status="Failed", error=str(e))
            cli.log("worker", request=req["Name"], brand=brand, status="Failed", error=str(e)[:300])
        done.append(out)
    return done
