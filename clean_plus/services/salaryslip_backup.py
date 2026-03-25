import frappe

def fetch_total_overtime(slip, method=None):
    if not slip.employee or not slip.start_date or not slip.end_date:
        return

    overtime_entries = frappe.get_all(
        "Overtime Checkin",
        filters={
            "employee": slip.employee,
            "date": ["between", [slip.start_date, slip.end_date]]
        },
        fields=["total_overtime"]
    )

    total_seconds = 0
    for entry in overtime_entries:
        if entry.total_overtime:
            try:
                h, m, s = map(int, entry.total_overtime.split(":"))
                total_seconds += h * 3600 + m * 60 + s
            except ValueError:
                continue

    total_hours = total_seconds // 3600
    total_minutes = (total_seconds % 3600) // 60
    total_secs = total_seconds % 60

    time_str = f"{total_hours:02}:{total_minutes:02}:{total_secs:02}"
    float_hours = total_seconds / 3600  # <-- Corrected

    slip.custom_total_overtime_worked = time_str
    slip.custom_total_overtime_in_hours = float_hours

    # # Refresh the earnings child table
    # frappe.publish_realtime(
    #     event="refresh_field",
    #     message={
    #         "doctype": slip.doctype,
    #         "docname": slip.name,
    #         "field": "earnings"
    #     },
    #     user=frappe.session.user
    # )

def calculate_unofficial_outpass_hours(doc, method=None):
    total_hours = frappe.db.sql("""
        SELECT SUM(total_duration)
        FROM `tabOutpass Request`
        WHERE employee = %s
          AND docstatus = 1
          AND `request_status` = 'Approved'
          AND purpose_type = 'Unofficial'
          AND `date` BETWEEN %s AND %s
    """, (doc.employee, doc.start_date, doc.end_date))[0][0] or 0

    doc.custom_unofficial_outpass_hours = total_hours


@frappe.whitelist(allow_guest=True)
def get_paid_leaves(employee, start, end):
    leaves=frappe.get_all(doctype="Leave Application",
        fields=["total_leave_days"],
        filters=[["from_date",">=",start],["to_date","<",end],["employee","=",employee],["status","=","Approved"],["leave_type","not in",["LOP","Leave Without Pay"]]])
    total_paid_leaves=0
    for leave in leaves:
        total_paid_leaves += leave['total_leave_days']
    return total_paid_leaves


@frappe.whitelist(allow_guest=True)
def get_holidays_in_period(employee,start,end):
    holiday_list_name=frappe.db.get_value(doctype="Employee",filters={"name":employee},fieldname="holiday_list")
    if not holiday_list_name:
        return 0
    holiday_days=frappe.db.get_all(doctype="Holiday",
                fields=["holiday_date"],
                filters={
                    "parent": holiday_list_name,
                    "holiday_date": ["between", [start, end]]})
    return len(holiday_days)


@frappe.whitelist(allow_guest=True)
def find_overtime_holidays(employee,start,end):
    holiday_list_name=frappe.db.get_value(doctype="Employee",filters={"name":employee},fieldname="holiday_list")
    if not holiday_list_name:
        return 0
    holiday_days=frappe.db.get_all(doctype="Holiday",
                filters={"parent": holiday_list_name,"holiday_date": ["between", [start, end]]},
                pluck="holiday_date")
    
    ot_dates=frappe.db.get_all("Overtime Checkin",filters={"employee":employee,"date":["between",[start,end]]},pluck="date")

    holiday_work_day=0
    for date in ot_dates:
        if date in holiday_days:
            holiday_work_day+=1

    return holiday_work_day
