import frappe
from datetime import datetime as dt

@frappe.whitelist(allow_guest=True)
def fetch_employee_shift_seconds(employee, start, end):
    shift_type = frappe.db.get_value(
        doctype="Employee",
        filters={"name": employee},
        fieldname="default_shift"
    )
    # 9 hours in seconds as company standard
    if not shift_type:
        return 32400
    
    daily_shift_seconds = frappe.db.get_value(
        doctype="Shift Type",
        filters={"name": shift_type},
        fieldname="custom_daily_working_hours"
    )
    # 9 hours in seconds as company standard
    if not daily_shift_seconds:
        return 32400
    
    return daily_shift_seconds


@frappe.whitelist(allow_guest=True)
def fetch_holiday_dates(employee, start, end):
    holiday_list_name = frappe.db.get_value(
        doctype="Employee",
        filters={"name": employee},
        fieldname="holiday_list"
    )
    if not holiday_list_name:
        return []
    
    holiday_days = frappe.db.get_all(
        doctype="Holiday",
        filters={
            "parent": holiday_list_name,
            "holiday_date": ["between", [start, end]]
        },
        pluck="holiday_date"
    )
    return holiday_days


@frappe.whitelist(allow_guest=True)
def separate_overtime_by_type(employee, start, end):
    holiday_days = fetch_holiday_dates(employee, start, end)
    
    ot_data = frappe.db.get_all(
        "Overtime Checkin",
        filters={
            "employee": employee,
            "date": ["between", [start, end]]
        },
        fields=["date", "total_overtime"]
    )
    
    holiday_ots = []
    regular_ots = []
    
    for ot_day in ot_data:
        # indicates if holiday or sunday
        is_special_day = (ot_day["date"] in holiday_days) or (ot_day["date"].weekday() == 6)
        
        if is_special_day:
            holiday_ots.append(ot_day)
        else:
            regular_ots.append(ot_day)
    
    return holiday_ots, regular_ots


def fetch_total_overtime(slip, method=None):
    if not slip.employee or not slip.start_date or not slip.end_date:
        return
    
    employee = slip.employee
    start = slip.start_date
    end = slip.end_date
    
    # Get holiday OT pay mode from Payroll Settings
    holiday_ot_mode = frappe.db.get_single_value("Payroll Settings", "holiday_ot_pay")
    
    # Default to Hourly if not set
    if not holiday_ot_mode:
        holiday_ot_mode = "Hourly"
    
    # HOURLY MODE: Process all overtime the same way
    if holiday_ot_mode == "Hourly":
        overtime_entries = frappe.get_all(
            "Overtime Checkin",
            filters={
                "employee": employee,
                "date": ["between", [start, end]]
            },
            fields=["total_overtime"]
        )
        
        total_seconds = 0
        for entry in overtime_entries:
            if not entry.get("total_overtime") or entry["total_overtime"] == "00:00:00":
                continue
            
            try:
                h, m, s = map(int, entry["total_overtime"].split(":"))
                total_seconds += h * 3600 + m * 60 + s
            except (ValueError, AttributeError):
                continue
        
        total_hours = total_seconds // 3600
        total_minutes = (total_seconds % 3600) // 60
        total_secs = total_seconds % 60
        formatted_time_str = f"{total_hours:02}:{total_minutes:02}:{total_secs:02}"
        float_hours = total_seconds / 3600
        
        slip.payable_overtime_days = 0
        slip.custom_total_overtime_worked = formatted_time_str
        slip.custom_total_overtime_in_hours = float_hours
    
    # DAY BASED MODE: Separate regular and holiday overtime
    else:
        holiday_ots, regular_ots = separate_overtime_by_type(employee, start, end)
        
        # Regular day overtime calculation
        total_seconds = 0
        for entry in regular_ots:
            if not entry["total_overtime"] or entry["total_overtime"] == "00:00:00":
                continue
            
            ot_duration = entry["total_overtime"]
            try:
                h, m, s = map(int, ot_duration.split(":"))
                total_seconds += h * 3600 + m * 60 + s
            except (ValueError, AttributeError):
                continue
        
        total_hours = total_seconds // 3600
        total_minutes = (total_seconds % 3600) // 60
        total_secs = total_seconds % 60
        formatted_time_str = f"{total_hours:02}:{total_minutes:02}:{total_secs:02}"
        float_hours = total_seconds / 3600
        
        # Holiday/Sunday overtime calculation
        daily_shift_seconds = fetch_employee_shift_seconds(employee, start, end)
        half_shift_seconds = daily_shift_seconds / 2
        
        ot_day_count = 0
        
        for data in holiday_ots:
            if not data["total_overtime"] or data["total_overtime"] == "00:00:00":
                continue
            
            try:
                ot_duration_hldy = dt.strptime(data["total_overtime"], "%H:%M:%S").time()
                ot_seconds = (ot_duration_hldy.hour * 3600) + (ot_duration_hldy.minute * 60) + ot_duration_hldy.second
                
                if ot_seconds > half_shift_seconds:
                    ot_day_count += 1
                else:
                    ot_day_count += 0.5
                    
            except Exception as e:
                frappe.log_error(
                    title="Error in holiday OT calculation",
                    message=f"Error processing {data.get('date')}: {e}"
                )
                continue
        
        # Update salary slip fields
        slip.payable_overtime_days = ot_day_count
        slip.custom_total_overtime_worked = formatted_time_str
        slip.custom_total_overtime_in_hours = float_hours
        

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
