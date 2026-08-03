-- Queue behind the app's "Request an AI draft" button, plus the partial unique
-- index that coalesces a repeat click onto the request in flight. Both were
-- added to schema.sql, which only covers fresh installs; this carries them to a
-- database installed before that commit. doc_type is written out literally
-- because migrations execute verbatim -- never str.format'ed the way schema.sql
-- is -- so its {gen_doc_types} slot would reach SQLite as those characters;
-- widening that list is a later file, never an edit here. IF NOT EXISTS (the
-- only other difference from schema.sql) makes a manual re-run safe.
CREATE TABLE IF NOT EXISTS assist_requests (
    id INTEGER PRIMARY KEY,
    application_id INTEGER NOT NULL REFERENCES applications(id) ON DELETE CASCADE,
    doc_type TEXT NOT NULL CHECK (doc_type IN ('loi','boilerplate','budget_summary','answers_workbook','cover_sheet')),
    status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','running','done','failed')),
    requested_by INTEGER REFERENCES users(id) ON DELETE SET NULL,
    document_id INTEGER REFERENCES generated_documents(id) ON DELETE SET NULL,
    error TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_assist_live
    ON assist_requests(application_id, doc_type)
    WHERE status IN ('pending','running');
