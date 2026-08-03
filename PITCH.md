# GrantPath — the sit-down that ends with money

**The idea.** One grant consultant, a laptop, and a portfolio of small
nonprofits. The consultant sits across the table from a grantee and, in a single
session, turns "there are grants out there somewhere" into applications moving
toward money. Grantees don't lose because grants don't exist — they lose in the
gap between a database somewhere and an application that actually went out. That
gap is where the hours go: hunting listings, re-typing the same organizational
facts into every form, and starting each narrative from a blank page. GrantPath
is one system that closes the gap end to end, and mostly runs itself, so one
operator can carry a whole book of clients instead of drowning in one.

**The features are the pitch.** Walk a grant from discovery to award; at every
step, what it does for the grant work and what it does for the business.

*Discovery that stays alive.* The catalog auto-retrieves from the federal
Grants.gov API and from curated CSV packs chosen per client vertical, and a
listing that vanishes upstream closes itself — with the reason recorded, a
funder-marked close told apart from one that merely dropped out of the feed. —
*Grant work:* you never sit down in front of a grant that already closed, and
the "why it's gone" is on the record. *Business:* catalog upkeep costs zero
hours a week.

*A fit score you can defend.* Every match is ranked 0–100 across five weighted
dimensions — eligibility, geography, focus area, award size, and time to the
deadline — with a stated reason for each ("nonprofit ✓, Ohio ✓, food security ✓,
25 days to prepare ✓"). Where the listing is silent the score gives partial
credit and says so, and a weak match shows the one fact that would raise it. —
*Grant work:* no black box to explain away at the table. *Business:* an
explainable number is what turns a sit-down into a signed client.

*A profile that fills itself.* An EIN lookup against the public nonprofit
record lands identity, location, revenue, and capacity — nothing saved until the
consultant reviews it — and the rest is checkboxes and selects for org type,
focus areas, geographies, and certifications. Nothing is ever asked twice. —
*Grant work:* onboarding is a conversation, not a data-entry project.
*Business:* a new client is one meeting, not a week of setup.

*A checklist that writes itself.* Shortlist an opportunity and the application
appears with its checklist already built from the opportunity and the profile —
the deadline task, the narrative, the budget, the letters of support, and the
federal SAM/UEI registration item already marked done when the profile proves
the registration. — *Grant work:* every application starts at the 80% the
software already knows, and the registration pain that sinks first-time federal
applicants is handled. *Business:* the scarce inventory — preparation hours —
stops being spent on boilerplate.

*Documents from data already entered.* The letter of intent, the boilerplate,
the budget summary, and the cover sheet fill themselves from entered facts, and
mark `[ADD: …]` exactly where a human is still needed — the software never
invents a number or a claim it wasn't given. — *Grant work:* the draft is
trustworthy precisely because it cannot fabricate, and the homework left for the
human is short and marked. *Business:* drafting hours collapse per application,
with no compliance risk introduced.

*The whole practice on one screen.* A six-stage pipeline moves each application
from shortlisted through preparing, submitted, and awarded or declined to
closed, gated so a step can't be skipped; a dashboard puts the board's numbers —
awarded year-to-date, win rate, upcoming deadlines, per-client fresh matches —
one click away; five reports export to CSV and Markdown; and each grantee gets a
read-only portal into their own record. — *Grant work:* every stage is audited,
end to end. *Business:* clients watch their own progress without calling, so
retention costs no labor.

*Data the customer owns.* Everything lives in a local SQLite file, exportable in
full to Markdown and CSV at any time, and every grantee can pull their own
reports scoped to just their organization. — *Grant work:* the record outlives
any vendor. *Business:* no hosting cost, no per-seat meter, no sunset risk — the
wedge no competitor occupies.

**Why the model holds.** Those features are the business case, not decoration.
Because the software runs itself, one operator amortizes across a whole
portfolio instead of working one client at a time — that ratio is the model. The
competitive field is mapped in [COMPETITORS.md](COMPETITORS.md): discovery
subscriptions, AI writers, and trackers each own one slice, and the only product
with a comparable end-to-end feature set is enterprise-priced, quote-only for
consultants, cloud-only, and opaque where GrantPath is auditable. Nobody is
local-first. And when a client wins an award that carries real compliance
obligations — federal reporting, drawdowns, closeout — that is the designed
handoff to GrantBridge, the practice system this product was spun out of: the
seam is the second act, not a missing feature. The timing is live, too — the
GrantHub Pro shutdown in January 2026 put displaced multi-client consultants on
the market looking for exactly this.

**Why it can be trusted to run itself.** The automation sorts into three tiers.
*It runs itself:* nightly and quick syncs on cron or systemd, self-closing
listings, a staleness banner if the timer dies, and a digest that mails only
when there is something to say — now surfacing what is newly *matched* for each
client, not just what is due, so a new opportunity reaches the operator without
anyone opening the dashboard; the optional AI draft queue drains on the same
schedule. *One click:* EIN prefill, shortlist-to-checklist, generate a document,
export. *Deliberately human:* portal submission stays manual — no competitor
truly automates it and the grantee's own credentials are required — and the
`[ADD:]` markers and the DRAFT review gate keep a person in the loop where
judgment belongs. The line between automatic and manual is drawn on purpose;
that is exactly why the automatic parts can be trusted.

**It already runs.** The system works today: [DEMO.md](DEMO.md) walks the whole
path in five minutes, and [MILESTONES.md](MILESTONES.md) is the build record —
M0 through M4 shipped, M5 the first pilot sit-down with a real grantee. That
pilot is the ask. Discovery auto-retrieved, qualification in clicks, documents
from data already entered — and nothing is ever asked twice.

*A Back Road Creative product.*
