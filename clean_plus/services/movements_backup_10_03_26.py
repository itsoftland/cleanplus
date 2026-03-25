import frappe
from frappe import _
from frappe.utils import now_datetime

@frappe.whitelist()
def get_employee_checkins(employee, date):
    """Fetch employee check-ins for a specific date"""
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


def validate(doc, method):
    """Validation before save"""
    
    # 1. Ensure check-ins are not already linked to another outpass
    for row in doc.outpass_intervals:
        for checkin_field in ['out_checkin', 'in_checkin']:
            checkin_id = row.get(checkin_field)
            if checkin_id:
                existing = frappe.db.get_value(
                    "Employee Checkin", checkin_id, "custom_linked_movement"
                )
                if existing and existing != doc.name:
                    frappe.throw(
                        _("Check-in {0} is already linked to {1}").format(checkin_id, existing)
                    )
    
    # 2. Check if all intervals have IN checkins before moving to deduction decision
    if doc.workflow_state == "Pending Deduction Decision":
        has_incomplete = False
        for row in doc.outpass_intervals:
            if row.out_checkin and not row.in_checkin:
                has_incomplete = True
                break
        
        if has_incomplete:
            frappe.throw(
                _("Cannot proceed to deduction decision. All outpass intervals must have return (IN) time.")
            )


def on_update(doc, method):
    """Triggered after save"""
    
    # When workflow moves to Approved and approver not stamped yet
    if doc.workflow_state == "Approved" and not doc.get("approver"):
        # Record approver and approval time
        doc.db_set('approver', frappe.session.user, update_modified=False)
        doc.db_set('custom_approval_date', now_datetime(), update_modified=False)

        # If Unofficial AND all IN checkins are present, notify deduction authorities
        if doc.get("purpose_type") == "Unofficial":
            # Check if all intervals have IN checkins
            all_complete = True
            for row in doc.outpass_intervals:
                if row.out_checkin and not row.in_checkin:
                    all_complete = False
                    break
            
            # Only move to deduction decision if all intervals are complete
            if all_complete:
                send_deduction_decision_notification(doc)
                if doc.workflow_state != "Pending Deduction Decision":
                    try:
                        from frappe.model.workflow import apply_workflow
                        apply_workflow(doc, "Pending Deduction Decision")
                    except Exception as e:
                        frappe.log_error(f"Workflow transition failed: {str(e)}")
            else:
                # Inform HR that IN times need to be added
                frappe.msgprint(
                    _("Outpass approved. Please add return (IN) times before proceeding to deduction decision."),
                    title=_("Action Required"),
                    indicator="orange"
                )


def on_update_after_submit(doc, method):
    """Handle updates after submission"""
    
    # When IN checkins are added to an approved unofficial outpass
    if doc.workflow_state == "Approved" and doc.get("purpose_type") == "Unofficial":
        # Check if all intervals now have IN checkins
        all_complete = True
        for row in doc.outpass_intervals:
            if row.out_checkin and not row.in_checkin:
                all_complete = False
                break
        
        # If complete, trigger workflow to Pending Deduction Decision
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


def on_submit(doc, method):
    """Link selected Employee Checkins to this Outpass Request"""
    for row in doc.outpass_intervals:
        if row.out_checkin:
            frappe.db.set_value("Employee Checkin", row.out_checkin, "custom_linked_movement", doc.name)
        if row.in_checkin:
            frappe.db.set_value("Employee Checkin", row.in_checkin, "custom_linked_movement", doc.name)

    frappe.msgprint(_("Outpass Request submitted successfully"))


def on_cancel(doc, method):
    """Unlink check-ins when cancelled"""
    for row in doc.outpass_intervals:
        if row.out_checkin:
            frappe.db.set_value("Employee Checkin", row.out_checkin, "custom_linked_movement", None)
        if row.in_checkin:
            frappe.db.set_value("Employee Checkin", row.in_checkin, "custom_linked_movement", None)


def send_approval_notification(doc):
    """(Optional) Send notification to all users with Outpass Approver role"""
    approvers = frappe.get_all(
        "Has Role",
        filters={"role": "Outpass Approver", "parenttype": "User"},
        fields=["parent"]
    )
    for approver in approvers:
        notification = frappe.get_doc({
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
        })
        notification.insert(ignore_permissions=True)

        frappe.publish_realtime(
            event="eval_js",
            message="frappe.show_alert({message: __('New Outpass Request pending approval'), indicator: 'orange'})",
            user=approver.parent
        )


def _get_employee_name(doc):
    """Get employee display name safely."""
    if hasattr(doc, "employee_name") and doc.employee_name:
        return doc.employee_name
    if doc.get("employee"):
        return frappe.db.get_value("Employee", doc.employee, "employee_name") or doc.employee
    return ""


def send_deduction_decision_notification(doc):
    """Send notification to deduction authorities (role-based)"""
    authorities = frappe.get_all(
        "Has Role",
        filters={"role": "Outpass Deduction Authority", "parenttype": "User"},
        fields=["parent"]
    )
    for authority in authorities:
        notification = frappe.get_doc({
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
        })
        notification.insert(ignore_permissions=True)

        frappe.publish_realtime(
            event="eval_js",
            message="frappe.show_alert({message: __('Deduction decision required for outpass'), indicator: 'blue'})",
            user=authority.parent
        )


# =========================
#  Explicit decision action
# =========================
@frappe.whitelist()
def record_deduction_decision(outpass_name: str, decision: str):
    """Record salary deduction decision"""
    if decision not in ("Deduct", "No Deduct"):
        frappe.throw(_("Decision must be 'Deduct' or 'No Deduct'"))

    doc = frappe.get_doc("Outpass Request", outpass_name)

    # Must be at the right workflow step
    if doc.workflow_state != "Pending Deduction Decision":
        frappe.throw(_("This request is not awaiting a deduction decision."))
    
    # Verify all intervals have IN checkins
    for row in doc.outpass_intervals:
        if row.out_checkin and not row.in_checkin:
            frappe.throw(_("Cannot make deduction decision. All intervals must have return (IN) time."))

    # Check role/owner permission
    user = frappe.session.user
    user_roles = frappe.get_roles(user)
    is_decision_role = "Outpass Deduction Authority" in user_roles
    is_selected_owner = doc.get("custom_deduction_owner") == user

    if not (is_decision_role or is_selected_owner):
        frappe.throw(_("You do not have permission to make the deduction decision."))

    # Set flag based on decision
    flag = 1 if decision == "Deduct" else 0
    doc.db_set("custom_salary_deductible", flag, update_modified=False)

    # Stamp who & when
    from frappe.utils import now_datetime
    doc.db_set("custom_deduction_decision_by", user, update_modified=False)
    doc.db_set("custom_deduction_decision_date", now_datetime(), update_modified=False)

    # Audit comment
    try:
        fresh = frappe.get_doc("Outpass Request", outpass_name)
        fresh.add_comment("Comment", f"Deduction decision by {user}: {decision}")
    except Exception:
        frappe.log_error(frappe.get_traceback(), "OutpassRequest.decision_comment")

    return {"status": "ok", "decision": decision, "by": user}


# Salary slip integration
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
        breakdown = "\n".join([f"• {req.date}: {req.total_duration} hours ({req.name})" for req in requests])

        frappe.msgprint(
            f"Unofficial Outpass Hours to Deduct: {total_hours} hours\n\nBreakdown:\n{breakdown}",
            title="Salary Deduction Info",
            indicator="blue"
        )
