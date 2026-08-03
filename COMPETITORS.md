# GrantPath — Competitor Analysis

Researched 2026-07-21 by per-competitor collection agents; the largest claims
(pricing, discontinuations, submission automation, API limits, name
collisions) were then adversarially re-verified against primary sources.
Verdicts reflect that pass. Prices move — re-run the sweep quarterly
([PLAYBOOK.md](PLAYBOOK.md)).

## 1. Feature matrix

Us = GrantPath v1 as built. ✓ = has it, ~ = partial, — = absent.

| Capability | Us | Instrumentl | Candid FDO | GrantStation | GrantWatch | OpenGrants | Grantable | GrantHub | Fluxx Grantseeker | Pivot / GrantForward |
|---|---|---|---|---|---|---|---|---|---|---|
| Auto-refreshed discovery | ✓ federal API + CSV packs | ✓ 450k+ funders, weekly | ✓ weekly, foundations | ✓ daily, curated | ✓ daily, human-verified | ✓ daily | ~ screens 990s | — manual entry | — (paid Prospecting tier) | ✓ daily editorial |
| Fit matching, explainable | ✓ deterministic 0–100 with a reason per point | ✓ AI (opaque) | ~ AI search (Premium) | ~ AI search terms only | ~ AI-curated (users dispute relevance) | ✓ AI similarity | ✓ AI screening | — | ~ AI org matching | ✓ profile-based |
| Application pipeline | ✓ 6-stage, condition-gated | ✓ tracker | — | ~ framework in a spreadsheet | ✓ 12-stage Kanban | ✓ tracking | ✓ | ✓ (its one job) | ✓ tracking | — |
| Checklist auto-generation | ✓ from opportunity + profile | ✓ from RFP specs | — | ~ downloadable Word doc | — | — | ✓ from RFPs | ~ manual checklists | — | — |
| Document generation | ✓ 5 templates, no invented facts | ✓ Apply Advisor (AI) | ~ LOI draft (Premium) | — | ✓ AI writing tool | ✓ AI first drafts | ✓ AI, org voice | — | — | — |
| AI assist | ✓ optional, local CLI, DRAFT-gated | ✓ core feature | ✓ Premium | ~ minimal | ✓ token-metered | ✓ | ✓ core | — | — | ~ semantic search |
| Award-stage support | ✓ award recording + funnel; deep post-award = GrantBridge upsell | ✓ budgets/spend | — | ~ guides only | ✓ post-award stages | — | — | ✓ Pro only (dead) | ✓ tracking | — |
| Consultant multi-client | ✓ core design | ✓ Consultant Plan (quote-only) | — | — single-user only | ✓ free collaborators | ~ marketplace instead | ✓ $300/mo add-on | ✓ | ~ | — institution-scoped |
| Import-first onboarding | ✓ EIN prefill, never ask twice | ~ upload past proposals | — | — | — | — | ✓ imports materials | ~ CSV templates via support | — | ~ auto profiles |
| Data ownership / local-first | ✓ SQLite on your machine | — cloud | — cloud | — cloud | — cloud (scraping/export prohibited) | — cloud | — cloud (SOC 2) | — cloud | — cloud | — cloud |
| Reporting | ✓ 5 reports, HTML/MD/CSV | ✓ dashboards | ~ limited, inflexible | ~ basic | ✓ dashboard | ~ API | ✓ tracker | ~ 6 canned | ~ Premium+ | ~ Pivot only |
| Price model | flat, one-time/local | $3,588–$11,988/yr | $0 / $1,199 / $1,699/yr | $199 promo–$699/yr | $249/yr (+AI tokens) | $9/mo Pro | $50–$150/mo (+$300 agency) | ~$995/yr (Pro dead) | free / $19.99 / $51.99/mo | institutional quotes |
| Automates actual portal submission | — (human step, by design) | — | — | — | — | — | — | — | — | — |

**Verdict per row that matters:** nobody automates real submission (verified
against Instrumentl Apply, Grantable, GrantWatch, and Fluxx product pages —
all stop at prep/export; a negative verified per-vendor, not market-wide).
Nobody is local-first. Only Instrumentl, Grantable (paid add-on), GrantHub
(discontinuing), and GrantWatch do consultant multi-client at all, and only
Instrumentl does it well — at $3.6k–$12k/yr.

## 2. Gap register

Every capability a competitor has that we lack — scheduled or explicitly
rejected. No silent gaps.

| Gap (who has it) | Decision |
|---|---|
| Foundation-grant depth (Candid: 200k+ profiles from 990s; Candid API is paid) | **v1 mitigation shipped:** CSV connector + curated packs per client vertical. Deep foundation data stays a paid-API decision for a later milestone. |
| Past-winner intelligence — who actually won, amounts, success rates (nobody has this well; GrantSights sells it standalone) | **Open item** — candidate differentiator; USASpending.gov bulk data is free. Not in v1. |
| AI drafting trained on past proposals in org voice (Instrumentl, Grantable) | **Rejected for v1** as a data-collection burden; our assist drafts from entered facts only, DRAFT-gated. Revisit if pilots ask. |
| Post-award compliance depth — budgets, spend-down, reporting obligations (Instrumentl Full Lifecycle) | **Rejected by design** — that is GrantBridge's territory; the upsell path is the point ([PITCH.md](PITCH.md)). |
| Hosted multi-tenant SaaS (everyone) | **Rejected as v1 positioning** — local single-operator app is the data-ownership wedge. Revisit at scale milestone. |
| International coverage (Pivot; everyone else is US-only too) | **Rejected** — US grantees only. |
| Saved-search email alerts (Grants.gov, Instrumentl, GrantStation) | **Open item** — our weekly sync + dashboard "fresh matches" covers the loop without email; alerts land only if pilot consultants miss them. |
| Grants.gov Workspace-style team roles on one application | **Rejected for v1** — single consultant + read-only grantee covers the sit-down model. |

## 3. Pain-point register

Verified user complaints about competitors → the design rule that prevents
each here, or an open item.

| Verified complaint (source) | Our answer |
|---|---|
| Stale/irrelevant listings; "may include outdated or irrelevant opportunities" (GrantWatch — Instrumentl comparison, GrantSights review) | Sync closes vanished items on every full sweep; deadline-soonest default sort; closed/archived hidden by default. |
| "Search results returning irrelevant matches" (GrantStation — G2) | Deterministic fit score with a visible reason per point — a bad match shows *why* it scored, and profile facts fix it. |
| Price out of reach for small nonprofits (Instrumentl $3.6k+, Candid $1.2k+ — Capterra, grantfrog) | Flat, local, no per-seat metering; the consultant amortizes one copy across a portfolio. |
| Manual re-entry everywhere; "software does not auto-populate critical information" (Fluxx — Capterra; GrantHub — Instrumentl) | Import-before-type is a binding UX rule: EIN prefill, profile facts flow into every document, nothing asked twice. |
| Single-user lockout for consultants (GrantStation FAQ: one login per membership) | Three roles, whole-portfolio consultant view, client portal logins. |
| Federal listings behind a paywall you can get free (GrantWatch — GrantSights: "$249/yr for federal grant listings you can get for free") | Federal data comes from the free API and says so; you pay for the workflow, not the data. |
| Registration burden and portal pain (Grants.gov — GAO report: 2+ week registrations, peak-time outages) | SAM/UEI checklist item auto-generated per federal application, auto-done when the profile proves the registration; cover sheet carries the portal link and everything to paste. |
| Discovery tools with no workflow; "research tool only" (Candid — grantfrog; Pivot/GrantForward — multiple) | Discovery → shortlist → checklist → documents → award in one system; the funnel is the home screen. |
| Vendor discontinuation stranding users (GrantHub Pro sunset Jan 31 2026 — Foundant support, TrustRadius) | Local SQLite + Markdown/CSV exports: the customer's data outlives the vendor. Displaced GrantHub consultants are an active prospect pool. |
| Trial/paywall friction, forgotten auto-renew (GrantWatch — GrantSights) | No metering, no tokens, no auto-renew mechanics in the product. |

## 4. Positioning verdict

The field splits into discovery subscriptions (Candid, GrantStation,
GrantWatch, Pivot, GrantForward), AI writers (Grantable, Grantboost,
FundWriter), trackers (GrantHub †, Fluxx Grantseeker), and one integrated
premium suite (Instrumentl). **The confirmed wedge:** consultant-led,
end-to-end identification→award in one local app, explainable matching, flat
pricing, and the customer owns the data. Instrumentl is the only real
feature-set overlap and is priced 10–30× away, quote-only for consultants,
cloud-only, and its matching is opaque where ours is auditable. The
GrantHub Pro shutdown (Jan 2026) put displaced multi-client consultants on
the market — the exact buyer PLAYBOOK.md targets.

Deep post-award compliance is deliberately absent: when a pilot client wins a
federal award that needs real compliance management, the upsell is
GrantBridge. That seam is the business design, not a product gap.

† discontinued January 31, 2026 (verified via Foundant support content).

## Sources

Primary pages verified in the adversarial pass: instrumentl.com/pricing ·
candid.org/pricing · grantseeker.io/pricing · grantstation.com ·
grantwatch.com/plans.php · opengrants.io/how-opengrants-pricing-works ·
grants.gov/api/api-guide + /api/terms-conditions · help.instrumentl.com
(Apply Advisor) · grantscout.com / thegrantscout.com. Collection-stage
sources (reviews, comparisons): G2, Capterra, TrustRadius, Trustpilot,
GAO-09-589, grantsights.com, grantfrog.com, learngrantwriting.org,
atomgrants.com, plinth.org.uk, fundrobin.com, grantedai.com, zeffy.com,
techsoup.org, foundant.com support content, clarivate.com, grantforward.com.
Per-claim source URLs live in the research transcripts; anything repeated
here survived either primary-source verification or multi-source agreement.
