"""Document generation: templates filled from data already entered.

Pure functions over (profile, opportunity, application): nothing is invented
— any fact the profile doesn't hold renders as a visible [ADD: ...]
placeholder, so a generated document is honest about what still needs a
human. Output is Markdown; the viewer renders it (HTML-escaped first — no
raw HTML ever executes) and print-to-PDF is the export path.
"""

from . import db as database
from . import spec


def _need(value, label):
    return value if value not in (None, "") else f"[ADD: {label}]"


def money(value):
    """Whole-dollar display string, or None. Public: also registered as the
    `money` Jinja filter so documents and screens format amounts alike."""
    return f"${value:,.0f}" if value is not None else None


def _amount_range(opp):
    if opp["amount_floor"] is None and opp["amount_ceiling"] is None:
        return None
    return (f"{money(opp['amount_floor'] or opp['amount_ceiling'])}"
            f"–{money(opp['amount_ceiling'] or opp['amount_floor'])}")


def _focus_labels(profile):
    return ", ".join(spec.OPTION_LABELS[f] for f in profile["focus_areas"]) \
        or None


def generate_loi(profile, opp, application):
    org = profile["client_name"]
    return f"""# Letter of Intent — {opp['title']}

**To:** {_need(opp['funder_name'], 'funder contact')}
**From:** {org}{', ' + profile['city'] if profile['city'] else ''}{', ' + profile['state'] if profile['state'] else ''}
**Re:** {opp['title']}{' (' + opp['opp_number'] + ')' if opp['opp_number'] else ''}
**Deadline:** {_need(opp['close_date'], 'application deadline')}

Dear {_need(opp['funder_name'], 'funder contact')},

{org} respectfully submits this letter of intent for **{opp['title']}**.

{_need(profile['mission'], 'mission statement — one paragraph on who you serve and how')}

Our work centers on {_need(_focus_labels(profile), 'focus areas — set them on the profile')},
serving {_need(', '.join(profile['geographies']) or None, 'geographies served')}.
{'We anticipate requesting support within the posted range of ' + _amount_range(opp) + '.' if _amount_range(opp) else '[ADD: anticipated request amount]'}

[ADD: 2-3 sentences on the specific project this funding would support]

We welcome the opportunity to submit a full application.

Sincerely,
{_need(profile['primary_contact_name'], 'signatory')}
{org}
"""


def generate_boilerplate(profile, opp, application):
    ein = profile["ein"]
    return f"""# Organization Boilerplate — {profile['client_name']}

Reusable "about us" block for applications; keep it current and paste
anywhere a funder asks who you are.

## About {profile['client_name']}

{_need(profile['mission'], 'mission statement')}

| Fact | Value |
|---|---|
| Legal name | {profile['client_name']} |
| EIN | {_need(ein, 'EIN — use Prefill from EIN')} |
| Organization type | {_need(spec.OPTION_LABELS.get(profile['org_type']), 'organization type')} |
| Location | {_need(profile['city'], 'city')}, {_need(profile['state'], 'state')} |
| Annual revenue | {money(profile['annual_revenue']) or '[ADD: annual revenue]'} |
| Focus areas | {_need(_focus_labels(profile), 'focus areas')} |
| Geographies served | {_need(', '.join(profile['geographies']) or None, 'geographies served')} |
| Registrations | {', '.join(spec.OPTION_LABELS[c] for c in profile['certifications']) or '[ADD: SAM/UEI and state registrations]'} |
"""


def generate_budget_summary(profile, opp, application):
    return f"""# Budget Summary — {opp['title']}

Posted award range: {_amount_range(opp) or '[ADD: award range — not posted]'}
Organization capacity band: {_need(spec.OPTION_LABELS.get(profile['capacity_band']), 'capacity band')}

| Line | Amount (USD) | Notes |
|---|---|---|
| Personnel | [ADD: amount] | |
| Fringe | [ADD: amount] | |
| Travel | [ADD: amount] | |
| Supplies | [ADD: amount] | |
| Contractual | [ADD: amount] | |
| Indirect | [ADD: amount] | [ADD: rate or de minimis 10%] |
| **Total request** | **[ADD: total]** | must sit inside the posted range |
"""


def generate_answers_workbook(profile, opp, application):
    return f"""# Application Answers Workbook — {opp['title']}

Draft every portal answer here first; paste into the funder's portal at
submission time. Nothing is asked twice: identity and boilerplate come from
the profile.

## 1. Organization identity
{profile['client_name']} — EIN {_need(profile['ein'], 'EIN')} —
{_need(profile['city'], 'city')}, {_need(profile['state'], 'state')}

## 2. Mission
{_need(profile['mission'], 'mission statement')}

## 3. Project narrative
[ADD: the project story — need, approach, outcomes]

## 4. Statement of need
[ADD: data-backed need statement for {_need(spec.OPTION_LABELS.get(opp['category']), 'category')}]

## 5. Outcomes and evaluation
[ADD: measurable outcomes and how you will track them]

## 6. Budget narrative
[ADD: narrative matching the Budget Summary lines]

## 7. Organizational capacity
{_need(profile['mission'], 'capacity paragraph')} —
annual revenue {money(profile['annual_revenue']) or '[ADD: annual revenue]'}.
"""


def generate_cover_sheet(profile, opp, application):
    return f"""# Submission Cover Sheet — {opp['title']}

| | |
|---|---|
| Opportunity | {opp['title']} |
| Opportunity number | {_need(opp['opp_number'], 'opportunity number')} |
| Funder | {opp['funder_name']} |
| Deadline | {_need(opp['close_date'], 'deadline')} |
| Applicant | {profile['client_name']} (EIN {_need(profile['ein'], 'EIN')}) |
| Contact | {profile['primary_contact_name']} <{profile['primary_contact_email']}> |
| Requested amount | [ADD: final request amount] |
| Submission portal | {_need(opp['raw_url'], 'portal URL')} |
| Submitted on | {_need(application['submit_date'], 'submit date — set when submitted')} |

Checklist state at generation time is recorded in the application activity
feed. Actual portal submission is a human step — this sheet rides along.
"""


GENERATORS = {
    "loi": generate_loi,
    "boilerplate": generate_boilerplate,
    "budget_summary": generate_budget_summary,
    "answers_workbook": generate_answers_workbook,
    "cover_sheet": generate_cover_sheet,
}


def generate(doc_type, profile, opp, application, created_by=None,
             is_draft=False, body_md=None):
    """Create one generated_documents row. Returns its id."""
    title = f"{spec.OPTION_LABELS.get(doc_type, doc_type)} — {opp['title']}"
    body = body_md or GENERATORS[doc_type](profile, opp, application)
    return database.insert(
        "generated_documents",
        {"application_id": application["id"], "doc_type": doc_type,
         "title": title[:200], "body_md": body, "is_draft": int(is_draft),
         "created_by": created_by,
         # Permanent: how the row was produced. is_draft clears when a human
         # reviews the text; provenance never does. An AI draft is created with
         # is_draft set, so is_draft-at-creation is the AI-assisted signal.
         "provenance": "ai_assisted" if is_draft else "generated"},
        audit_action="generate", application_id=application["id"],
        summary=f"document generated: {title[:120]}"
                + (" [DRAFT]" if is_draft else ""))
