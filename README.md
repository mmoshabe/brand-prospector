# Brand prospector: sponsorship research with Claude, checked before it reaches Salesforce

A partnerships team needs to know, for each brand on a prospect list: what it already sponsors, what it cares about
right now, whether anything blocks a deal, and how to open the conversation. This does the first draft of that work
and keeps a person in charge of everything that leaves the building.

```
brand list ──► Claude + web search ──► research notes, every fact with its URL
           ──► Claude (structured output) ──► brand profile + outreach draft
           ──► checks in code ──► ready_for_review | needs_fix (with reasons)
           ──► a person approves ──► Salesforce: Account + Opportunity (upserted, never duplicated) + follow-up Task
           ──► run log ──► report: pass rate, common problems, cost per brand, approvals, syncs
```

## Why it's built this way

- **Claude researches and drafts; code checks; a person decides.** Nothing is sent and nothing is written to the CRM
  without an approval, and a draft that failed a check can only be approved with a written reason, which is logged.
- **Every fact carries a source, and the source must be real.** The code keeps every URL the web search actually
  returned; a profile that cites any other URL fails. The email may only mention facts listed with their sources.
- **The checks target what hurts with real brands:** invented sources, numbers that appear in neither the research
  nor the property brief, placeholders like `[Name]`, filler ("I hope this email finds you well", "game-changer"),
  emails that never name the brand, and a high fit score despite a known conflict (a rival already holds the category).
- **Roles, not people.** The profile suggests a role to approach ("Head of Sponsorship"), not a named person: no
  personal data is collected, which keeps the tool clear of POPIA and GDPR questions about scraped contacts.
- **Monitoring is built in.** Every run is logged; `prospect report` shows how often drafts pass first time and which
  problems recur, which is how you know whether a prompt change helped.
- **Standard Salesforce objects.** Accounts, Opportunities and Tasks, upserted on unique external IDs, so the sync
  can run any number of times without creating duplicates.

## Salesforce

The org setup is in [`salesforce/`](salesforce/README.md) as deployable source: custom fields, unique external IDs
for duplicate-proof upserts, validation rules that enforce the human approval inside Salesforce, a Flow that hands
proposals to the valuation team, a least-privilege permission set, and a pipeline report. The sync writes the Account
and Opportunity in one all-or-nothing composite request. Salespeople can also request research from a button on any
Account; the worker picks the request up and returns the result to Salesforce for review ([AUTOMATION.md](salesforce/AUTOMATION.md)).

The same org also powers [outreach-hub](https://github.com/mmoshabe/outreach-hub), the team version for an agency
with several clients: `Client__c` (each property's pitch, rep, partner categories and a confidential flag), deals per
brand and client, `Brand_Insight__c` (what a brand said it wants, so the next client in that region or sport can go
back to it), and n8n workflows that discover brands, import decision-makers, draft first emails into the rep's
mailbox and record every reply outcome. The single-property **Claim Brand** button and its one-rep-per-brand rules
are kept for teams that pitch one property.

## Running it

```bash
uv sync
cp .env.example .env                         # ANTHROPIC_API_KEY; optional CLAUDE_MODEL
uv run pytest                                # 15 offline tests: research loop, checks, approval gate, Salesforce writes
uv run prospect research "Brand A" "Brand B" --property properties/durban-coastal-arena.yaml
uv run prospect review brand-a
uv run prospect approve brand-a --reviewer "Your Name"
sf org login web --alias prospector          # once; then SF_TARGET_ORG=prospector in .env
(cd salesforce && sf project deploy start --target-org prospector --source-dir force-app)
uv run prospect sync brand-a
uv run prospect report
uv run prospect worker                       # process Research Requests queued from the Salesforce button
```

The property in `properties/` is fictional; the brands researched are real companies' public information.

## Limits

- Research quality depends on what is public; the profile lists what it couldn't establish under `unknowns`.
- The checks catch invented sources and numbers, not a real source misread. That is what the human review is for.
- One brand at a time, synchronously; a long list would use the Batches API or a queue.
