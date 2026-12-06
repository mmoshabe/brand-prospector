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
| **Report** | *Sponsorship Pipeline*: every AI-researched opportunity grouped by stage | Leadership sees the pipeline the agent feeds, in the tool they already use |

## The integration's calls (see `../src/brand_prospector/salesforce.py`)

- **One composite request** writes the Account and its Opportunity together, `allOrNone`, so a failure can't leave
  an opportunity without its account. Fewer calls also matters: every org has a daily API request limit.
- Before upserting, records created before the domain field existed are **adopted** (matched by name or website and
  stamped with the domain), not duplicated.
- The follow-up Task is only created when the Opportunity is new, so re-running the sync doesn't pile up tasks.
- Verified live: rules blocking a fit score of 7, an approval without a reviewer, and an unapproved deal moving to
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
