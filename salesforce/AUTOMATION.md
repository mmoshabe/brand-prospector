# Salesforce automation: what's built here, and which tool to use when

## What this org automates

| # | Automation | Type | Trigger | What it does | Verified live |
|---|---|---|---|---|---|
| 1 | Account: normalise website domain | Record-triggered Flow, **before save** | Account created, or website changed | Turns `https://www.Brand.co.za/about` into `brand.co.za` in Website Domain. The field is unique, so a second account for the same brand is refused, even when typed by hand | Messy URL normalised; duplicate blocked |
| 2 | Opportunity: valuation handoff | Record-triggered Flow, **after save** | Stage becomes Proposal/Price Quote | Creates a high-priority task for the valuation team, due in two days | Task created |
| 3 | Account: stale research reminder | **Scheduled** Flow | Daily, 06:00 in the org's time zone (US Pacific here) | Approved research that turns 90 days old today gets a "refresh before outreach" task | Deployed and scheduled (CronTrigger waiting); a schedule's start time is read in the org's time zone, not UTC |
| 4 | Request Brand Research | **Screen** Flow behind a quick action on Account | A salesperson clicks the button | Asks for brand and property, queues a Research Request | Button live on the Account page |
| 5 | Research worker | **External** integration (Python, REST API) | Run on a schedule or by hand | Claims new requests, researches the brand with Claude (or reuses research under 30 days old at no cost), writes the result back, sets the Account to Researched, gives the requester a review task | Request processed end to end |
| 6 | Naming rights deal approval | **Approval process** with field updates | Owner submits a naming-rights deal of $1M or more | Director (chosen by the submitter) approves or rejects; Deal Approval goes Pending → Approved / Rejected; a validation rule keeps the deal out of Negotiation until Approved | Submitted, approved, then allowed to progress |
| 7 | Validation rules | Declarative rules | Every save, by anyone or anything | Fit score 1-5; approval must name a reviewer; an AI-researched deal can't pass Prospecting without approved research | All three blocked bad saves |

Together: **the salesperson asks in Salesforce, AI does the research, code checks it, a person approves in Salesforce, and the rules make the approval impossible to skip.**

## Which tool, when

| Need | Use | Why |
|---|---|---|
| Set or fix a field on the record being saved | **Before-save Flow** | Fastest: changes the record before it is written, with no extra database operation |
| Create or update *other* records, send emails, post to Slack | **After-save Flow** | The record has an Id by then; it can be related to |
| Something on a timetable (daily checks, reminders) | **Scheduled Flow**, or a scheduled path on a record-triggered flow ("3 days after close date") | No one has to remember |
| Guide a user through steps, collect input | **Screen Flow**, launched from a button (quick action), a page or a utility bar | Consistent process, no training needed |
| Stop bad data at the door | **Validation rule** | Applies to every user, import and integration, with a clear message |
| Formal sign-off (discounts, contracts) | **Approval process** (or Flow approvals) | Routing, recall, audit history built in; used here for large naming-rights deals |
| Complex logic, heavy volumes, callouts mid-transaction, things Flow can't express | **Apex** (trigger or class), with test classes | Code is more powerful but needs a developer and 75% test coverage to reach production |
| AI work, or anything that runs long | **Outside Salesforce**, calling the REST API, triggered by a queue record, a Platform Event or Change Data Capture | Salesforce transactions have strict time and resource limits; an external worker isn't bound by them |

**Retired:** Workflow Rules and Process Builder reached end of support on 31 December 2025. Salesforce's direction is
Flow for declarative automation (with a migration tool), so new automation shouldn't be built on them, and an audit of
an older org should list any that remain.

## Things that bite (and how this setup handles them)

- **Governor limits.** Flows and Apex share per-transaction limits (queries, DML statements, CPU time). Automation must
  handle records in bulk: one data import of 10,000 accounts runs the before-save flow for all of them. The domain flow
  only assigns a field, which is the cheapest thing a flow can do.
- **Order of execution.** Before-save flows run before validation rules, which is why the domain is already clean when
  uniqueness is checked. After-save flows run after the record is committed to the transaction.
- **Recursion.** An after-save flow that updates its own record re-triggers itself. Entry conditions with "only when
  the record is changed to meet the criteria" (used in the valuation handoff) make it fire once.
- **Too many automations on one object.** Keep one record-triggered flow per object and timing where possible, named
  clearly, with a description: the person auditing it next year may be you.
- **API usage.** Each org has a daily API request allowance. The integration writes Account and Opportunity in one
  composite request, and the worker processes a capped number of requests per run.
- **Failures mustn't be silent.** The worker marks a request Failed with the error, never leaving it stuck In Progress,
  and a request queue is itself a reportable record of every AI job, its status and its cost.

## Connecting Salesforce to Make, Zapier and n8n

All three have native Salesforce modules, which is often the right tool for a small team with no developers:

| Need | Native module pattern | Notes |
|---|---|---|
| React to new or changed records | Trigger / "watch" on new or updated records of an object (most poll on a schedule) | Polling has a delay and uses API calls; for real-time, a Flow can send an outbound message or call a webhook |
| Write data | Create, update, **upsert** (on an external ID) and delete record | Prefer upsert on an external ID: retries can't create duplicates |
| Look things up | Search / find record, or a SOQL query | Always search before create when there's no external ID |
| Authentication | OAuth through a connected app (or External Client App), authorised by a dedicated integration user | Give the integration user a permission set with only what the scenario needs, and one owner per record, so changes are traceable |

The research worker here could run from n8n instead of a script: an n8n Salesforce trigger on new Research
Requests starts the research, and Salesforce nodes write the result back. The rules (validation, approval, duplicates)
still hold, because they live in Salesforce, not in the automation tool.
