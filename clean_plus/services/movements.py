import frappe
from frappe import _
from frappe.utils import now_datetime


# ============================================================
# SECTION 1 — API METHODS
# Whitelisted methods called from frontend JS
# ============================================================

@frappe.whitelist()
def get_employee_checkins(employee, date):
    """Fetch Employee Checkin records for a specific employee and date"""
    logs = frappe.get_all(
        "Employee Checkin",
        filters={
            "employee": employee,
            "time": ["between", [f"{date} 00:00:00", f"{date} 23:59:59"]],
        },
        fields=["name", "time", "log_type"],
        order_by="time asc"
    )
    return logs


# ============================================================
# SECTION 2 — HELPER: SOURCE BRANCHING
# All validate/submit/cancel logic branches through here
# based on checkin_source field on the parent Outpass Request
# ============================================================

def _is_security_gate_source(doc):
    """Returns True if checkin source is Security Gate Checkin"""
    return doc.get("checkin_source") == "Security Gate Checkin"


def _get_linked_outpass_for_session(session_name):
    """
    Check if a Security Gate Sessions row is already linked to an outpass.
    Returns the linked outpass name or None.
    
    Uses frappe.db.get_value on the child table directly via its name (hash).
    """
    return frappe.db.get_value(
        "Security Gate Sessions",
        session_name,
        "custom_linked_outpass"
    )


def _get_linked_movement_for_checkin(checkin_name):
    """
    Check if an Employee Checkin row is already linked to an outpass.
    Returns the linked movement name or None.
    """
    return frappe.db.get_value(
        "Employee Checkin",
        checkin_name,
        "custom_linked_movement"
    )


# ============================================================
# SECTION 3 — VALIDATE
# Runs before every save. Two checks:
# 1. Duplicate checkin check (branches by source)
# 2. Incomplete intervals check before deduction decision
# ============================================================

def validate(doc, method):
    """Validation before save"""

    is_gate = _is_security_gate_source(doc)

    # --- Check 1: Ensure checkins are not already linked to another outpass ---
    for row in doc.outpass_intervals:
        for checkin_field in ['out_checkin', 'in_checkin']:
            checkin_id = row.get(checkin_field)
            if not checkin_id:
                continue

            if is_gate:
                # Security Gate path — check custom_linked_outpass on Security Gate Sessions
                existing = _get_linked_outpass_for_session(checkin_id)
            else:
                # Employee Checkin path — check custom_linked_movement on Employee Checkin
                existing = _get_linked_movement_for_checkin(checkin_id)

            if existing and existing != doc.name:
                frappe.throw(
                    _("Check-in {0} is already linked to outpass {1}").format(checkin_id, existing)
                )

    # --- Check 2: All intervals must have IN checkins before deduction decision ---
    if doc.workflow_state == "Pending Deduction Decision":
        for row in doc.outpass_intervals:
            if row.out_checkin and not row.in_checkin:
                frappe.throw(
                    _("Cannot proceed to deduction decision. All outpass intervals must have return (IN) time.")
                )


# ============================================================
# SECTION 4 — ON UPDATE
# Triggered after save. Stamps approver and handles
# workflow transition to Pending Deduction Decision.
# No checkin source branching needed here.
# ============================================================

def on_update(doc, method):
    """Triggered after save"""

    if doc.workflow_state == "Approved" and not doc.get("approver"):
        doc.db_set('approver', frappe.session.user, update_modified=False)
        doc.db_set('custom_approval_date', now_datetime(), update_modified=False)

        if doc.get("purpose_type") == "Unofficial":
            all_complete = all(
                not (row.out_checkin and not row.in_checkin)
                for row in doc.outpass_intervals
            )

            if all_complete:
                send_deduction_decision_notification(doc)
                if doc.workflow_state != "Pending Deduction Decision":
                    try:
                        from frappe.model.workflow import apply_workflow
                        apply_workflow(doc, "Pending Deduction Decision")
                    except Exception as e:
                        frappe.log_error(f"Workflow transition failed: {str(e)}")
            else:
                frappe.msgprint(
                    _("Outpass approved. Please add return (IN) times before proceeding to deduction decision."),
                    title=_("Action Required"),
                    indicator="orange"
                )


# ============================================================
# SECTION 5 — ON UPDATE AFTER SUBMIT
# Handles IN checkin additions on an already-approved outpass.
# No checkin source branching needed here.
# ============================================================

def on_update_after_submit(doc, method):
    """Handle updates after submission"""

    if doc.workflow_state == "Approved" and doc.get("purpose_type") == "Unofficial":
        all_complete = all(
            not (row.out_checkin and not row.in_checkin)
            for row in doc.outpass_intervals
        )

        if all_complete:
            send_deduction_decision_notification(doc)
            try:
                from frappe.model.workflow import apply_workflow
                apply_workflow(doc, "Pending Deduction Decision")
                frappe.msgprint(
                    _("Return times added. Request moved to Pending Deduction Decision."),
                    title=_("Success"),
                    indicator="green"
                )
            except Exception as e:
                frappe.log_error(f"Workflow transition failed: {str(e)}")


# ============================================================
# SECTION 6 — ON SUBMIT
# Stamps the checkin rows as linked to this outpass.
# Branches by checkin_source:
#   Security Gate → stamp custom_linked_outpass on Security Gate Sessions
#   Employee Checkin → stamp custom_linked_movement on Employee Checkin
# ============================================================

def on_submit(doc, method):
    """Link selected checkins to this Outpass Request on submission"""

    is_gate = _is_security_gate_source(doc)

    for row in doc.outpass_intervals:
        if is_gate:
            # Stamp Security Gate Sessions child rows
            if row.out_checkin:
                frappe.db.set_value(
                    "Security Gate Sessions",
                    row.out_checkin,
                    "custom_linked_outpass",
                    doc.name
                )
            if row.in_checkin:
                frappe.db.set_value(
                    "Security Gate Sessions",
                    row.in_checkin,
                    "custom_linked_outpass",
                    doc.name
                )
        else:
            # Stamp Employee Checkin records
            if row.out_checkin:
                frappe.db.set_value(
                    "Employee Checkin",
                    row.out_checkin,
                    "custom_linked_movement",
                    doc.name
                )
            if row.in_checkin:
                frappe.db.set_value(
                    "Employee Checkin",
                    row.in_checkin,
                    "custom_linked_movement",
                    doc.name
                )

    frappe.msgprint(_("Outpass Request submitted successfully"))


# ============================================================
# SECTION 7 — ON CANCEL
# Clears the linked outpass/movement stamp when cancelled.
# Branches by checkin_source same as on_submit.
# ============================================================

def on_cancel(doc, method):
    """Unlink checkins when outpass is cancelled"""

    is_gate = _is_security_gate_source(doc)

    for row in doc.outpass_intervals:
        if is_gate:
            if row.out_checkin:
                frappe.db.set_value(
                    "Security Gate Sessions",
                    row.out_checkin,
                    "custom_linked_outpass",
                    None
                )
            if row.in_checkin:
                frappe.db.set_value(
                    "Security Gate Sessions",
                    row.in_checkin,
                    "custom_linked_outpass",
                    None
                )
        else:
            if row.out_checkin:
                frappe.db.set_value(
                    "Employee Checkin",
                    row.out_checkin,
                    "custom_linked_movement",
                    None
                )
            if row.in_checkin:
                frappe.db.set_value(
                    "Employee Checkin",
                    row.in_checkin,
                    "custom_linked_movement",
                    None
                )


# ============================================================
# SECTION 8 — NOTIFICATIONS
# ============================================================

def send_approval_notification(doc):
    """Send notification to all users with Outpass Approver role"""
    approvers = frappe.get_all(
        "Has Role",
        filters={"role": "Outpass Approver", "parenttype": "User"},
        fields=["parent"]
    )
    for approver in approvers:
        frappe.get_doc({
            "doctype": "Notification Log",
            "subject": _("Outpass Approval Required: {0}").format(_get_employee_name(doc) or doc.employee),
            "email_content": _("Outpass request for {0} on {1} requires your approval").format(
                _get_employee_name(doc) or doc.employee, doc.date
            ),
            "for_user": approver.parent,
            "document_type": doc.doctype,
            "document_name": doc.name,
            "from_user": doc.owner,
            "type": "Alert"
        }).insert(ignore_permissions=True)

        frappe.publish_realtime(
            event="eval_js",
            message="frappe.show_alert({message: __('New Outpass Request pending approval'), indicator: 'orange'})",
            user=approver.parent
        )


def send_deduction_decision_notification(doc):
    """Send notification to deduction authorities (role-based)"""
    authorities = frappe.get_all(
        "Has Role",
        filters={"role": "Outpass Deduction Authority", "parenttype": "User"},
        fields=["parent"]
    )
    for authority in authorities:
        frappe.get_doc({
            "doctype": "Notification Log",
            "subject": _("Salary Deduction Decision Required: {0}").format(_get_employee_name(doc) or doc.employee),
            "email_content": _("Approved unofficial outpass for {0} on {1} requires deduction decision").format(
                _get_employee_name(doc) or doc.employee, doc.date
            ),
            "for_user": authority.parent,
            "document_type": doc.doctype,
            "document_name": doc.name,
            "from_user": doc.get("approver") or doc.owner,
            "type": "Alert"
        }).insert(ignore_permissions=True)

        frappe.publish_realtime(
            event="eval_js",
            message="frappe.show_alert({message: __('Deduction decision required for outpass'), indicator: 'blue'})",
            user=authority.parent
        )


# ============================================================
# SECTION 9 — HELPERS
# ============================================================

def _get_employee_name(doc):
    """Get employee display name safely"""
    if hasattr(doc, "employee_name") and doc.employee_name:
        return doc.employee_name
    if doc.get("employee"):
        return frappe.db.get_value("Employee", doc.employee, "employee_name") or doc.employee
    return ""


# ============================================================
# SECTION 10 — DEDUCTION DECISION ACTION
# Whitelisted method called from frontend buttons
# ============================================================

@frappe.whitelist()
def record_deduction_decision(outpass_name: str, decision: str):
    """Record salary deduction decision"""
    if decision not in ("Deduct", "No Deduct"):
        frappe.throw(_("Decision must be 'Deduct' or 'No Deduct'"))

    doc = frappe.get_doc("Outpass Request", outpass_name)

    if doc.workflow_state != "Pending Deduction Decision":
        frappe.throw(_("This request is not awaiting a deduction decision."))

    for row in doc.outpass_intervals:
        if row.out_checkin and not row.in_checkin:
            frappe.throw(_("Cannot make deduction decision. All intervals must have return (IN) time."))

    user = frappe.session.user
    user_roles = frappe.get_roles(user)
    is_decision_role = "Outpass Deduction Authority" in user_roles
    is_selected_owner = doc.get("custom_deduction_owner") == user

    if not (is_decision_role or is_selected_owner):
        frappe.throw(_("You do not have permission to make the deduction decision."))

    flag = 1 if decision == "Deduct" else 0
    doc.db_set("custom_salary_deductible", flag, update_modified=False)
    doc.db_set("custom_deduction_decision_by", user, update_modified=False)
    doc.db_set("custom_deduction_decision_date", now_datetime(), update_modified=False)

    try:
        fresh = frappe.get_doc("Outpass Request", outpass_name)
        fresh.add_comment("Comment", f"Deduction decision by {user}: {decision}")
    except Exception:
        frappe.log_error(frappe.get_traceback(), "OutpassRequest.decision_comment")

    return {"status": "ok", "decision": decision, "by": user}


# ============================================================
# SECTION 11 — SALARY SLIP INTEGRATION
# Called from salaryslip hooks (kept here for reference,
# active version lives in clean_plus.services.salaryslip)
# ============================================================

def calculate_unofficial_outpass_hours(doc, method=None):
    """Calculate total unofficial outpass hours for salary deduction"""
    total_hours = frappe.db.sql("""
        SELECT COALESCE(SUM(total_duration), 0)
        FROM `tabOutpass Request`
        WHERE employee = %s
          AND docstatus = 1
          AND workflow_state = 'Completed'
          AND purpose_type = 'Unofficial'
          AND custom_salary_deductible = 1
          AND date BETWEEN %s AND %s
    """, (doc.employee, doc.start_date, doc.end_date))[0][0] or 0

    doc.custom_unofficial_outpass_hours = total_hours

    if total_hours > 0:
        requests = frappe.get_all(
            "Outpass Request",
            filters={
                "employee": doc.employee,
                "docstatus": 1,
                "workflow_state": "Completed",
                "purpose_type": "Unofficial",
                "custom_salary_deductible": 1,
                "date": ["between", [doc.start_date, doc.end_date]]
            },
            fields=["name", "date", "total_duration"]
        )
        breakdown = "\n".join([
            f"• {req.date}: {req.total_duration} hours ({req.name})"
            for req in requests
        ])
        frappe.msgprint(
            f"Unofficial Outpass Hours to Deduct: {total_hours} hours\n\nBreakdown:\n{breakdown}",
            title="Salary Deduction Info",
            indicator="blue"
        )
