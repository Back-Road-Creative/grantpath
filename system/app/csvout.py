"""Shared CSV export helpers: one formula-safe cell neutralizer and one
download response, used by both the report exports and the audit-log export."""

from flask import Response

from . import db as database


def csv_safe(row):
    """Neutralize spreadsheet formula injection in exported cells."""
    return ["'" + cell if isinstance(cell, str)
            and cell.startswith(("=", "+", "-", "@")) else cell for cell in row]


def download(body, stem):
    """A text/csv attachment named `<stem>-YYYYMMDD.csv`. `body` goes to
    Response untouched, so it may be a whole string (the row-capped report
    exports) or a generator yielding one row at a time (the uncapped audit-log
    export, which must never be buffered)."""
    return Response(body, mimetype="text/csv", headers={
        "Content-Disposition": "attachment; filename="
        f"{stem}-{database.today().replace('-', '')}.csv"})
