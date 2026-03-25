import frappe
from datetime import datetime as dt, timedelta
import json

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
def fetch_employee_shift_details(employee):
    """
    Fetch complete shift details including start_time and end_time
    Returns: dict with shift_type, start_time_seconds, end_time_seconds, daily_shift_seconds
    """
    shift_type = frappe.db.get_value(
        doctype="Employee",
        filters={"name": employee},
        fieldname="default_shift"
    )
    
    if not shift_type:
        # Return default 9 hour shift (9 AM to 6 PM)
        return {
            "shift_type": None,
            "start_time_seconds": 32400,  # 9 AM in seconds
            "end_time_seconds": 64800,    # 6 PM in seconds
            "daily_shift_seconds": 32400
        }
    
    shift_data = frappe.db.get_value(
        doctype="Shift Type",
        filters={"name": shift_type},
        fieldname=["start_time", "end_time", "custom_daily_working_hours"],
        as_dict=True
    )
    
    if not shift_data:
        return {
            "shift_type": shift_type,
            "start_time_seconds": 32400,  # 9 AM in seconds
            "end_time_seconds": 64800,    # 6 PM in seconds
            "daily_shift_seconds": 32400
        }
    
    # Convert timedelta to seconds from midnight
    # start_time and end_time are stored as timedelta in Shift Type
    start_time = shift_data.get("start_time")
    end_time = shift_data.get("end_time")
    
    if isinstance(start_time, timedelta):
        start_time_seconds = start_time.total_seconds()
    elif hasattr(start_time, 'hour'):
        # If it's a time object
        start_time_seconds = (start_time.hour * 3600) + (start_time.minute * 60) + start_time.second
    else:
        start_time_seconds = 32400  # Default 9 AM
    
    if isinstance(end_time, timedelta):
        end_time_seconds = end_time.total_seconds()
    elif hasattr(end_time, 'hour'):
        # If it's a time object
        end_time_seconds = (end_time.hour * 3600) + (end_time.minute * 60) + end_time.second
    else:
        end_time_seconds = 64800  # Default 6 PM
    
    return {
        "shift_type": shift_type,
        "start_time_seconds": start_time_seconds,
        "end_time_seconds": end_time_seconds,
        "daily_shift_seconds": shift_data.get("custom_daily_working_hours") or 32400
    }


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
        fields=["name", "date", "total_overtime"]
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


def check_employee_in_filter(employee, filter_type, filter_values, slip):
    """
    Check if employee is in the overtime filter list
    Returns True if employee should use simple calculation (day-based only)
    Returns False if employee should use split calculation (day-based + hourly)
    """
    if filter_type == "Employee":
        check_value = employee
    elif filter_type == "Department":
        check_value = slip.department
    elif filter_type == "Designation":
        check_value = slip.designation
    else:
        return False
    
    return check_value in filter_values


def split_time_by_shift(overtime_sessions, shift_start_sec, shift_end_sec):
    """
    Split overtime sessions into within-shift and outside-shift time
    
    Args:
        overtime_sessions: List of session records with time and log_type
        shift_start_sec: Shift start time in seconds from midnight
        shift_end_sec: Shift end time in seconds from midnight
    
    Returns:
        tuple: (within_shift_seconds, outside_shift_seconds)
    """
    within_shift_total = 0
    outside_shift_total = 0
    
    # Process sessions in IN/OUT pairs
    for i in range(0, len(overtime_sessions), 2):
        if i + 1 >= len(overtime_sessions):
            break  # Incomplete pair, skip
        
        in_session = overtime_sessions[i]
        out_session = overtime_sessions[i + 1]
        
        # Validate it's actually an IN/OUT pair
        if in_session.log_type != "IN" or out_session.log_type != "OUT":
            continue
        
        # Get seconds from midnight
        in_sec = in_session.time.total_seconds()
        out_sec = out_session.time.total_seconds()
        
        # Calculate overlap with shift window
        overlap_start = max(in_sec, shift_start_sec)
        overlap_end = min(out_sec, shift_end_sec)
        
        if overlap_start < overlap_end:
            within = overlap_end - overlap_start
        else:
            within = 0
        
        # Calculate session total duration
        session_duration = out_sec - in_sec
        
        # Outside shift = total session - within shift
        outside = session_duration - within
        
        within_shift_total += within
        outside_shift_total += outside
    
    return within_shift_total, outside_shift_total


def fetch_total_overtime(slip, method=None):
    """
    Main function to calculate overtime for salary slip
    Handles both simple day-based and split (day + hourly) calculations
    """
    if not slip.employee or not slip.start_date or not slip.end_date:
        return
    
    employee = slip.employee
    start = slip.start_date
    end = slip.end_date
    
    # SECTION 1: Configuration & Setup
    # Get holiday OT pay mode from Payroll Settings
    holiday_ot_mode = frappe.db.get_single_value("Payroll Settings", "holiday_ot_pay")
    
    # Default to Hourly if not set
    if not holiday_ot_mode:
        holiday_ot_mode = "Hourly"
    
    # HOURLY MODE: Process all overtime the same way (legacy behavior)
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
        return
    
    # DAY BASED MODE: Get filter configuration
    overtime_filter_type = frappe.db.get_single_value("Payroll Settings", "overtime_filter_type")
    overtime_filter_values_str = frappe.db.get_single_value("Payroll Settings", "overtime_filter_values")
    
    # Parse filter values
    try:
        overtime_filter_values = json.loads(overtime_filter_values_str) if overtime_filter_values_str else []
    except (json.JSONDecodeError, TypeError):
        overtime_filter_values = []
    
    # Determine if employee uses simple or split calculation
    is_simple_calc = check_employee_in_filter(employee, overtime_filter_type, overtime_filter_values, slip)
    
    # SECTION 2: Data Collection
    # Separate overtime by day type
    holiday_ots, regular_ots = separate_overtime_by_type(employee, start, end)
    
    # SECTION 3: Process Regular Day Overtime (same for both groups)
    regular_day_seconds = 0
    for entry in regular_ots:
        if not entry["total_overtime"] or entry["total_overtime"] == "00:00:00":
            continue
        
        try:
            h, m, s = map(int, entry["total_overtime"].split(":"))
            regular_day_seconds += h * 3600 + m * 60 + s
        except (ValueError, AttributeError):
            continue
    
    # SECTION 4: Process Holiday Overtime
    if is_simple_calc:
        # SECTION 4a: Simple Calculation Path
        # Employee is in filter list - use day-based only for holidays
        daily_shift_seconds = fetch_employee_shift_seconds(employee, start, end)
        half_shift_seconds = daily_shift_seconds / 2
        
        ot_day_count = 0
        
        for data in holiday_ots:
            # FIX: also guard against "0" and "0.0" string values from db
            if not data["total_overtime"] or data["total_overtime"] in ("00:00:00", "0", "0.0"):
                continue
            
            try:
                ot_duration_hldy = dt.strptime(data["total_overtime"], "%H:%M:%S").time()
                ot_seconds = (ot_duration_hldy.hour * 3600) + (ot_duration_hldy.minute * 60) + ot_duration_hldy.second
                
                if ot_seconds <= half_shift_seconds:
                    ot_day_count += 0.5
                else:
                    ot_day_count += 1.0
                    
            except Exception as e:
                frappe.log_error(
                    title="Error in holiday OT calculation",
                    message=f"Error processing {data.get('date')}: {e}"
                )
                continue
        
        # SECTION 5: Final Calculations
        # Only regular day overtime counts as hourly
        total_hourly_seconds = regular_day_seconds
        
    else:
        # SECTION 4b: Split Calculation Path
        # Employee is NOT in filter list - use day-based + hourly split for holidays
        
        # Get employee shift details
        shift_details = fetch_employee_shift_details(employee)
        daily_shift_seconds = shift_details["daily_shift_seconds"]
        half_shift_seconds = daily_shift_seconds / 2
        
        # Get shift times in seconds from midnight (already converted in fetch function)
        shift_start_sec = shift_details["start_time_seconds"]
        shift_end_sec = shift_details["end_time_seconds"]
        
        ot_day_count = 0
        holiday_outside_shift_seconds = 0
        total_within_shift_seconds = 0
        total_outside_shift_seconds_raw = 0
        total_adjustment_seconds = 0

        for data in holiday_ots:
            # FIX: also guard against "0" and "0.0" string values from db
            if not data["total_overtime"] or data["total_overtime"] in ("00:00:00", "0", "0.0"):
                continue

            try:
                # Fetch full overtime checkin document to get sessions
                ot_doc = frappe.get_doc("Overtime Checkin", data["name"])

                if not ot_doc.overtime_sessions or len(ot_doc.overtime_sessions) == 0:
                    continue

                # Split time by shift
                within_shift_sec, outside_shift_sec = split_time_by_shift(
                    ot_doc.overtime_sessions,
                    shift_start_sec,
                    shift_end_sec
                )

                # Apply day threshold to within-shift time only
                if within_shift_sec <= half_shift_seconds:
                    ot_day_count += 0.5
                else:
                    ot_day_count += 1.0

                # Track raw within/outside for debug fields
                total_within_shift_seconds += within_shift_sec
                total_outside_shift_seconds_raw += outside_shift_sec

                # Calculate adjustment from manual edits to total_overtime
                adjustment = 0
                if ot_doc.original_total_overtime and ot_doc.original_total_overtime not in ("00:00:00", "0", "0.0"):
                    try:
                        h, m, s = map(int, ot_doc.total_overtime.split(":"))
                        total_ot_sec = h * 3600 + m * 60 + s
                        h, m, s = map(int, ot_doc.original_total_overtime.split(":"))
                        orig_ot_sec = h * 3600 + m * 60 + s
                        adjustment = total_ot_sec - orig_ot_sec
                    except (ValueError, AttributeError):
                        adjustment = 0

                total_adjustment_seconds += adjustment

                # Accumulate outside-shift time + adjustment for hourly calculation
                holiday_outside_shift_seconds += outside_shift_sec + adjustment

            except Exception as e:
                frappe.log_error(
                    title="Error in split holiday OT calculation",
                    message=f"Error processing {data.get('date')}: {e}"
                )
                continue

        # SECTION 5: Final Calculations
        # Regular day + holiday outside-shift time (with adjustment) counts as hourly
        total_hourly_seconds = max(0, regular_day_seconds + holiday_outside_shift_seconds)
    
    # Convert to formatted time and float hours
    total_hours = int(total_hourly_seconds // 3600)
    total_minutes = int((total_hourly_seconds % 3600) // 60)
    total_secs = int(total_hourly_seconds % 60)
    formatted_time_str = f"{total_hours:02}:{total_minutes:02}:{total_secs:02}"
    float_hours = total_hourly_seconds / 3600
    
    # SECTION 6: Update Salary Slip Fields
    slip.payable_overtime_days = ot_day_count
    slip.custom_total_overtime_worked = formatted_time_str
    slip.custom_total_overtime_in_hours = float_hours

    # Debug fields
    slip.custom_regular_day_ot_hours = regular_day_seconds / 3600

    # Debug fields — only populated in PATH B (split calc)
    if not is_simple_calc:
        slip.custom_holiday_within_shift_hours = total_within_shift_seconds / 3600
        slip.custom_holiday_outside_shift_hours = total_outside_shift_seconds_raw / 3600
        slip.custom_ot_adjustment_hours = total_adjustment_seconds / 3600


# def calculate_unofficial_outpass_hours(doc, method=None):
#     total_hours = frappe.db.sql("""
#         SELECT SUM(total_duration)
#         FROM `tabOutpass Request`
#         WHERE employee = %s
#           AND docstatus = 1
#           AND `request_status` = 'Approved'
#           AND purpose_type = 'Unofficial'
#           AND `date` BETWEEN %s AND %s
#     """, (doc.employee, doc.start_date, doc.end_date))[0][0] or 0

#     doc.custom_unofficial_outpass_hours = total_hours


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


@frappe.whitelist(allow_guest=True)
def get_paid_leaves(employee, start, end):
    leaves = frappe.get_all(
        doctype="Leave Application",
        fields=["total_leave_days"],
        filters=[
            ["from_date", ">=", start],
            ["to_date", "<", end],
            ["employee", "=", employee],
            ["status", "=", "Approved"],
            ["leave_type", "not in", ["LOP", "Leave Without Pay"]]
        ]
    )
    total_paid_leaves = 0
    for leave in leaves:
        total_paid_leaves += leave['total_leave_days']
    return total_paid_leaves


@frappe.whitelist(allow_guest=True)
def get_holidays_in_period(employee, start, end):
    holiday_list_name = frappe.db.get_value(
        doctype="Employee",
        filters={"name": employee},
        fieldname="holiday_list"
    )
    if not holiday_list_name:
        return 0
    holiday_days = frappe.db.get_all(
        doctype="Holiday",
        fields=["holiday_date"],
        filters={
            "parent": holiday_list_name,
            "holiday_date": ["between", [start, end]]
        }
    )
    return len(holiday_days)


@frappe.whitelist(allow_guest=True)
def find_overtime_holidays(employee, start, end):
    holiday_list_name = frappe.db.get_value(
        doctype="Employee",
        filters={"name": employee},
        fieldname="holiday_list"
    )
    if not holiday_list_name:
        return 0
    holiday_days = frappe.db.get_all(
        doctype="Holiday",
        filters={
            "parent": holiday_list_name,
            "holiday_date": ["between", [start, end]]
        },
        pluck="holiday_date"
    )
    
    ot_dates = frappe.db.get_all(
        "Overtime Checkin",
        filters={
            "employee": employee,
            "date": ["between", [start, end]]
        },
        pluck="date"
    )

    holiday_work_day = 0
    for date in ot_dates:
        if date in holiday_days:
            holiday_work_day += 1

    return holiday_work_day
