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

    def find_account(self, name: str, website: str) -> str | None:
        d = domain(website)
        q = f"SELECT Id FROM Account WHERE Name = '{soql_quote(name)}'"
        if d:
            q += f" OR Website LIKE '%{soql_quote(d)}%'"
        recs = self._ok(self.http.get(f"{self.base}/query", params={"q": q + " LIMIT 1"}))["records"]
        return recs[0]["Id"] if recs else None

    def sync(self, p: BrandProfile, property_name: str, reviewer: str) -> dict:
        """Upsert the Account, then add a Task with the approved draft. Returns the record ids."""
        description = (f"{p.summary}\n\nFit for {property_name}: {p.fit_score}/5. {p.fit_rationale}\n"
                       f"Approach: {p.suggested_contact_role}. Researched with AI, reviewed by {reviewer}.")[:32000]
        fields = {"Name": p.brand, "Website": p.website, "Industry": p.industry[:40], "Description": description}
        acc = self.find_account(p.brand, p.website)
        created = acc is None
        if created:
            acc = self._ok(self.http.post(f"{self.base}/sobjects/Account", json=fields))["id"]
        else:
            self._ok(self.http.patch(f"{self.base}/sobjects/Account/{acc}", json={k: v for k, v in fields.items() if k != "Name"}))
        task = self._ok(self.http.post(f"{self.base}/sobjects/Task", json={
            "WhatId": acc, "Subject": f"Send sponsorship intro: {property_name}"[:255], "Status": "Not Started",
            "Priority": "Normal", "ActivityDate": (date.today() + timedelta(days=3)).isoformat(),
            "Description": f"Subject: {p.outreach.subject}\n\n{p.outreach.body}\n\nSources: " + ", ".join(p.outreach.facts_used)}))["id"]
        return {"account_id": acc, "account_created": created, "task_id": task}
