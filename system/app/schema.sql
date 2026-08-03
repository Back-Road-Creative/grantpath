-- GrantPath schema. Enum CHECK lists are substituted from spec.py by
-- db.init_db() via named format slots, so the schema cannot drift from the
-- canonical spec.

CREATE TABLE clients (
    id INTEGER PRIMARY KEY,
    client_name TEXT NOT NULL,
    client_code TEXT NOT NULL UNIQUE,
    primary_contact_name TEXT NOT NULL,
    primary_contact_email TEXT NOT NULL,
    phone TEXT, address TEXT, notes TEXT,
    -- Grantee profile (import-first; EIN prefill fills most of it).
    ein TEXT,
    org_type TEXT CHECK (org_type IS NULL OR org_type IN ({org_types})),
    city TEXT,
    state TEXT CHECK (state IS NULL OR state IN ({geographies})),
    mission TEXT,
    capacity_band TEXT CHECK (capacity_band IS NULL OR capacity_band IN ({amount_bands})),
    annual_revenue REAL,
    ntee_code TEXT,
    created_at TEXT NOT NULL, updated_at TEXT NOT NULL
);

CREATE TABLE client_focus_areas (
    client_id INTEGER NOT NULL REFERENCES clients(id) ON DELETE CASCADE,
    focus_area TEXT NOT NULL CHECK (focus_area IN ({focus_areas})),
    PRIMARY KEY (client_id, focus_area)
);

CREATE TABLE client_geographies (
    client_id INTEGER NOT NULL REFERENCES clients(id) ON DELETE CASCADE,
    geography TEXT NOT NULL CHECK (geography IN ({geographies})),
    PRIMARY KEY (client_id, geography)
);

CREATE TABLE client_certifications (
    client_id INTEGER NOT NULL REFERENCES clients(id) ON DELETE CASCADE,
    certification TEXT NOT NULL CHECK (certification IN ({certifications})),
    PRIMARY KEY (client_id, certification)
);

CREATE TABLE users (
    id INTEGER PRIMARY KEY,
    username TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    display_name TEXT NOT NULL,
    email TEXT NOT NULL,
    role TEXT NOT NULL CHECK (role IN ({roles})),
    client_id INTEGER REFERENCES clients(id) ON DELETE RESTRICT,
    active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
    -- Role<->client binding is structural: client roles carry a client_id,
    -- internal roles never do.
    CHECK ((role IN ({client_roles})) = (client_id IS NOT NULL))
);

CREATE TABLE audit_log (
    id INTEGER PRIMARY KEY,
    actor_id INTEGER REFERENCES users(id) ON DELETE SET NULL,
    action TEXT NOT NULL CHECK (action IN ({audit_actions})),
    entity_type TEXT NOT NULL,
    entity_id INTEGER,
    application_id INTEGER,
    summary TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE INDEX idx_audit_application ON audit_log(application_id);
-- Covers both the audit screen's entity filter and the DISTINCT that builds
-- its dropdown, which would otherwise scan the whole log on every render.
CREATE INDEX idx_audit_entity_type ON audit_log(entity_type);

CREATE TABLE sources (
    id INTEGER PRIMARY KEY,
    source_key TEXT NOT NULL UNIQUE,
    source_name TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ({source_kinds})),
    url TEXT,
    last_sync_at TEXT,
    created_at TEXT NOT NULL, updated_at TEXT NOT NULL
);

CREATE TABLE opportunities (
    id INTEGER PRIMARY KEY,
    source_id INTEGER NOT NULL REFERENCES sources(id) ON DELETE RESTRICT,
    -- Upstream identity is per-source; (source_id, source_record_id) is the
    -- upsert key — a bare record id may collide across sources.
    source_record_id TEXT NOT NULL,
    opp_number TEXT,
    title TEXT NOT NULL,
    funder_name TEXT NOT NULL,
    synopsis TEXT,
    category TEXT NOT NULL DEFAULT 'other' CHECK (category IN ({focus_areas})),
    geography TEXT NOT NULL DEFAULT 'US' CHECK (geography IN ({geographies})),
    amount_floor REAL, amount_ceiling REAL,
    open_date TEXT, close_date TEXT,
    status TEXT NOT NULL CHECK (status IN ({opp_statuses})),
    -- Why the row left 'posted': a funder-marked close vs merely vanishing from
    -- the source feed, which last_seen alone cannot tell apart. NULL while open.
    closed_reason TEXT,
    raw_url TEXT,
    first_seen TEXT NOT NULL, last_seen TEXT NOT NULL,
    detail_synced_at TEXT,
    created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
    UNIQUE (source_id, source_record_id)
);

CREATE TABLE opportunity_org_types (
    opportunity_id INTEGER NOT NULL REFERENCES opportunities(id) ON DELETE CASCADE,
    org_type TEXT NOT NULL CHECK (org_type IN ({org_types})),
    PRIMARY KEY (opportunity_id, org_type)
);

CREATE TABLE sync_runs (
    id INTEGER PRIMARY KEY,
    source_id INTEGER NOT NULL REFERENCES sources(id) ON DELETE RESTRICT,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    status TEXT NOT NULL DEFAULT 'running' CHECK (status IN ({sync_statuses})),
    -- Only a full (unfiltered, fully-paged) sweep may mark vanished items
    -- closed; partial syncs never close anything.
    full_sweep INTEGER NOT NULL DEFAULT 0,
    added INTEGER NOT NULL DEFAULT 0,
    updated INTEGER NOT NULL DEFAULT 0,
    closed INTEGER NOT NULL DEFAULT 0,
    quarantined INTEGER NOT NULL DEFAULT 0,
    message TEXT,
    -- The process that started the run. Startup reaping of a run left 'running'
    -- by a crash can then be precise about whose it was instead of guessing
    -- from an age threshold. NULL for runs recorded before this was captured.
    owner_pid INTEGER,
    owner_host TEXT,
    created_at TEXT NOT NULL, updated_at TEXT NOT NULL
);

CREATE TABLE applications (
    id INTEGER PRIMARY KEY,
    client_id INTEGER NOT NULL REFERENCES clients(id) ON DELETE RESTRICT,
    opportunity_id INTEGER NOT NULL REFERENCES opportunities(id) ON DELETE RESTRICT,
    stage TEXT NOT NULL DEFAULT 'shortlisted' CHECK (stage IN ({app_stages})),
    fit_score INTEGER,
    submit_date TEXT,
    award_amount REAL, award_date TEXT,
    declined_date TEXT, decline_reason TEXT,
    notes TEXT,
    created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
    UNIQUE (client_id, opportunity_id)
);

CREATE TABLE checklist_items (
    id INTEGER PRIMARY KEY,
    application_id INTEGER NOT NULL REFERENCES applications(id) ON DELETE CASCADE,
    title TEXT NOT NULL,
    -- Links an item to the checklist-template row it was generated from, so
    -- auto-complete matches by key rather than by a title a rename would break.
    template_key TEXT,
    kind TEXT NOT NULL CHECK (kind IN ({checklist_kinds})),
    due_date TEXT,
    -- Whether the due date was seeded or hand-edited, and when: makes "was this
    -- hand-edited?" an exact fact instead of one inferred from timestamps.
    due_date_source TEXT,
    due_date_edited_at TEXT,
    required INTEGER NOT NULL DEFAULT 1,
    status TEXT NOT NULL DEFAULT 'open' CHECK (status IN ({checklist_statuses})),
    created_at TEXT NOT NULL, updated_at TEXT NOT NULL
);

CREATE TABLE generated_documents (
    id INTEGER PRIMARY KEY,
    application_id INTEGER NOT NULL REFERENCES applications(id) ON DELETE CASCADE,
    doc_type TEXT NOT NULL CHECK (doc_type IN ({gen_doc_types})),
    title TEXT NOT NULL,
    body_md TEXT NOT NULL,
    -- AI-assisted text lands as DRAFT and stays that way until a human
    -- reviews it; hand-generated documents are never drafts.
    is_draft INTEGER NOT NULL DEFAULT 0,
    -- How the document was produced (e.g. human vs AI-assisted), recorded
    -- directly rather than parsed back out of the [DRAFT] marker in an audit
    -- summary. NULL for documents recorded before this was captured.
    provenance TEXT,
    created_by INTEGER REFERENCES users(id) ON DELETE SET NULL,
    created_at TEXT NOT NULL, updated_at TEXT NOT NULL
);

-- Queue behind the app's "Request an AI draft" button: a web request may not
-- shell out to the local claude CLI, so it records the ask here and
-- `flask assist --pending` does the work. 'running' is a drainer's claim; every
-- request ends 'done' with a document_id or 'failed' with the reason, so
-- nothing sits queued with no explanation. The partial index below allows one
-- live request per application and doc type, so a repeat click coalesces.
CREATE TABLE assist_requests (
    id INTEGER PRIMARY KEY,
    application_id INTEGER NOT NULL REFERENCES applications(id) ON DELETE CASCADE,
    doc_type TEXT NOT NULL CHECK (doc_type IN ({gen_doc_types})),
    status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','running','done','failed')),
    requested_by INTEGER REFERENCES users(id) ON DELETE SET NULL,
    document_id INTEGER REFERENCES generated_documents(id) ON DELETE SET NULL,
    error TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE UNIQUE INDEX idx_assist_live ON assist_requests(application_id, doc_type)
    WHERE status IN ('pending','running');

CREATE INDEX idx_applications_client ON applications(client_id);
CREATE INDEX idx_applications_stage ON applications(stage);
CREATE INDEX idx_checklist_app ON checklist_items(application_id);
CREATE INDEX idx_checklist_status_due ON checklist_items(status, due_date);
CREATE INDEX idx_gendocs_app ON generated_documents(application_id);

CREATE INDEX idx_opportunities_status ON opportunities(status);
CREATE INDEX idx_opportunities_close ON opportunities(close_date);
CREATE INDEX idx_sync_runs_source ON sync_runs(source_id);

-- FTS5 full-text index over the catalog, external-content against
-- opportunities and kept in lockstep by triggers — catalog writes cannot
-- drift from the search index by construction.
CREATE VIRTUAL TABLE opportunities_fts USING fts5(
    title, synopsis, funder_name,
    content='opportunities', content_rowid='id');

CREATE TRIGGER opportunities_fts_ai AFTER INSERT ON opportunities BEGIN
  INSERT INTO opportunities_fts(rowid, title, synopsis, funder_name)
  VALUES (new.id, new.title, new.synopsis, new.funder_name);
END;
CREATE TRIGGER opportunities_fts_ad AFTER DELETE ON opportunities BEGIN
  INSERT INTO opportunities_fts(opportunities_fts, rowid, title, synopsis, funder_name)
  VALUES ('delete', old.id, old.title, old.synopsis, old.funder_name);
END;
-- Scoped to the three indexed columns. An unqualified AFTER UPDATE would
-- re-tokenize the whole synopsis on every sync's last_seen bump, which is the
-- most common write this table takes and never touches indexed text.
CREATE TRIGGER opportunities_fts_au
AFTER UPDATE OF title, synopsis, funder_name ON opportunities BEGIN
  INSERT INTO opportunities_fts(opportunities_fts, rowid, title, synopsis, funder_name)
  VALUES ('delete', old.id, old.title, old.synopsis, old.funder_name);
  INSERT INTO opportunities_fts(rowid, title, synopsis, funder_name)
  VALUES (new.id, new.title, new.synopsis, new.funder_name);
END;
