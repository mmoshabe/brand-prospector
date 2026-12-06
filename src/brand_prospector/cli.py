"""prospect: research brands, check the drafts, approve, sync to Salesforce, and report on how the agent performs.

    prospect research "Brand A" "Brand B" --property properties/durban-coastal-arena.yaml
    prospect review brand-a
    prospect approve brand-a --reviewer "Your Name"      # only drafts that passed the checks
    prospect sync brand-a                                 # approved drafts only: Account + follow-up Task
    prospect report                                       # pass rate, common problems, cost, approvals, syncs
    prospect worker                                       # process Research Requests queued from Salesforce
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

import yaml
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[2]
RUNS = ROOT / "runs"
PROFILES = RUNS / "profiles"
LOG = RUNS / "log.jsonl"


def slug(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def log(event: str, **kw) -> None:
    RUNS.mkdir(exist_ok=True)
    with LOG.open("a") as f:
        f.write(json.dumps({"ts": now(), "event": event, **kw}) + "\n")


def load(s: str) -> dict:
    """Find a profile by the name it was researched under; a unique prefix ("capitec") is enough."""
    p = PROFILES / f"{slug(s)}.json"
    if not p.exists():
        matches = sorted(PROFILES.glob(f"{slug(s)}*.json"))
        if len(matches) != 1:
            names = ", ".join(m.stem for m in sorted(PROFILES.glob("*.json"))) or "none yet"
            raise SystemExit(f"No single profile matches '{slug(s)}'. Profiles: {names}")
        p = matches[0]
    return json.loads(p.read_text())


def save(rec: dict) -> None:
    PROFILES.mkdir(parents=True, exist_ok=True)
    (PROFILES / f"{slug(rec.get('key') or rec['brand'])}.json").write_text(json.dumps(rec, indent=2))


def brief_text(path: str) -> tuple[str, str]:
    data = yaml.safe_load(Path(path).read_text())
    return data["name"], yaml.safe_dump(data, sort_keys=False, allow_unicode=True)


def show(rec: dict) -> None:
    p = rec.get("profile") or {}
    print(f"\n=== {rec['brand']}  [{rec['status']}]  fit {p.get('fit_score', '?')}/5  ${rec['cost_usd']}")
    if p:
        print(p["summary"])
        for s in p["sponsorships"][:5]:
            print(f"  - {s['property']} ({s['kind']}, {s['period']})  {s['source_url']}")
        for c in p["conflicts"]:
            print(f"  ! conflict: {c['point']}  {c['source_url']}")
        print(f"Approach: {p['suggested_contact_role']}\nWhy: {p['fit_rationale']}")
        print(f"\nSubject: {p['outreach']['subject']}\n{p['outreach']['body']}")
    for x in rec["qa"]["problems"]:
        print(f"  FIX: {x}")
    for x in rec["qa"]["warnings"]:
        print(f"  check: {x}")


def research_one(brand: str, name: str, brief: str) -> dict:
    """Research, structure and check one brand; save the profile and log the run. Shared by the CLI and the worker."""
    from .qa import check
    from .research import MODEL, research, structure

    r = research(brand, brief)
    profile, problem = (None, "research declined") if r.refused else structure(r, brief)
    qa = check(profile, r, brief) if profile else None
    problems = qa.problems if qa else [problem]
    status = "ready_for_review" if profile and not problems else "needs_fix"
    rec = {"key": brand, "brand": profile.brand if profile else brand, "property": name, "status": status, "model": MODEL,
           "researched_at": now(), "cost_usd": r.cost(), "searches": r.searches, "sources": sorted(r.urls),
           "profile": profile.model_dump() if profile else None,
           "qa": {"problems": problems, "warnings": qa.warnings if qa else []}}
    save(rec)
    log("researched", brand=rec["brand"], status=status, problems=problems, cost_usd=rec["cost_usd"],
        searches=r.searches, fit=profile.fit_score if profile else None)
    return rec


def cmd_research(a) -> int:
    name, brief = brief_text(a.property)
    worst = 0
    for brand in a.brands:
        rec = research_one(brand, name, brief)
        show(rec)
        worst = max(worst, rec["status"] == "needs_fix")
    return worst


def cmd_worker(a) -> int:
    from .salesforce import Salesforce, connect
    from .worker import run_once

    done = run_once(Salesforce(connect()), reuse_days=a.reuse_days, max_requests=a.max)
    for d in done:
        print(f"{d['request']}: {d['brand']} -> {d['status']}" + (" (reused recent research, $0)" if d.get("reused") else f" (${d.get('cost_usd', 0)})"))
    if not done:
        print("No new research requests.")
    return 0


def cmd_review(a) -> int:
    show(load(a.brand))
    return 0


def cmd_approve(a) -> int:
    rec = load(a.brand)
    if rec["status"] != "ready_for_review" and not a.override:
        raise SystemExit("This draft failed its checks. Fix and re-run research, or approve with --override \"reason\".")
    rec.update(status="approved", approved_by=a.reviewer, approved_at=now(), override=a.override)
    save(rec)
    log("approved", brand=rec["brand"], reviewer=a.reviewer, override=a.override)
    print(f"Approved by {a.reviewer}: {rec['brand']}")
    return 0


def cmd_sync(a) -> int:
    from .research import BrandProfile
    from .salesforce import Salesforce, connect

    rec = load(a.brand)
    if rec["status"] not in ("approved", "synced"):
        raise SystemExit("Only approved profiles go to Salesforce. Run `prospect approve` first.")
    ids = Salesforce(connect()).sync(BrandProfile(**rec["profile"]), rec["property"], rec["approved_by"], rec.get("sources"))
    rec.update(status="synced", synced_at=now(), salesforce=ids)
    save(rec)
    log("synced", brand=rec["brand"], **ids)
    acct = "created" if ids["account_created"] else ("existing record adopted" if ids["adopted_existing"] else "updated, no duplicate")
    print(f"Salesforce: Account {ids['account_id']} ({acct}); Opportunity {ids['opportunity_id']} "
          f"({'created at Prospecting' if ids['opportunity_created'] else 'updated'}); "
          + (f"follow-up Task {ids['task_id']}" if ids["task_id"] else "no new Task (opportunity already had one)"))
    return 0


def cmd_report(a) -> int:
    events = [json.loads(line) for line in LOG.read_text().splitlines()] if LOG.exists() else []
    res = [e for e in events if e["event"] == "researched"]
    if not res:
        print("No runs yet.")
        return 0
    passed = sum(e["status"] == "ready_for_review" for e in res)
    problems = Counter(re.sub(r"[:'].*", "", p) for e in res for p in e["problems"])
    cost = sum(e["cost_usd"] for e in res)
    print(f"Brands researched: {len(res)}   passed checks first time: {passed} ({passed / len(res):.0%})")
    print(f"Approved: {sum(e['event'] == 'approved' for e in events)} (overrides: {sum(bool(e.get('override')) for e in events if e['event'] == 'approved')})"
          f"   synced to Salesforce: {sum(e['event'] == 'synced' for e in events)}")
    print(f"Cost: ${cost:.2f} total, ${cost / len(res):.3f} per brand; {sum(e['searches'] for e in res)} web searches")
    if problems:
        print("Most common problems:")
        for p, n in problems.most_common(5):
            print(f"  {n} x {p}")
    return 0


def main() -> int:
    load_dotenv(ROOT / ".env")
    ap = argparse.ArgumentParser(prog="prospect")
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("research")
    r.add_argument("brands", nargs="+")
    r.add_argument("--property", required=True)
    for name in ("review", "sync"):
        sub.add_parser(name).add_argument("brand")
    ap_ = sub.add_parser("approve")
    ap_.add_argument("brand")
    ap_.add_argument("--reviewer", required=True)
    ap_.add_argument("--override", default="", help="reason, to approve a draft that failed a check")
    sub.add_parser("report")
    w = sub.add_parser("worker", help="process Research Requests queued in Salesforce")
    w.add_argument("--reuse-days", type=int, default=30, help="reuse a profile researched this recently (no cost)")
    w.add_argument("--max", type=int, default=5, help="most requests to process in one run (cost control)")
    a = ap.parse_args()
    return {"research": cmd_research, "review": cmd_review, "approve": cmd_approve, "sync": cmd_sync, "report": cmd_report, "worker": cmd_worker}[a.cmd](a)


if __name__ == "__main__":
    sys.exit(main())
