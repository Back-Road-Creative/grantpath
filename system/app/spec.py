"""GrantPath canonical specification.

One home per name: the application imports this module; templates and tests
derive their labels, options, and validation from it. If a name here changes,
everything downstream changes with it — forms cannot drift from the spec.
"""

# Product name — the single home (templates read it via the context processor).
PRODUCT_NAME = "GrantPath"

# --- Roles ------------------------------------------------------------------
# Three roles: Admin runs the system, the Consultant works the whole portfolio,
# a Client-Grantee sees only their own organization's records.

ROLES = [
    ("admin", "Admin"),
    ("consultant", "Consultant"),
    ("client_grantee", "Client-Grantee"),
]
ROLE_KEYS = [k for k, _ in ROLES]
ROLE_LABELS = dict(ROLES)
INTERNAL_ROLES = ["admin", "consultant"]
CLIENT_ROLES = ["client_grantee"]

# --- Opportunity catalog ----------------------------------------------------
# Status vocabulary is adopted from Grants.gov verbatim (posted / forecasted /
# closed / archived) — display labels map here instead of re-encoding upstream.

OPP_STATUSES = ["posted", "forecasted", "closed", "archived"]
OPP_STATUS_LABELS = {"posted": "Open", "forecasted": "Forecasted",
                     "closed": "Closed", "archived": "Archived"}
OPP_OPEN_STATUSES = ["posted", "forecasted"]  # what "available" means

SOURCE_KINDS = ["api", "csv"]
# 'abandoned' is a reaped run: its process died mid-sweep, distinct from a run
# that ran to completion and 'failed'. (Adding a status widens the sync_runs
# CHECK on fresh installs; existing databases need a migration to match.)
SYNC_STATUSES = ["running", "ok", "failed", "abandoned"]

# Grantee organization types — our canonical eligibility axis. Grants.gov
# applicant-type codes map onto it (GRANTS_GOV_APPLICANT_MAP below).
ORG_TYPES = [
    ("nonprofit_501c3", "Nonprofit (501(c)(3))"),
    ("nonprofit_other", "Nonprofit (other)"),
    ("government_state", "State government"),
    ("government_local", "City / county / district government"),
    ("tribal", "Tribal government / organization"),
    ("school_district", "School district"),
    ("higher_ed", "Higher education"),
    ("housing_authority", "Housing authority"),
    ("small_business", "Small business / for-profit"),
    ("individual", "Individual"),
    ("other", "Other"),
]
ORG_TYPE_KEYS = [k for k, _ in ORG_TYPES]

# Grants.gov applicantTypes ids -> our org types. "99" (unrestricted) expands
# to every org type at normalization time.
GRANTS_GOV_APPLICANT_MAP = {
    "00": "government_state", "01": "government_local",
    "02": "government_local", "04": "government_local",
    "05": "school_district", "06": "higher_ed", "07": "tribal",
    "08": "housing_authority", "11": "tribal", "12": "nonprofit_501c3",
    "13": "nonprofit_other", "20": "higher_ed", "21": "individual",
    "22": "small_business", "23": "small_business", "25": "other",
}

# Focus areas — canonical category axis for facets and fit matching.
FOCUS_AREAS = [
    ("agriculture", "Agriculture"),
    ("arts", "Arts & Culture"),
    ("business", "Business & Commerce"),
    ("community_dev", "Community Development"),
    ("disaster", "Disaster Prevention & Relief"),
    ("education", "Education"),
    ("employment", "Employment & Workforce"),
    ("energy", "Energy"),
    ("environment", "Environment"),
    ("food_nutrition", "Food & Nutrition"),
    ("health", "Health"),
    ("housing", "Housing"),
    ("humanities", "Humanities"),
    ("social_services", "Income Security & Social Services"),
    ("justice", "Law, Justice & Legal Services"),
    ("natural_resources", "Natural Resources"),
    ("regional_dev", "Regional Development"),
    ("science_tech", "Science & Technology"),
    ("transportation", "Transportation"),
    ("other", "Other"),
]
FOCUS_AREA_KEYS = [k for k, _ in FOCUS_AREAS]

# Grants.gov fundingActivityCategories ids -> our focus areas (unknown -> other).
GRANTS_GOV_CATEGORY_MAP = {
    "AG": "agriculture", "AR": "arts", "BC": "business", "CD": "community_dev",
    "CP": "other", "DPR": "disaster", "ED": "education", "ELT": "employment",
    "EN": "energy", "ENV": "environment", "FN": "food_nutrition", "HL": "health",
    "HO": "housing", "HU": "humanities", "ISS": "social_services",
    "IS": "other", "LJL": "justice", "NR": "natural_resources",
    "RD": "regional_dev", "ST": "science_tech", "T": "transportation",
    "ACA": "health", "RA": "other", "O": "other",
}

# Geography: national or a single US state/district code.
US_STATES = [
    "AL", "AK", "AZ", "AR", "CA", "CO", "CT", "DE", "DC", "FL", "GA", "HI",
    "ID", "IL", "IN", "IA", "KS", "KY", "LA", "ME", "MD", "MA", "MI", "MN",
    "MS", "MO", "MT", "NE", "NV", "NH", "NJ", "NM", "NY", "NC", "ND", "OH",
    "OK", "OR", "PA", "RI", "SC", "SD", "TN", "TX", "UT", "VT", "VA", "WA",
    "WV", "WI", "WY",
]
GEOGRAPHIES = ["US"] + US_STATES

# Amount bands — facet + capacity axis (band key, label, floor, ceiling).
AMOUNT_BANDS = [
    ("under_25k", "Under $25k", 0, 25_000),
    ("k25_100k", "$25k–$100k", 25_000, 100_000),
    ("k100_500k", "$100k–$500k", 100_000, 500_000),
    ("k500_1m", "$500k–$1M", 500_000, 1_000_000),
    ("over_1m", "Over $1M", 1_000_000, None),
]
AMOUNT_BAND_KEYS = [k for k, _, _, _ in AMOUNT_BANDS]
AMOUNT_BAND_RANGE = {k: (lo, hi) for k, _, lo, hi in AMOUNT_BANDS}

DEADLINE_WINDOWS = [30, 60, 90]  # "closing within N days" facets

# --- Application pipeline ---------------------------------------------------
# 'discovered' is the funnel's virtual first stage — it is the open catalog
# itself. An application row is created at 'shortlisted' (the Shortlist
# click) and moves along APP_TRANSITIONS; awarded|declined branch after
# submitted; closed is terminal.

APP_STAGES = [
    ("discovered", "Discovered"),
    ("shortlisted", "Shortlisted"),
    ("preparing", "Preparing"),
    ("submitted", "Submitted"),
    ("awarded", "Awarded"),
    ("declined", "Declined"),
    ("closed", "Closed"),
]
APP_STAGE_KEYS = [k for k, _ in APP_STAGES]
APP_STAGE_LABELS = dict(APP_STAGES)

# Stage subsets the dashboard's overdue/stale queries work from. LIVE_STAGES is
# the stages whose checklist work is still ahead — what a moved deadline is
# reconciled for; OPEN_STAGES adds submitted-but-undecided. Both are subsets of
# APP_STAGE_KEYS (test_spec_conformance guards it), so they live here, not in
# the consumers (pipeline.py, blueprints/applications.py) that import them.
LIVE_STAGES = ("shortlisted", "preparing")
OPEN_STAGES = (*LIVE_STAGES, "submitted")

APP_TRANSITIONS = {
    "shortlisted": ["preparing"],
    "preparing": ["submitted"],
    "submitted": ["awarded", "declined"],
    "awarded": ["closed"],
    "declined": ["closed"],
    "closed": [],
}

# Exit conditions per edge; ids map to evaluators in app/pipeline.py, text is
# the operator-facing failure message.
APP_TRANSITION_CONDITIONS = {
    ("shortlisted", "preparing"): [],
    ("preparing", "submitted"): [
        ("required_checklist_done",
         "Every required checklist item is done (or marked not applicable)."),
    ],
    ("submitted", "awarded"): [
        ("award_recorded",
         "Award amount and award date are recorded on the application."),
    ],
    ("submitted", "declined"): [],
    ("awarded", "closed"): [],
    ("declined", "closed"): [],
}

CHECKLIST_KINDS = ["deadline", "document", "registration", "custom"]
CHECKLIST_STATUSES = ["open", "done", "na"]

# Checklist auto-generation at shortlist time (the obligation->task pattern):
# one deterministic template row per entry; due dates hang off the deadline.
# federal_only rows generate only for the grants_gov source; sam item is
# auto-marked done when the profile already carries the sam_uei certification.
# `doc_type` binds an item to the generated document (a GEN_DOC_TYPE_KEYS key)
# that satisfies it: generating or reviewing that document ticks the item, so
# one obligation is never tracked twice. Items with no generated equivalent
# (letters of support) carry no doc_type. A doc-bearing entry also carries a
# stable `key`, stamped onto the checklist_items row (template_key) so
# auto-complete matches by key — a title a consultant renames no longer breaks
# the link.
CHECKLIST_TEMPLATE = [
    {"title": "Submit the application", "kind": "deadline", "required": True,
     "days_before": 0},
    {"title": "Draft proposal narrative", "kind": "document", "required": True,
     "days_before": 14, "doc_type": "answers_workbook", "key": "narrative"},
    {"title": "Prepare budget", "kind": "document", "required": True,
     "days_before": 14, "doc_type": "budget_summary", "key": "budget"},
    {"title": "Collect letters of support", "kind": "document",
     "required": False, "days_before": 21},
    {"title": "Confirm SAM.gov / UEI registration is current",
     "kind": "registration", "required": True, "days_before": 30,
     "federal_only": True, "auto_done_cert": "sam_uei"},
]

# Generated documents.
GEN_DOC_TYPES = [
    ("loi", "Letter of Intent"),
    ("boilerplate", "Organization Boilerplate"),
    ("budget_summary", "Budget Summary"),
    ("answers_workbook", "Application Answers Workbook"),
    ("cover_sheet", "Submission Cover Sheet"),
]
GEN_DOC_TYPE_KEYS = [k for k, _ in GEN_DOC_TYPES]

# --- Grantee profile --------------------------------------------------------
# Import-first, minimal-click: EIN prefill covers identity; everything else is
# options. Free text only where irreplaceable (mission).

CERTIFICATIONS = [
    ("sam_uei", "SAM.gov / UEI registered"),
    ("state_charity", "State charitable registration"),
    ("single_audit", "Single-audit ready"),
    ("fiscal_sponsor", "Has a fiscal sponsor"),
]
CERTIFICATION_KEYS = [k for k, _ in CERTIFICATIONS]

# Capacity bands reuse the amount-band axis: "what award size can this org
# realistically manage" — compared against opportunity amounts when matching.
CAPACITY_BANDS = AMOUNT_BAND_KEYS

# Profile facts the completeness meter counts; each one unlocks a matching
# dimension ("add N facts to unlock better matches").
PROFILE_FACTS = [
    ("org_type", "organization type"),
    ("state", "home state"),
    ("focus_areas", "focus areas"),
    ("geographies", "geographies served"),
    ("capacity_band", "capacity band"),
    ("mission", "mission statement"),
]

# NTEE major-group letter -> focus area (EIN prefill seeds focus from this).
NTEE_FOCUS_MAP = {
    "A": "arts", "B": "education", "C": "environment", "D": "environment",
    "E": "health", "F": "health", "G": "health", "H": "health",
    "I": "justice", "J": "employment", "K": "food_nutrition", "L": "housing",
    "M": "disaster", "N": "community_dev", "O": "education",
    "P": "social_services", "R": "justice", "S": "community_dev",
    "U": "science_tech", "V": "science_tech",
}

# CSV opportunity import — the v1 answer for state portals and foundation
# lists. One row = one opportunity; the same spec-driven validation as forms.
# `org_types` is semicolon-separated and validated against ORG_TYPE_KEYS.
OPP_IMPORT_FIELDS = [
    {"name": "source_record_id", "label": "Record ID", "type": "text",
     "required": True, "max_length": 80},
    {"name": "title", "label": "Title", "type": "text", "required": True,
     "max_length": 500},
    {"name": "funder_name", "label": "Funder", "type": "text",
     "required": True, "max_length": 200},
    {"name": "synopsis", "label": "Synopsis", "type": "textarea",
     "required": False, "max_length": 20_000},
    {"name": "category", "label": "Category", "type": "select",
     "required": True, "options": FOCUS_AREA_KEYS},
    {"name": "geography", "label": "Geography", "type": "select",
     "required": True, "options": GEOGRAPHIES},
    {"name": "org_types", "label": "Eligible Org Types", "type": "text",
     "required": False, "max_length": 300,
     "help": "Semicolon-separated org type keys."},
    {"name": "amount_floor", "label": "Amount Floor", "type": "number",
     "required": False, "min": 0},
    {"name": "amount_ceiling", "label": "Amount Ceiling", "type": "number",
     "required": False, "min": 0},
    {"name": "open_date", "label": "Open Date", "type": "date",
     "required": False},
    {"name": "close_date", "label": "Close Date", "type": "date",
     "required": False},
    {"name": "status", "label": "Status", "type": "select", "required": True,
     "options": OPP_STATUSES},
    {"name": "raw_url", "label": "Source URL", "type": "text",
     "required": False, "max_length": 500},
]
OPP_IMPORT_COLUMNS = [f["name"] for f in OPP_IMPORT_FIELDS]

# Sync politeness/caps. The classic Grants.gov API is keyless with no
# published numeric limits (the 60/min + 10k/day figures are the separate,
# keyed Simpler.Grants.gov API); ~1 req/sec is voluntary politeness.
SYNC_PAGE_ROWS = 100          # search2 page size per request
SYNC_REQUEST_PAUSE = 1.1      # seconds between API calls (politeness pacing)
SYNC_DETAIL_MAX_PER_RUN = 200  # detail fetches per batch; the run drains the rest

# Seconds a run may spend clearing its detail backlog once the atomic sweep has
# committed. Bounding the run is what lets the staleness cutoff below tell slow
# from dead: worst case is a full sweep (~300 paced pages, ~6 min) plus a capped
# detail batch (~4 min) plus this — ~20 min, so 4 hours leaves 12x headroom.
# Nothing heartbeats, so the cutoff bounds the whole run, not idle time.
SYNC_DRAIN_BUDGET = 600

# A row still 'running' this long after it started is presumed abandoned. This
# is the fallback: a same-host run whose owner pid is gone is reaped at once,
# and only a run this can't prove dead (another host, or a legacy row with no
# owner_pid) waits out the cutoff. db.now()'s format sorts lexically, so it is
# a plain SQL `<`.
SYNC_STALE_AFTER = 4 * 3600

GRANTS_GOV_ATTRIBUTION = (
    "This product uses the Grants.gov API but is not endorsed or certified by"
    " the U.S. Department of Health and Human Services.")

# --- Reports ----------------------------------------------------------------
# Columns are the CSV headers; the in-app and Markdown views use the same set.
# R5 is internal-only (source operations); the rest scope to the client user.

REPORTS = {
    "R1": {"name": "Pipeline Report",
           "columns": ["Client", "Opportunity", "Stage", "Fit", "Deadline",
                       "Submitted", "Award Amount"]},
    "R2": {"name": "Deadline Calendar (next 90 days)",
           "columns": ["Due", "Kind", "Client", "Item", "Application"]},
    "R3": {"name": "Award History",
           "columns": ["Client", "Opportunity", "Funder", "Award Amount",
                       "Award Date", "Submitted"]},
    "R4": {"name": "Client Activity",
           "columns": ["Client", "Applications", "Shortlisted", "Preparing",
                       "Submitted", "Awarded", "Awarded YTD ($)",
                       "Last Activity"]},
    "R5": {"name": "Source & Sync Health", "internal_only": True,
           "columns": ["Source", "Kind", "Opportunities", "Last Sync",
                       "Last Run", "Added", "Updated", "Closed",
                       "Quarantined", "Note"]},
}

# --- Audit ------------------------------------------------------------------

AUDIT_ACTIONS = ["create", "update", "delete", "stage_change", "stage_correct",
                 "login", "login_failed", "export", "sync", "generate"]

# --- Account form validation ------------------------------------------------
# The admin Users form (blueprints/admin.py) and the create-user /
# reset-password CLI (app/__init__.py) enforce the same account rules and raise
# these byte-identical messages. Both paths import them from here so the copies
# cannot drift — one home for the password minimum, one per shared message. The
# structurally-different logic (username uniqueness, role<->client_id, the
# new-vs-edit password rule) stays in each caller.

PASSWORD_MIN_LENGTH = 8
USERNAME_REQUIRED_MESSAGE = "Username is required (no spaces, max 60 chars)."
DISPLAY_NAME_REQUIRED_MESSAGE = "Display name is required (max 120 chars)."
EMAIL_REQUIRED_MESSAGE = "A valid email is required (max 254 chars)."
PASSWORD_MIN_MESSAGE = (
    f"Password must be at least {PASSWORD_MIN_LENGTH} characters.")

# --- Misc application limits ------------------------------------------------

MAX_UPLOAD_BYTES = 10 * 1024 * 1024  # 10 MB

# List caps — "Showing N of M" past them.
LIST_MAX_ROWS = 200      # entity list screens
IMPORT_MAX_ROWS = 500    # bulk CSV import: data rows accepted per file
DASHBOARD_MAX_ROWS = 25  # dashboard tables

# "Fresh matches" — open opportunities scoring at least this. One home so the
# dashboard highlight and the cron digest's "what's new" section never diverge.
MATCH_HIGHLIGHT_SCORE = 60

# Digest fresh-matches listed per client before a "+N more" line — keeps a
# nightly email scannable when a big sync lands many new matches at once.
DIGEST_FRESH_PER_CLIENT = 5

# Human labels for static enum keys wherever the UI shows one.
OPTION_LABELS = {
    **dict(ORG_TYPES), **dict(FOCUS_AREAS), **dict(CERTIFICATIONS),
    **dict(GEN_DOC_TYPES), **OPP_STATUS_LABELS,
    **{k: label for k, label, _, _ in AMOUNT_BANDS},
    "US": "National (US)", "api": "API", "csv": "CSV import",
    "running": "Running", "ok": "OK", "failed": "Failed",
    "abandoned": "Abandoned",
}
