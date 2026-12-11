# Salesforce setup for the brand prospector

The org configuration the integration relies on, kept as source (Salesforce DX) so it can be reviewed, versioned and
deployed to any org with one command, instead of being clicked together by hand and forgotten.

```bash
sf org login web --alias prospector
sf project deploy start --target-org prospector --source-dir force-app
sf org assign permset --name Brand_Prospector --target-org prospector
```

## What is in it, and why

| Piece | What it does | Why it matters |
|---|---|---|
| **Standard objects** | Brands are **Accounts**; each brand × property pairing is an **Opportunity**; follow-ups are **Tasks** | Reports, pipeline views and forecasting work out of the box. No custom objects that only one person understands |
| **Custom fields** | Account: Website Domain, Fit Score, Research Status, Reviewed By, Last Researched, Research Sources. Opportunity: Property, Partnership Tier, Prospector Key | The AI's output lands in fields a team can filter, report and audit, not in a free-text blob |
| **External IDs** | `Website_Domain__c` (unique) on Account, `Prospector_Key__c` (unique) on Opportunity | The integration **upserts**: "create or update the brand whose domain is capitecbank.co.za". Salesforce itself guarantees no duplicates, however often the sync runs |
| **Validation rules** | Fit score must be 1-5; "Approved" must name the reviewer; an AI-researched opportunity can't move past Prospecting until its brand research is approved | Data quality and the human-in-the-loop are enforced **inside Salesforce**, so they hold even when someone edits by hand or another tool writes to the org |
| **Record-triggered Flow** | When an opportunity reaches *Proposal/Price Quote*, the valuation team gets a high-priority task due in two days | The sales-to-valuation handoff happens every time, without anyone remembering to ask |
| **Permission set** | Read/edit on the research fields, create/edit on Accounts and Opportunities; no delete, no view-all | Least privilege: the integration user and reviewers get exactly what they need. Permission sets, not profile edits, are Salesforce's recommended way to grant access |
| **More automation** | A before-save Flow that normalises website domains, a scheduled Flow for stale research, and a **Request Brand Research** button (screen flow + Research Request queue) processed by the AI worker | See [AUTOMATION.md](AUTOMATION.md): what each does, which tool to use when, and the pitfalls |
| **Sponsorship sales process** | Stages Research → Outreach → Discovery Meeting → Valuation → Proposal → Negotiation → Contracted / Lost, each with its probability and forecast category; a **Sponsorship record type** and **business process**; a **Path** with key fields and coaching per stage | Sponsorship deals get their own pipeline without disturbing any other; reps see what "done" means at each stage |
| **Products and Price Book** | Eight sponsorship assets (naming rights, founding partner tiers, LED boards, app placement, suite, youth programme) with list prices ([seed_assets.py](seed_assets.py)) | A deal's amount comes from the assets added to it: the pipeline reflects the valuation, not a guess |
| **Formula and roll-up fields** | Research age and freshness (formulas); open sponsorship pipeline and deals won per brand (roll-up summaries on Account); the brand's fit score on the deal (cross-object formula) | Answers on the record itself, no report needed |
| **Field history tracking** | Research Status, Fit Score and Reviewed By on Account; stage history on Opportunity | An audit trail of who approved what, and when |
| **Approval process** | Naming-rights deals of $1M or more: the owner submits, a director approves or rejects; field updates set Deal Approval to Pending / Approved / Rejected; a validation rule blocks Negotiation and Contracted until it is Approved | Big commitments get sign-off, with the history kept on the record |
| **Duplicate management, two layers** | Salesforce's standard (fuzzy) Account duplicate rule warns on similar names; the unique Website Domain blocks exact duplicates outright | Fuzzy matching catches "Capitec" vs "Capitec Bank"; the domain catches the same brand typed differently |
| **Dashboard** | *Sponsorship Prospecting*: pipeline by stage, AI research requests by status, AI research cost | Leadership sees the pipeline and the agent's running cost in one place |
| **Leads, Contacts, Campaigns** | A demo inbound enquiry ([scripts/lead_conversion_demo.apex](scripts/lead_conversion_demo.apex), fictional people and brand) responds to a campaign, then converts into Account + Contact + Opportunity in Apex; the deal is moved onto the Sponsorship record type and priced from the price book | Verified: the contact became the primary contact role, the campaign became the deal's primary source, and the campaign's roll-ups show leads, conversions and pipeline against its budget |
| **Page layouts** | An *AI Brand Research* section on Account (status, reviewer, fit, freshness, roll-ups, sources) plus a Research Requests related list; a *Sponsorship* section on Opportunity; status and result sections on Research Request | Fields deployed through the Metadata API are not added to layouts automatically: without this, users see none of them |
| **List views** | *AI research to review*, *Approved research older than 90 days*, *Open sponsorship deals*, *Open research requests* | The work queues people actually open each morning |
| **Required by stage** | Partnership Tier from Discovery Meeting onwards; an amount (from products) from Proposal | Fields required at the right moment, not all on day one, so forecasts can be trusted without blocking early data entry |
| **Team outreach (used by [outreach-hub](https://github.com/mmoshabe/outreach-hub))** | A **Claim Brand** button (screen flow): one rep per brand, and a second rep is told who has it and since when; validation rules so no import or integration can take a brand another rep worked in the last 60 days, or claim one that clashes with a partner; prospect score, signals and conflict fields; *Prospects free to claim* and *Claimed brands* list views; outreach status, reply outcome and opening angle on activities; a unique email key on Contact for duplicate-proof imports | Consolidation: one shared list instead of private agents, enforced in the system of record so the rule holds whichever tool writes to it |
| **Report** | *Sponsorship Pipeline*: every AI-researched opportunity grouped by stage | Leadership sees the pipeline the agent feeds, in the tool they already use |

## The integration's calls (see `../src/brand_prospector/salesforce.py`)

- **One composite request** writes the Account and its Opportunity together, `allOrNone`, so a failure can't leave
  an opportunity without its account. Fewer calls also matters: every org has a daily API request limit.
- Before upserting, records created before the domain field existed are **adopted** (matched by name or website and
  stamped with the domain), not duplicated.
- The follow-up Task is only created when the Opportunity is new, so re-running the sync doesn't pile up tasks.
- Verified live, on a $2.5M naming-rights test deal: blocked at Research until the research was approved; the valuation task at Valuation; blocked at Negotiation until approved; approval Pending → Approved; Contracted at 100% with the won-deals roll-up updated; history recorded. Also: rules blocking a fit score of 7, an approval without a reviewer, and an unapproved deal moving to
  Qualification; the Flow creating the valuation task; a legacy record adopted instead of duplicated.

## Salesforce in plain language (for explaining it to a non-technical lead)

- **Lead vs Contact vs Account:** a Lead is an unqualified person or company; once qualified it becomes an Account
  (the company) with Contacts (its people). This tool suggests a *role* to approach, so it creates no Contacts or Leads:
  no personal data is scraped, which keeps it clear of privacy-law questions.
- **Opportunity:** a potential deal with a stage, an amount and a close date. The stages are the sales pipeline.
- **Validation rule:** a condition that stops a record saving with bad data, with a message telling the user why.
- **Flow:** Salesforce's no-code automation, the in-CRM equivalent of a Make or Zapier scenario, triggered by a record
  being created or changed.
- **External ID and upsert:** a field another system uses as its key, so "create or update" needs no lookup first.
- **API limits:** every org gets a daily allowance of API calls; integrations batch their writes (composite, bulk)
  so automation doesn't starve everyone else.
