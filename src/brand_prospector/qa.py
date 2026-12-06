"""Checks in code on every profile and outreach draft, before a person sees it.

The model is good at writing; it is not trusted on facts. These checks catch the failures that hurt most when the
email goes to a real brand: invented sources, invented numbers, unsourced claims, placeholders, generic filler,
and missed conflicts. Each problem is a plain sentence a reviewer can act on.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import urlparse

from .research import BrandProfile, Research

FILLER = ["i hope this email finds you well", "i hope this finds you well", "game-changer", "game changer",
          "revolutionary", "synergy", "world-class", "unparalleled", "guarantee", "once-in-a-lifetime", "circle back"]
PLACEHOLDER = re.compile(r"\[[^\]]{1,40}\]|\{[^}]{1,40}\}|<[A-Z][^>]{0,30}>|lorem ipsum", re.I)
NUMBER = re.compile(r"\b\d[\d,.]*\b")


@dataclass
class QAResult:
    problems: list[str]
    warnings: list[str]

    @property
    def passed(self) -> bool:
        return not self.problems


def _norm(url: str) -> str:
    p = urlparse(url.strip())
    return (p.netloc.lower().removeprefix("www.") + p.path.rstrip("/")).lower()


def check(profile: BrandProfile, research: Research, property_brief: str) -> QAResult:
    problems, warnings = [], []
    known = {_norm(u) for u in research.urls}

    def sourced(url: str, what: str):
        if not url or not url.startswith("http"):
            problems.append(f"{what} has no source")
        elif _norm(url) not in known:
            problems.append(f"{what} cites a source the search never returned: {url}")

    for s in profile.sponsorships:
        sourced(s.source_url, f"Sponsorship '{s.property}'")
    for p in profile.marketing_priorities:
        sourced(p.source_url, f"Marketing point '{p.point[:50]}'")
    for c in profile.conflicts:
        sourced(c.source_url, f"Conflict '{c.point[:50]}'")
    for u in profile.outreach.facts_used:
        sourced(u, "A fact used in the email")

    email = profile.outreach
    body_l = email.body.lower()
    words = len(email.body.split())
    if not 80 <= words <= 200:
        problems.append(f"Email is {words} words; keep it between 80 and 200")
    if len(email.subject) > 80 or not email.subject.strip():
        problems.append("Subject line is missing or too long")
    if PLACEHOLDER.search(email.subject + " " + email.body):
        problems.append("Email contains a placeholder (for example [Name])")
    if profile.brand.lower().split()[0] not in body_l:
        problems.append("Email never names the brand: it isn't personalised")
    if any(f in body_l for f in FILLER):
        problems.append("Email uses filler or overclaiming: " + ", ".join(f for f in FILLER if f in body_l))
    num = lambda t: {n.strip(".,").replace(",", "") for n in NUMBER.findall(t)} - {""}
    allowed = num(research.notes + " " + property_brief)
    invented = sorted(num(email.body) - allowed)  # whole numbers only: "2" doesn't hide inside "28,000"
    if invented:
        problems.append("Email has numbers that appear in neither the research nor the property brief: " + ", ".join(invented))
    if re.search(r"https?://", email.body):
        warnings.append("Email contains a link: check it before sending")

    if not 1 <= profile.fit_score <= 5:
        problems.append("Fit score must be 1-5")
    if profile.conflicts and profile.fit_score >= 4:
        problems.append("Fit is rated 4+ despite a recorded conflict: explain or lower it")
    if re.search(r"\b[A-Z][a-z]+ [A-Z][a-z]+\b", profile.suggested_contact_role) and not re.search(
            r"(head|director|manager|chief|vp|lead|officer|marketing|sponsorship|partnership)", profile.suggested_contact_role, re.I):
        problems.append("Suggested contact looks like a person's name; use a role")
    if not profile.sponsorships:
        warnings.append("No sponsorship history found: fit is a judgement, not evidence")
    if research.refused:
        problems.append("Research was declined by the model")
    return QAResult(problems, warnings)
