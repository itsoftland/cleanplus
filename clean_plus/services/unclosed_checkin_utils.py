import frappe
from datetime import date, timedelta, datetime


# ─────────────────────────────────────────────
# SECTION 1: Fetch configured users to notify
# ─────────────────────────────────────────────

def get_users_to_notify():
    settings = frappe.get_single("Unclosed Checkin Alert Settings")
    return [row.user for row in settings.notify_users if row.user]


# ─────────────────────────────────────────────
# SECTION 2: Query unclosed Employee Checkins
# ─────────────────────────────────────────────

def get_unclosed_employee_checkins():
    yesterday = date.today() - timedelta(days=1)
    yesterday_start = f"{yesterday} 00:00:00"
    yesterday_end = f"{yesterday} 23:59:59"

    checkins = frappe.db.get_all(
        "Employee Checkin",
        filters=[
            ["time", ">=", yesterday_start],
            ["time", "<=", yesterday_end]
        ],
        fields=["employee", "employee_name", "time", "log_type"],
        order_by="employee asc, time asc"
    )

    employee_last = {}
    for c in checkins:
        employee_last[c["employee"]] = c

    return [
        {"employee": v["employee"], "employee_name": v["employee_name"]}
        for v in employee_last.values()
        if v["log_type"] == "IN"
    ]


# ─────────────────────────────────────────────
# SECTION 3: Query unclosed Overtime Checkins
# ─────────────────────────────────────────────

def get_unclosed_overtime_checkins():
    yesterday = date.today() - timedelta(days=1)

    ot_docs = frappe.db.get_all(
        "Overtime Checkin",
        filters={"date": yesterday},
        fields=["name", "employee", "employee_name"]
    )

    unclosed = []
    for doc in ot_docs:
        sessions = frappe.db.get_all(
            "Overtime Sessions",
            filters={"parent": doc["name"]},
            fields=["idx", "log_type"],
            order_by="idx asc"
        )

        if not sessions:
            continue

        if sessions[-1]["log_type"] == "IN":
            unclosed.append({
                "employee": doc["employee"],
                "employee_name": doc["employee_name"],
                "ot_doc": doc["name"]
            })

    return unclosed


# ─────────────────────────────────────────────
# SECTION 4: Build notification message body
# ─────────────────────────────────────────────

def build_message(count, doc_label, employee_names, yesterday, list_url):
    """
    Builds the HTML message body.
    Button styled to match Frappe's default muted/secondary button appearance.
    """
    names_html = "".join(f"<li>{name}</li>" for name in employee_names)

    return f"""
        <p>
            <b>{count} employee(s)</b> have an open (IN without OUT)
            {doc_label} record for <b>{yesterday}</b>.
        </p>
        <ul>{names_html}</ul>
        <br>
        <a href="{list_url}" style="display: inline-block; padding: 6px 12px; background-color: #f4f5f6; color: #36414c; text-decoration: none; border-radius: 4px; border: 1px solid #d1d8dd; font-size: 13px; font-weight: 500;">
            Open {doc_label} List
        </a>
    """


# ─────────────────────────────────────────────
# SECTION 5: Create Frappe system notifications
# ─────────────────────────────────────────────

def send_notification(user, subject, message):
    """
    Creates a Frappe Notification Log (bell icon) for a specific user.
    document_type not set — prevents Frappe from adding its own
    'Open Reference Document' button or routing to a specific doc on click.
    """
    notification = frappe.get_doc({
        "doctype": "Notification Log",
        "subject": subject,
        "email_content": message,
        "for_user": user,
        "type": "Alert",
        "from_user": "Administrator"
    })
    notification.insert(ignore_permissions=True)


# ─────────────────────────────────────────────
# SECTION 6: Send alerts to a given user list
# ─────────────────────────────────────────────

def _send_alerts_for_users(users):
    if not users:
        return

    yesterday = str(date.today() - timedelta(days=1))

    # ── Employee Checkin Alerts ──
    unclosed_ec = get_unclosed_employee_checkins()
    if unclosed_ec:
        emp_names = [f"{e['employee_name']} ({e['employee']})" for e in unclosed_ec]
        subject = f"⚠️ {len(unclosed_ec)} Employee(s) have unclosed checkins for {yesterday}"
        message = build_message(
            count=len(unclosed_ec),
            doc_label="Employee Checkin",
            employee_names=emp_names,
            yesterday=yesterday,
            list_url="/app/employee-checkin"
        )
        for user in users:
            send_notification(user, subject, message)

    # ── Overtime Checkin Alerts ──
    unclosed_ot = get_unclosed_overtime_checkins()
    if unclosed_ot:
        ot_emp_names = [f"{e['employee_name']} ({e['employee']})" for e in unclosed_ot]
        subject = f"⚠️ {len(unclosed_ot)} Employee(s) have unclosed overtime checkins for {yesterday}"
        message = build_message(
            count=len(unclosed_ot),
            doc_label="Overtime Checkin",
            employee_names=ot_emp_names,
            yesterday=yesterday,
            list_url="/app/overtime-checkin"
        )
        for user in users:
            send_notification(user, subject, message)


# ─────────────────────────────────────────────
# SECTION 7: Hook entry points
# ─────────────────────────────────────────────

def on_login_alert():
    """
    Called on every user login via on_session_creation hook in hooks.py.
    Only sends alert if the logged-in user is in the configured notify list.
    """
    current_user = frappe.session.user
    users_to_notify = get_users_to_notify()

    if current_user not in users_to_notify:
        return

    _send_alerts_for_users([current_user])


def scheduled_alert_check():
    """
    Called every minute by Frappe scheduler (registered under 'all' in hooks.py).
    Only fires when current time matches the configured alert_time in settings.
    """
    settings = frappe.get_single("Unclosed Checkin Alert Settings")
    if not settings.alert_time:
        return

    now = datetime.now().strftime("%H:%M")
    configured = str(settings.alert_time)[:5]

    if now != configured:
        return

    users = get_users_to_notify()
    _send_alerts_for_users(users)
