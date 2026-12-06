"""Write an approved profile to Salesforce with the standard REST API: one Account (found or created, never
duplicated) and one follow-up Task holding the reviewed outreach draft. Standard objects and fields only, so it
works in a fresh Developer Edition org without customisation.

Credentials: SF_INSTANCE_URL + SF_ACCESS_TOKEN (any OAuth integration), or SF_TARGET_ORG naming an org logged in
with the Salesforce CLI (`sf org login web --alias prospector`). Current CLI versions no longer hand out a usable
access token, so with SF_TARGET_ORG every request goes through `sf api request rest`, which signs it with the CLI's
own login. The client code is the same either way: only the transport changes.
"""

from __future__ import annotations

import json
import re
import os
import subprocess
from dataclasses import dataclass
from datetime import date, timedelta
from urllib.parse import urlparse

import httpx

from .research import BrandProfile


@dataclass
class Org:
    instance_url: str
    token: str
    transport: httpx.BaseTransport | None = None


class SfCliTransport(httpx.BaseTransport):
    """Sends each request through `sf api request rest`, so the Salesforce CLI's login signs it."""

    def __init__(self, alias: str):
        self.alias = alias

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        path = request.url.raw_path.decode()
        cmd = ["sf", "api", "request", "rest", path, "--target-org", self.alias, "--method", request.method, "--include",
               "--header", "Content-Type: application/json"]
        if request.content:
            cmd += ["--body", "-"]
        elif request.method == "DELETE":  # the CLI refuses a DELETE without a body; Salesforce ignores this one
            cmd += ["--body", "{}"]
        r = subprocess.run(cmd, input=request.content.decode() if request.content else None, capture_output=True, text=True)
        # Output: "HTTP/1.1 200", then "name: value" header lines, then the body (no blank line between them)
        lines = r.stdout.replace("\r\n", "\n").split("\n")
        try:
            status = int(lines[0].split()[1])
        except (IndexError, ValueError):
            raise RuntimeError(f"Salesforce CLI request failed: {(r.stderr or r.stdout)[:300]}")
        i = 1
        while i < len(lines) and re.match(r"^[A-Za-z0-9-]+: ", lines[i]):
            i += 1
        body = "\n".join(lines[i:]).strip()
        return httpx.Response(status, content=body.encode(), request=request)


def connect() -> Org:
    if os.environ.get("SF_INSTANCE_URL") and os.environ.get("SF_ACCESS_TOKEN"):
        return Org(os.environ["SF_INSTANCE_URL"].rstrip("/"), os.environ["SF_ACCESS_TOKEN"])
    alias = os.environ.get("SF_TARGET_ORG")
    if not alias:
        raise SystemExit("Set SF_TARGET_ORG (after `sf org login web --alias <name>`) or SF_INSTANCE_URL + SF_ACCESS_TOKEN")
    r = subprocess.run(["sf", "org", "display", "--target-org", alias, "--json"], capture_output=True, text=True)
    res = json.loads(r.stdout or "{}").get("result") or {}
    if res.get("connectedStatus") != "Connected":
        raise SystemExit(f"Salesforce CLI has no session for '{alias}': run `sf org login web --alias {alias}`")
    return Org(res["instanceUrl"].rstrip("/"), "", SfCliTransport(alias))


def domain(url: str) -> str:
    host = urlparse(url if "//" in url else "https://" + url).netloc.lower()
    return host.removeprefix("www.")


def soql_quote(s: str) -> str:
    return s.replace("\\", "\\\\").replace("'", "\\'")


class Salesforce:
    def __init__(self, org: Org, transport: httpx.BaseTransport | None = None):
        self.http = httpx.Client(base_url=org.instance_url, transport=transport or org.transport, timeout=60,
                                 headers={"Authorization": f"Bearer {org.token}"} if org.token else {})
        versions = self._ok(self.http.get("/services/data/"))
        self.base = max(versions, key=lambda v: float(v["version"]))["url"]

    @staticmethod
    def _ok(r: httpx.Response):
        if r.status_code >= 400:
            raise RuntimeError(f"Salesforce {r.request.method} {r.request.url.path} -> {r.status_code}: {r.text[:300]}")
        return r.json() if r.content else None

    def one(self, soql: str) -> str | None:
        """Id of the first record a query returns, or None."""
        recs = self._ok(self.http.get(f"{self.base}/query", params={"q": soql + " LIMIT 1"}))["records"]
        return recs[0]["Id"] if recs else None

    def find_account(self, name: str, website: str) -> str | None:
        """Fallback match for records created before Website_Domain__c existed: same name or same website."""
        d = domain(website)
        q = f"SELECT Id FROM Account WHERE Name = '{soql_quote(name)}'"
        if d:
            q += f" OR Website LIKE '%{soql_quote(d)}%'"
        recs = self._ok(self.http.get(f"{self.base}/query", params={"q": q + " LIMIT 1"}))["records"]
        return recs[0]["Id"] if recs else None

    def adopt_existing(self, name: str, website: str, d: str) -> bool:
        """If no Account carries this domain yet but one matches by name or website, stamp the domain on it, so the
        upsert below updates that record instead of creating a duplicate. Returns True if one was adopted."""
        q = f"SELECT Id FROM Account WHERE Website_Domain__c = '{soql_quote(d)}' LIMIT 1"
        if self._ok(self.http.get(f"{self.base}/query", params={"q": q}))["records"]:
            return False
        legacy = self.find_account(name, website)
        if legacy:
            self._ok(self.http.patch(f"{self.base}/sobjects/Account/{legacy}", json={"Website_Domain__c": d}))
        return bool(legacy)

    def sync(self, p: BrandProfile, property_name: str, reviewer: str, sources: list[str] | None = None) -> dict:
        """Account + Opportunity in one all-or-nothing composite request, both upserted on external IDs; a follow-up
        Task with the approved draft only when the Opportunity is new. Returns the record ids."""
        d = domain(p.website)
        if not d:
            raise ValueError(f"{p.brand}: no website, so no domain to match on; add it before syncing")
        adopted = self.adopt_existing(p.brand, p.website, d)
        key = f"{d}--{re.sub(r'[^a-z0-9]+', '-', property_name.lower()).strip('-')}"
        description = (f"{p.summary}\n\nFit for {property_name}: {p.fit_score}/5. {p.fit_rationale}\n"
                       f"Approach: {p.suggested_contact_role}.")[:32000]
        account = {"Name": p.brand, "Website": p.website, "Industry": p.industry[:40], "Description": description,
                   "Fit_Score__c": p.fit_score, "Research_Status__c": "Approved", "Reviewed_By__c": reviewer[:80],
                   "Last_Researched__c": date.today().isoformat(),
                   "Research_Sources__c": "\n".join(sources or sorted({s.source_url for s in p.sponsorships}))[:32000]}
        opportunity = {"Name": f"{p.brand} - {property_name}"[:120], "AccountId": "@{acc.id}", "Property__c": property_name[:120],
                       "Description": p.fit_rationale[:32000]}
        if not self.one(f"SELECT Id FROM Opportunity WHERE Prospector_Key__c = '{soql_quote(key)}'"):
            # Only a new deal gets a record type, first stage, close date and price book: a re-sync must never move
            # a deal the sales team has already progressed back to the start.
            opportunity.update({"StageName": "Research", "CloseDate": (date.today() + timedelta(days=90)).isoformat()})
            if rt := self.one("SELECT Id FROM RecordType WHERE SobjectType = 'Opportunity' AND DeveloperName = 'Sponsorship'"):
                opportunity["RecordTypeId"] = rt
            if pb := self.one("SELECT Id FROM Pricebook2 WHERE IsStandard = true"):
                opportunity["Pricebook2Id"] = pb
        v = self.base
        result = self._ok(self.http.post(f"{v}/composite", json={"allOrNone": True, "compositeRequest": [
            {"method": "PATCH", "url": f"{v}/sobjects/Account/Website_Domain__c/{d}", "referenceId": "acc", "body": account},
            {"method": "PATCH", "url": f"{v}/sobjects/Opportunity/Prospector_Key__c/{key}", "referenceId": "opp", "body": opportunity},
        ]}))
        by_ref = {r["referenceId"]: r for r in result["compositeResponse"]}
        for ref, r in by_ref.items():
            if r["httpStatusCode"] >= 400:
                raise RuntimeError(f"Salesforce rejected the {ref} write: {json.dumps(r['body'])[:300]}")
        acc, opp = by_ref["acc"]["body"], by_ref["opp"]["body"]
        task_id = None
        if opp.get("created"):
            task_id = self._ok(self.http.post(f"{v}/sobjects/Task", json={
                "WhatId": opp["id"], "Subject": f"Send sponsorship intro: {property_name}"[:255], "Status": "Not Started",
                "Priority": "Normal", "ActivityDate": (date.today() + timedelta(days=3)).isoformat(),
                "Description": f"Subject: {p.outreach.subject}\n\n{p.outreach.body}\n\nSources: " + ", ".join(p.outreach.facts_used)}))["id"]
        return {"account_id": acc["id"], "account_created": bool(acc.get("created")) and not adopted, "adopted_existing": adopted,
                "opportunity_id": opp["id"], "opportunity_created": bool(opp.get("created")), "task_id": task_id}
