# GrantPath — Milestones

The build record behind the pitch — M0–M4 shipped, M5 is the first pilot.

- **M0 — Research done.** Competitor matrix published with sources; both API
  contracts verified with recorded fixtures. *Proof: COMPETITORS.md in the
  tree; fixture files under system/tests/fixtures/.* ✅
- **M1 — See grants.** Synced federal catalog + CSV import; searchable and
  filterable. *Proof: `flask sync` writes an ok sync_runs row; an FTS query
  returns live data.* ✅ (code)
- **M2 — Match.** EIN-prefilled profile; ranked "Available for you" list
  with explainable scores. *Proof: matching tests green; demo profile shows
  a ranked list.* ✅ (code)
- **M3 — Apply.** Shortlist → checklist → generated documents → submitted →
  awarded, end to end. *Proof: DEMO.md click-path walks one grant
  discovery→award.* ✅ (code)
- **M4 — Run the business.** Dashboard, reports, three roles, demo seed.
  *Proof: full suite green; the 5-minute demo runs clean.* ✅ (code)
- **M5 — First sit-down.** Pilot session with a real grantee using
  PLAYBOOK.md. *Proof: session held; the pipeline contains a real
  shortlisted grant.* ⬜ (operator)
