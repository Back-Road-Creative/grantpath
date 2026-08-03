"""Spec <-> schema <-> UI conformance: the spec module is the single home;
nothing may drift from it."""

import re
from pathlib import Path

from app import db as database
from app import documents, pipeline, spec
from app.blueprints import reports as reports_bp

SCHEMA = (Path(__file__).resolve().parents[1] / "app"
          / "schema.sql").read_text()


def test_every_schema_slot_has_a_sub_and_vice_versa():
    slots = set(re.findall(r"\{(\w+)\}", SCHEMA))
    subs = set(database.SCHEMA_SUBS)
    assert slots == subs, (f"schema slots without subs: {slots - subs};"
                           f" unused subs: {subs - slots}")


def test_transitions_reference_real_stages():
    for source, targets in spec.APP_TRANSITIONS.items():
        assert source in spec.APP_STAGE_KEYS
        for target in targets:
            assert target in spec.APP_STAGE_KEYS
    for (source, target) in spec.APP_TRANSITION_CONDITIONS:
        assert target in spec.APP_TRANSITIONS[source], \
            f"condition on nonexistent edge {source}->{target}"


def test_every_transition_edge_has_a_condition_entry():
    edges = {(s, t) for s, targets in spec.APP_TRANSITIONS.items()
             for t in targets}
    assert edges == set(spec.APP_TRANSITION_CONDITIONS)


def test_checklist_template_is_well_formed():
    for entry in spec.CHECKLIST_TEMPLATE:
        assert entry["kind"] in spec.CHECKLIST_KINDS
        assert isinstance(entry["required"], bool)
        assert entry["days_before"] >= 0
        cert = entry.get("auto_done_cert")
        assert cert is None or cert in spec.CERTIFICATION_KEYS
        doc_type = entry.get("doc_type")
        assert doc_type is None or doc_type in spec.GEN_DOC_TYPE_KEYS, \
            f"'{entry['title']}' names an unknown document type"
        # A doc_type only makes sense on a document item.
        assert doc_type is None or entry["kind"] == "document"
    bound = [e["doc_type"] for e in spec.CHECKLIST_TEMPLATE
             if e.get("doc_type")]
    assert len(bound) == len(set(bound)), "two checklist items share a doc_type"


def test_every_doc_type_has_a_generator():
    # The packet and staleness checks call GENERATORS[doc_type] for any key
    # the schema allows, so the two sets must match exactly.
    assert set(documents.GENERATORS) == set(spec.GEN_DOC_TYPE_KEYS)


def test_report_rows_match_declared_columns(app):
    with app.app_context():
        for report_id, report in spec.REPORTS.items():
            rows = reports_bp.ROW_BUILDERS[report_id]()
            width = len(report["columns"])
            for row in rows:
                assert len(row) == width, \
                    f"{report_id} row width {len(row)} != {width}"
            assert rows, f"{report_id} has no rows over the demo seed"


def test_option_labels_cover_every_ui_enum():
    for key in (spec.ORG_TYPE_KEYS + spec.FOCUS_AREA_KEYS
                + spec.CERTIFICATION_KEYS + spec.OPP_STATUSES
                + spec.AMOUNT_BAND_KEYS + spec.GEN_DOC_TYPE_KEYS):
        assert key in spec.OPTION_LABELS, f"no label for '{key}'"


def test_stage_subsets_are_spec_owned_subsets_of_stage_keys():
    # LIVE_STAGES / OPEN_STAGES drive the overdue/stale dashboard queries; the
    # spec is their single home, so they must be defined here and stay subsets
    # of APP_STAGE_KEYS — nothing may drift from it.
    stage_keys = set(spec.APP_STAGE_KEYS)
    assert set(spec.LIVE_STAGES) <= stage_keys, \
        "LIVE_STAGES must be a subset of APP_STAGE_KEYS"
    assert set(spec.OPEN_STAGES) <= stage_keys, \
        "OPEN_STAGES must be a subset of APP_STAGE_KEYS"
    # OPEN_STAGES is LIVE_STAGES plus submitted-but-undecided.
    assert set(spec.LIVE_STAGES) <= set(spec.OPEN_STAGES)
    # Single home: consumers read spec's copy; pipeline keeps none of its own.
    assert not hasattr(pipeline, "LIVE_STAGES")
    assert not hasattr(pipeline, "OPEN_STAGES")


def test_maps_land_in_canonical_sets():
    for value in spec.GRANTS_GOV_APPLICANT_MAP.values():
        assert value in spec.ORG_TYPE_KEYS
    for value in spec.GRANTS_GOV_CATEGORY_MAP.values():
        assert value in spec.FOCUS_AREA_KEYS
    for value in spec.NTEE_FOCUS_MAP.values():
        assert value in spec.FOCUS_AREA_KEYS
