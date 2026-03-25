import frappe
from datetime import datetime, timedelta


def timedelta_to_datetime(date, td):
    """
    Security Gate Sessions stores 'time' as timedelta (seconds from midnight).
    This converts it to a full datetime by combining with the parent doc's date.
    
    Example: date=2026-03-09, td=timedelta(seconds=62498)
             62498 seconds = 17:21:38
             result = datetime(2026, 03, 09, 17, 21, 38)
    """
    if isinstance(td, timedelta):
        midnight = datetime.combine(date, datetime.min.time())
        return midnight + td
    # Already a datetime or time string — return as-is
    return td


@frappe.whitelist()
def get_security_gate_checkins(employee, date):
    """
    Fetches Security Gate Sessions for a given employee and date.
    
    Returns a list of dicts in the same shape as get_employee_checkins:
        [{ "name": <child row hash>, "time": <datetime string>, "log_type": "IN"/"OUT" }]
    
    This consistent shape means the frontend dialog code works
    identically regardless of which source is selected.
    """

    # Step 1 — Find the parent Security Gate Checkin doc for this employee + date
    matching_docs = frappe.get_all(
        "Security Gate Checkin",
        filters={"employee": employee, "date": date},
        fields=["name", "date"],
        limit=1
    )

    if not matching_docs:
        # No gate checkin record found for this employee on this date
        return []

    parent_doc = frappe.get_doc("Security Gate Checkin", matching_docs[0].name)

    # Step 2 — Loop through child rows (security_gate_sessions)
    result = []

    for session in parent_doc.security_gate_sessions:
        # Step 3 — Convert timedelta to full datetime
        full_datetime = timedelta_to_datetime(parent_doc.date, session.time)

        result.append({
            "name": session.name,                          # child row hash e.g. "2ob4o03paq"
            "time": str(full_datetime),                    # "2026-03-09 17:21:38" — same format as Employee Checkin
            "log_type": session.log_type                   # "IN" or "OUT"
        })

    # Step 4 — Sort by time ascending so dialog shows chronological order
    result.sort(key=lambda x: x["time"])

    return result
