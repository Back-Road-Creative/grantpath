# GrantPath — See It Running in 5 Minutes

Every feature claim in [PITCH.md](PITCH.md), clickable in five minutes. A
scripted demo: what to click and what it proves. Everything below uses the
seeded demo data; no preparation beyond setup, no network needed.

## Prerequisites (2 minutes, once)

```bash
cd system
bash setup.sh     # venv, dependencies, database init + demo seed
bash run.sh       # -> http://127.0.0.1:5001
```

Logins ([README](README.md#demo-credentials-seed-data)): `consultant` /
`consultant-demo-1` for the demo; `grantee` / `grantee-demo-1` for the
client's view.

## The click path

1. **Log in as `consultant`.** The dashboard is the business: pipeline
   funnel, **$45,000 awarded YTD**, win rate, deadlines in the next 30 days,
   and per-client fresh-match counts. *Proves: one screen runs the week.*
2. **Dashboard → Riverbend's "Available for you →".** Every open
   opportunity, ranked. Read a Why cell aloud — "eligible ✓, OH ✓,
   Food & Nutrition ✓" — the score is a formula, not a vibe.
   *Proves: explainable matching.*
3. **Clients → Riverbend → Grantee Profile.** The profile is checkboxes and
   selects; the completeness meter says what to add next. Point at the
   EIN prefill button — identity imports itself when online.
   *Proves: import-first, minimal-click.*
4. **Shortlist one opportunity** from the matches list. The application
   appears with its checklist already written — deadline task, narrative,
   budget, letters, and the SAM/UEI item already **done** because the
   profile proves the registration. *Proves: clicks, not data entry.*
5. **Open the application → Generate → Letter of Intent.** The LOI fills
   itself from the profile and the opportunity; `[ADD: …]` marks the only
   parts that need a human. Print preview = clean PDF.
   *Proves: documents write themselves from data already entered.*
6. **Applications → the awarded "Summer Meals Expansion".** Walk the
   activity feed bottom-up: shortlisted → preparing → submitted → awarded
   $45,000 — every step audited. *Proves: identification → award,
   end to end.*
7. **Reports → R3 Award History → Download .csv.** The proof the grantee's
   board wants, in one click. Then log in as `grantee`: same numbers, only
   their organization, read-only. *Proves: the client watches progress
   without calling you.*

## The line that closes

"Your data is a file on this laptop. Export everything to CSV and Markdown
any time. Nobody can sunset this on you."
