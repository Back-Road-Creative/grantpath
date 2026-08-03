-- Six provenance/ownership columns added to schema.sql (which only covers fresh
-- installs); this carries them to a database installed before that commit. Each
-- is nullable with no default, so adding it rewrites no existing row and every
-- pre-existing row reads NULL -- "not recorded", the correct value for a fact
-- never captured before the column existed. ALTER TABLE ADD COLUMN has no
-- IF NOT EXISTS form, so these are not idempotent on their own; the runner's
-- user_version stamp is what stops a second application.

-- checklist_items: template_key links an item to the checklist-template row it
-- was generated from, so auto-complete matches by key instead of by a title a
-- rename would break. due_date_source / due_date_edited_at record whether a due
-- date was seeded or hand-edited, and when, so "was this hand-edited?" is exact
-- rather than inferred from timestamps.
ALTER TABLE checklist_items ADD COLUMN template_key TEXT;
ALTER TABLE checklist_items ADD COLUMN due_date_source TEXT;
ALTER TABLE checklist_items ADD COLUMN due_date_edited_at TEXT;

-- opportunities: closed_reason distinguishes a funder-marked close from a row
-- that merely vanished from the source feed.
ALTER TABLE opportunities ADD COLUMN closed_reason TEXT;

-- generated_documents: provenance records how a document was produced (human vs
-- AI-assisted) directly, replacing parsing the [DRAFT] marker out of an audit
-- summary.
ALTER TABLE generated_documents ADD COLUMN provenance TEXT;

-- sync_runs: owner_pid / owner_host name the process that started a run, so
-- startup reaping of a run left 'running' by a crash can be precise about whose
-- it was instead of guessing from an age threshold. This migration adds only
-- the columns; the reaping logic and any new status value are later work.
ALTER TABLE sync_runs ADD COLUMN owner_pid INTEGER;
ALTER TABLE sync_runs ADD COLUMN owner_host TEXT;
