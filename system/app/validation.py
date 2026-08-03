"""Spec-driven form validation engine.

Walks a field-spec list — spec.OPP_IMPORT_FIELDS, or one a blueprint builds —
and validates a POSTed form against it. Returns (values, errors): cleaned
values keyed by field name, and per-field error messages. Nothing is persisted
by callers unless errors is empty.
"""

import math
import re
from datetime import date

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def parse_date(value):
    try:
        return date.fromisoformat(value)
    except (ValueError, TypeError):
        return None


def validate_fields(fields, formdata, dynamic_options=None):
    """dynamic_options: {field_name: [allowed string values]} for dynamic selects."""
    dynamic_options = dynamic_options or {}
    values, errors = {}, {}

    for f in fields:
        name, ftype = f["name"], f["type"]
        raw = formdata.get(name, "")
        raw = raw.strip() if isinstance(raw, str) else raw

        if ftype == "checkbox":
            values[name] = 1 if raw in ("on", "1", 1, True) else 0
            if f.get("required") and not values[name]:
                errors[name] = f"{f['label']} must be confirmed."
            continue

        if raw == "" or raw is None:
            if f.get("required"):
                errors[name] = f"{f['label']} is required."
            else:
                values[name] = None
            continue

        if ftype in ("text", "textarea", "email"):
            limit = f.get("max_length")
            if limit and len(raw) > limit:
                errors[name] = f"{f['label']} exceeds {limit} characters."
                continue
            if ftype == "email" and not _EMAIL_RE.match(raw):
                errors[name] = f"{f['label']} must be a valid email address."
                continue
            pattern = f.get("pattern")
            if pattern and not re.match(pattern, raw):
                errors[name] = f"{f['label']} does not match the required format."
                continue
            values[name] = raw

        elif ftype == "date":
            parsed = parse_date(raw)
            if parsed is None:
                errors[name] = f"{f['label']} must be a valid date (YYYY-MM-DD)."
                continue
            after = f.get("after")
            if after and values.get(after):
                other = parse_date(values[after])
                if other and parsed <= other:
                    errors[name] = f"{f['label']} must be after {after.replace('_', ' ')}."
                    continue
            values[name] = raw

        elif ftype == "number":
            try:
                num = float(raw)
                if not math.isfinite(num):
                    raise ValueError
            except ValueError:
                errors[name] = f"{f['label']} must be a number."
                continue
            if f.get("min") is not None and num < f["min"]:
                errors[name] = f"{f['label']} must be at least {f['min']}."
                continue
            if f.get("max") is not None and num > f["max"]:
                errors[name] = f"{f['label']} must be at most {f['max']}."
                continue
            values[name] = num

        elif ftype == "select":
            options = f.get("options")
            if isinstance(options, str) and options.startswith("dynamic:"):
                options = dynamic_options.get(name, [])
            if raw not in [str(o) for o in options]:
                errors[name] = f"{f['label']} has an invalid selection."
                continue
            values[name] = raw

    # Unknown fields are rejected (forms-catalog shared validation rule).
    known = {f["name"] for f in fields} | {"csrf_token"}
    for key in formdata:
        if key not in known:
            errors[key] = "Unknown field."

    return values, errors
