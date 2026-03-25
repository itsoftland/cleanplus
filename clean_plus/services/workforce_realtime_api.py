from datetime import datetime, timedelta

import frappe
from frappe.utils import now_datetime, getdate



# Helpers
def _today_bounds():
    """Return (start_dt, end_dt, today_iso) in site timezone."""
    now = now_datetime()  # tz-aware (site timezone)
    today = getdate(now)
    start = datetime.combine(today, datetime.min.time()).replace(tzinfo=now.tzinfo)
    end = start + timedelta(days=1)
    return start, end, today.isoformat()


def _active_employees_set():
    return set(frappe.get_all("Employee", filters={"status": "Active"}, pluck="name"))


def _employees_details_map(employee_ids):
    """Return dict: emp_id -> {'name': emp_id, 'employee_name': 'Full Name'}"""
    if not employee_ids:
        return {}
    rows = frappe.get_all(
        "Employee",
        filters={"name": ["in", list(employee_ids)]},
        fields=["name", "employee_name"],
        limit_page_length=0,
    )
    return {r["name"]: {"name": r["name"], "employee_name": r.get("employee_name") or r["name"]} for r in rows}


def _on_leave_today_set(date_iso):
    rows = frappe.get_all(
        "Leave Application",
        filters=[
            ["from_date", "<=", date_iso],
            ["to_date", ">=", date_iso],
            ["status", "=", "Approved"],
            ["docstatus", "=", 1],
        ],
        pluck="employee",
        limit_page_length=0,
    )
    return set(rows)


def _checked_in_today_set(start_dt, end_dt):
    # DISTINCT employees with an IN log today
    rows = frappe.db.sql(
        """
        SELECT DISTINCT employee
        FROM `tabEmployee Checkin`
        WHERE time >= %s AND time < %s
          AND log_type = 'IN'
        """,
        (start_dt, end_dt),
        as_dict=False,
    )
    return set(r[0] for r in rows if r and r[0])


def _ordered_list_from_ids(emp_ids):
    """Return list of dicts [{name, employee_name}] sorted by employee_name, then name."""
    details = _employees_details_map(emp_ids)
    items = list(details.values())
    items.sort(key=lambda x: ((x.get("employee_name") or "").lower(), x.get("name") or ""))
    return items



# today lists
def _outpass_today_list(date_iso):
    rows = frappe.get_all(
        "Outpass Request",
        filters=[["date", "=", date_iso], ["docstatus", "!=", 2]],
        fields=["name", "employee", "purpose_type", "purpose"],
        order_by="employee asc, name asc",
        limit_page_length=0,
    )

    # Collect IDs to bulk-lookup:
    #  - first, the explicit employee links that exist
    #  - second, for rows missing employee, include the outpass.name as a possible fallback id
    employee_ids = [r["employee"] for r in rows if r.get("employee")]
    fallback_ids = [r["name"] for r in rows if not r.get("employee")]
    # Combine (duplicates harmless)
    lookup_ids = employee_ids + fallback_ids

    # Bulk fetch employee details for all candidate ids
    emp_map = _employees_details_map(lookup_ids)

    for r in rows:
        # Prefer the explicit employee link, otherwise try the outpass name as fallback
        lookup_key = r.get("employee") or r.get("name")
        emp = emp_map.get(lookup_key)
        if emp:
            r["employee_name"] = emp["employee_name"]
        else:
            # If not found in Employee, fallback to a safe default string
            r["employee_name"] = "Unknown"

        # Normalize purpose field as before
        r["purpose"] = (r.get("purpose_type") or "") or (r.get("purpose") or "")

    return rows




def _security_gate_today_list(date_iso):
    rows = frappe.get_all(
        "Security Gate Checkin",
        filters=[["date", "=", date_iso], ["docstatus", "!=", 2]],
        fields=["name", "employee"],
        order_by="employee asc, name asc",
        limit_page_length=0,
    )
    emp_map = _employees_details_map([r["employee"] for r in rows if r.get("employee")])
    for r in rows:
        emp = emp_map.get(r.get("employee"))
        if emp:
            r["employee_name"] = emp["employee_name"]
    return rows


def _overtime_today_list(date_iso):
    fields = ["name", "employee"]
    try:
        frappe.get_meta("Overtime Checkin").get_field("total_overtime")
        fields.append("total_overtime")
    except Exception:
        pass

    rows = frappe.get_all(
        "Overtime Checkin",
        filters=[["date", "=", date_iso], ["docstatus", "!=", 2]],
        fields=fields,
        order_by="employee asc, name asc",
        limit_page_length=0,
    )
    emp_map = _employees_details_map([r["employee"] for r in rows if r.get("employee")])
    for r in rows:
        emp = emp_map.get(r.get("employee"))
        if emp:
            r["employee_name"] = emp["employee_name"]
        if "total_overtime" in r and r.get("total_overtime"):
            r["session_duration"] = r["total_overtime"]
    return rows



@frappe.whitelist(allow_guest=True, methods=["GET"])
def get_workforce_data():
    """
    Returns counts + explicit employee lists for:
      - checked_in: employees with IN check-in today
      - not_checked_in: Active - CheckedIn - OnLeave
      - on_leave: employees with approved leave overlapping today
      - outpass_today: Outpass Request docs for today
      - security_gate_today: Security Gate Checkin docs for today
      - overtime_today: Overtime Checkin docs for today
    Each list item includes: { name, employee_name } and may include extra fields
    like purpose or session_duration for nicer display.
    """
    start_dt, end_dt, date_iso = _today_bounds()

    active = _active_employees_set()
    on_leave = _on_leave_today_set(date_iso)
    checked_in = _checked_in_today_set(start_dt, end_dt)
    not_checked_in = (active - checked_in) - on_leave

    outpass_list = _outpass_today_list(date_iso)
    secgate_list = _security_gate_today_list(date_iso)
    overtime_list = _overtime_today_list(date_iso)

    data = {
        "date": date_iso,
        "checked_in": {
            "count": len(checked_in),
            "employees": _ordered_list_from_ids(checked_in),
            "label": "Checked In Today",
        },
        "not_checked_in": {
            "count": len(not_checked_in),
            "employees": _ordered_list_from_ids(not_checked_in),
            "label": "Not Checked In Today (excludes approved leave)",
        },
        "on_leave": {
            "count": len(on_leave),
            "employees": _ordered_list_from_ids(on_leave),
            "label": "On Leave Today (Approved)",
        },
        "outpass_today": {
            "count": len(outpass_list),
            "list": outpass_list,
            "label": "Outpass Used Today",
        },
        "security_gate_today": {
            "count": len(secgate_list),
            "list": secgate_list,
            "label": "Security Gate Check-in (Off-Duty) Today",
        },
        "overtime_today": {
            "count": len(overtime_list),
            "list": overtime_list,
            "label": "Overtime Check-in Today",
        },
    }
    return data
