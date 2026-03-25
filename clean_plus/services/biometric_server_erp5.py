import frappe
from frappe.utils import get_datetime, getdate, time_diff_in_seconds
from frappe import _
from frappe.model.naming import make_autoname
from datetime import datetime, timedelta, time
import pytz


@frappe.whitelist(allow_guest=True)
def add_checkin(punchingcode, employee_name, time, device_id):
    """
    Main API function that routes attendance logs to appropriate tables
    based on device mapping configuration
    """
    try:
        # Step 1: Get employee by biometric ID
        employee = frappe.db.get_value(
            "Employee",
            {"attendance_device_id": punchingcode},
            ["name", "employee_name"]
        )

        if not employee:
            frappe.throw(_("No Employee found for Biometric ID: {0}").format(punchingcode))

        employee_id, full_name = employee
        checkin_time = datetime.strptime(time, "%d-%m-%Y %H:%M:%S")
        checkin_date = checkin_time.date() 

        # Step 2: Get device mapping to determine target table
        device_mapping = get_device_mapping(device_id)
        
        if not device_mapping:
            # Default to Employee Checkin if no mapping found
            return handle_employee_checkin(employee_id, full_name, checkin_time, checkin_date, device_id, None)
        
        target_table = device_mapping.get('database_table')
        location = device_mapping.get('location')

        # Step 3: Clean target table name (remove backticks) and route to appropriate handler
        clean_target_table = target_table.strip('`').strip()
        
        if clean_target_table == 'tabEmployee Checkin':
            return handle_employee_checkin(employee_id, full_name, checkin_time, checkin_date, device_id, location)
        elif clean_target_table == 'tabOvertime Checkin':
            return handle_overtime_checkin(employee_id, full_name, checkin_time, checkin_date, device_id, location)
        elif clean_target_table == 'tabSecurity Gate Checkin':
            return handle_security_checkin(employee_id, full_name, checkin_time, checkin_date, device_id, location)
        else:
            frappe.throw(_("Invalid database table configuration: {0}. Cleaned value: {1}").format(target_table, clean_target_table))

    except Exception as e:
        frappe.log_error(f"Error in add_checkin: {str(e)}", "Biometric API Error")
        frappe.throw(_("Error processing checkin: {0}").format(str(e)))


def get_device_mapping(device_id):
    """
    Get device mapping configuration from Biometric Device Mapping doctype
    """
    try:
        device_doc = frappe.get_single("Biometric Device Mapping")
        
        # Search in the child table for matching serial number
        for row in device_doc.table_sgvh:
            if row.serial_number == device_id:
                return {
                    'database_table': row.database_table,
                    'location': row.location
                }
        return None
        
    except Exception as e:
        frappe.log_error(f"Error fetching device mapping: {str(e)}", "Device Mapping Error")
        return None


def handle_employee_checkin(employee_id, full_name, checkin_time, checkin_date, device_id, location):
    """
    Handle traditional Employee Checkin - creates new row for each punch
    """
    # Determine log_type by checking last entry for the day
    log_type = "IN"
    last_log_type = frappe.db.sql(
        """
        SELECT log_type FROM `tabEmployee Checkin`
        WHERE employee = %s AND DATE(time) = %s
        ORDER BY time DESC LIMIT 1
        """,
        (employee_id, checkin_date),
        as_dict=False
    )

    if last_log_type:
        log_type = "OUT" if last_log_type[0][0] == "IN" else "IN"

    # Create new checkin document using get_doc
    checkin_doc = frappe.get_doc({
        "doctype": "Employee Checkin",
        "employee": employee_id,
        "employee_name": full_name,
        "time": checkin_time,
        "device_id": device_id,
        "log_type": log_type,
        "custom_device_location": location
    })
    
    checkin_doc.insert(ignore_permissions=True)

    return {
        "status": "success",
        "name": checkin_doc.name,
        "log_type": log_type,
        "checkin_time": checkin_time,
        "table": "Employee Checkin"
    }


def handle_overtime_checkin(employee_id, full_name, checkin_time, checkin_date, device_id, location):
    """
    Handle Overtime Checkin - one row per day with child table for sessions
    """
    # Check if record exists for today
    existing_record = frappe.db.get_value(
        "Overtime Checkin",
        {"employee": employee_id, "date": checkin_date},
        ["name", "total_overtime"]
    )

    if existing_record:
        # Update existing record
        return update_overtime_session(existing_record[0], employee_id, checkin_time, checkin_date)
    else:
        # Create new record for today
        return create_new_overtime_record(employee_id, full_name, checkin_time, checkin_date, device_id, location)


def handle_security_checkin(employee_id, full_name, checkin_time, checkin_date, device_id, location):
    """
    Handle Security Gate Checkin - one row per day with child table for sessions
    """
    # Check if record exists for today
    existing_record = frappe.db.get_value(
        "Security Gate Checkin",
        {"employee": employee_id, "date": checkin_date},
        ["name", "total_session_time"]
    )

    if existing_record:
        # Update existing record
        return update_security_session(existing_record[0], employee_id, checkin_time, checkin_date)
    else:
        # Create new record for today
        return create_new_security_record(employee_id, full_name, checkin_time, checkin_date, device_id, location)


def create_new_overtime_record(employee_id, full_name, checkin_time, checkin_date, device_id, location):
    """
    Create new Overtime Checkin record for the day
    """
    log_type = "IN"  # First entry is always IN
    
    # Create parent document with child table in single get_doc call
    overtime_doc = frappe.get_doc({
        "doctype": "Overtime Checkin",
        "employee": employee_id,
        "employee_name": full_name,
        "date": checkin_date,
        "total_overtime": 0,
        "device_id": device_id,
        "overtime_sessions": [  # Child table as a list
            {
                "time": checkin_time.time(),
                "log_type": log_type
            }
        ]
    })
    
    overtime_doc.insert(ignore_permissions=True)

    return {
        "status": "success",
        "name": overtime_doc.name,
        "log_type": log_type,
        "checkin_time": checkin_time,
        "table": "Overtime Checkin"
    }


def create_new_security_record(employee_id, full_name, checkin_time, checkin_date, device_id, location):
    """
    Create new Security Gate Checkin record for the day
    """
    log_type = "IN"  # First entry is always IN
    
    # Create parent document with child table in single get_doc call
    security_doc = frappe.get_doc({
        "doctype": "Security Gate Checkin",
        "employee": employee_id,
        "employee_name": full_name,
        "date": checkin_date,
        "total_session_time": 0,
        "device_id": device_id,
        "security_gate_sessions": [  # Child table as a list
            {
                "time": checkin_time.time(),
                "log_type": log_type
            }
        ]
    })
    
    security_doc.insert(ignore_permissions=True)

    return {
        "status": "success",
        "name": security_doc.name,
        "log_type": log_type,
        "checkin_time": checkin_time,
        "table": "Security Gate Checkin"
    }


def update_overtime_session(record_name, employee_id, checkin_time, checkin_date):
    """
    Add new session to existing overtime record
    """
    # Load the existing parent document with all child records
    doc = frappe.get_doc("Overtime Checkin", record_name)
    
    # Get last session to determine log_type
    log_type = "IN"  # Default
    last_in_time = None
    
    if doc.overtime_sessions:
        last_session = doc.overtime_sessions[-1]
        log_type = "OUT" if last_session.log_type == "IN" else "IN"
        # Store last session time for calculation if this is an OUT
        if log_type == "OUT":
            last_in_time = last_session.time
    
    # Append new session to child table
    doc.append("overtime_sessions", {
        "time": checkin_time.time(),
        "log_type": log_type
    })
    
    # Save the document (Frappe auto-handles idx, child name, etc.)
    doc.save(ignore_permissions=True)
    
    # Get the newly created child record
    new_child = doc.overtime_sessions[-1]
    
    # Calculate and update total overtime if this is an OUT
    if log_type == "OUT" and last_in_time:
        calculate_and_update_overtime_total(
            record_name, 
            last_in_time, 
            checkin_time.time(), 
            new_child.name
        )

    return {
        "status": "success",
        "name": record_name,
        "log_type": log_type,
        "checkin_time": checkin_time,
        "table": "Overtime Checkin"
    }


def update_security_session(record_name, employee_id, checkin_time, checkin_date):
    """
    Add new session to existing security record
    """
    # Load the existing parent document with all child records
    doc = frappe.get_doc("Security Gate Checkin", record_name)
    
    # Get last session to determine log_type
    log_type = "IN"  # Default
    last_in_time = None
    
    if doc.security_gate_sessions:
        last_session = doc.security_gate_sessions[-1]
        log_type = "OUT" if last_session.log_type == "IN" else "IN"
        # Store last session time for calculation if this is an OUT
        if log_type == "OUT":
            last_in_time = last_session.time
    
    # Append new session to child table
    doc.append("security_gate_sessions", {
        "time": checkin_time.time(),
        "log_type": log_type
    })
    
    # Save the document (Frappe auto-handles idx, child name, etc.)
    doc.save(ignore_permissions=True)
    
    # Get the newly created child record
    new_child = doc.security_gate_sessions[-1]
    
    # Calculate and update total session time if this is an OUT
    if log_type == "OUT" and last_in_time:
        calculate_and_update_security_total(
            record_name, 
            last_in_time, 
            checkin_time.time(), 
            new_child.name
        )

    return {
        "status": "success",
        "name": record_name,
        "log_type": log_type,
        "checkin_time": checkin_time,
        "table": "Security Gate Checkin"
    }


def calculate_and_update_overtime_total(record_name, in_time, out_time, child_name):
    """
    Calculate session duration and update total overtime
    """

    # --- helper to normalize any input into datetime.time ---
    def _normalize_to_time(val):
        if isinstance(val, time):
            return val  # already correct
        if isinstance(val, str):
            # Convert "HH:MM:SS" string to time
            h, m, *s = map(int, val.split(":"))
            return time(h, m, s[0] if s else 0)
        if isinstance(val, timedelta):
            # Convert timedelta to clock time (wrap at 24h)
            total_seconds = int(val.total_seconds()) % (24 * 3600)
            h = total_seconds // 3600
            m = (total_seconds % 3600) // 60
            s = total_seconds % 60
            return time(h, m, s)
        raise TypeError(f"Unsupported type for overtime input: {type(val)}")

    try:
        today = datetime.now().date()

        # normalize both inputs before combine()
        in_time = _normalize_to_time(in_time)
        out_time = _normalize_to_time(out_time)

        in_datetime = datetime.combine(today, in_time)
        out_datetime = datetime.combine(today, out_time)

        # Handle case where OUT is past midnight
        if out_time < in_time:
            out_datetime = datetime.combine(today + timedelta(days=1), out_time)

        session_seconds = time_diff_in_seconds(out_datetime, in_datetime)

        # Get current total (already stored in seconds, default 0)
        current_total = frappe.db.get_value("Overtime Checkin", record_name, "total_overtime") or 0
        # Handle 0, numeric, or HH:MM:SS string
        if isinstance(current_total, (int, float)):
            current_total_seconds = float(current_total)  # initial 0 or numeric value
        elif isinstance(current_total, str):
            parts = list(map(int, current_total.split(":")))
            while len(parts) < 3:  # pad missing values with 0
                parts.append(0)
            h, m, s = parts
            current_total_seconds = h*3600 + m*60 + s
        else:
            current_total_seconds = 0  # fallback


        new_total = current_total_seconds + session_seconds


        # Optional: format as HH:MM:SS string for readability
        hours = new_total // 3600
        minutes = (new_total % 3600) // 60
        seconds = new_total % 60
        total_str = f"{int(hours):02}:{int(minutes):02}:{int(seconds):02}"

        # Save both seconds (for calculation) and string (for display)
        ist = pytz.timezone('Asia/Kolkata')
        current_ist = datetime.now(ist).replace(microsecond=0)

        frappe.db.sql("""
            UPDATE `tabOvertime Checkin`
            SET total_overtime = %s, modified = %s
            WHERE name = %s
        """, (total_str, current_ist, record_name))

        hours = int(session_seconds // 3600)
        minutes = int((session_seconds % 3600) // 60)
        seconds = int(session_seconds % 60)

        session_seconds_to_str = f"{hours:02d}:{minutes:02d}:{seconds:02d}"


        frappe.db.sql("""
            UPDATE `tabOvertime Sessions`
            SET session_duration = %s, modified = %s
            WHERE parent = %s AND name=%s
        """,(session_seconds_to_str, current_ist, record_name, child_name))

    except Exception as e:
        frappe.log_error(f"Error calculating overtime: {str(e)}", "Overtime Calculation Error")


def calculate_and_update_security_total(record_name, in_time, out_time, child_name):
    """
    Calculate session duration and update total security session time
    """

    # --- helper to normalize values into datetime.time ---
    def _normalize_to_time(val):
        if isinstance(val, time):
            return val  # already correct
        if isinstance(val, str):
            # "HH:MM:SS" â†’ time object
            h, m, *s = map(int, val.split(":"))
            return time(h, m, s[0] if s else 0)
        if isinstance(val, timedelta):
            # timedelta â†’ wrap into 24h clock time
            total_seconds = int(val.total_seconds()) % (24 * 3600)
            h = total_seconds // 3600
            m = (total_seconds % 3600) // 60
            s = total_seconds % 60
            return time(h, m, s)
        raise TypeError(f"Unsupported type for security input: {type(val)}")

    try:
        today = datetime.now().date()

        # normalize inputs before combine()
        in_time = _normalize_to_time(in_time)
        out_time = _normalize_to_time(out_time)

        in_datetime = datetime.combine(today, in_time)
        out_datetime = datetime.combine(today, out_time)

        # Handle case where out_time is next day
        if out_time < in_time:
            out_datetime = datetime.combine(today + timedelta(days=1), out_time)

        session_seconds = time_diff_in_seconds(out_datetime, in_datetime)

        # Get current total (handle different formats like overtime)
        current_total = frappe.db.get_value("Security Gate Checkin", record_name, "total_session_time") or 0
        
        # Handle 0, numeric, or HH:MM:SS string (same logic as overtime)
        if isinstance(current_total, (int, float)):
            current_total_seconds = float(current_total)  # initial 0 or numeric value
        elif isinstance(current_total, str):
            parts = list(map(int, current_total.split(":")))
            while len(parts) < 3:  # pad missing values with 0
                parts.append(0)
            h, m, s = parts
            current_total_seconds = h*3600 + m*60 + s
        else:
            current_total_seconds = 0  # fallback

        new_total_seconds = current_total_seconds + session_seconds

        # Format total as HH:MM:SS string (same as overtime)
        hours = new_total_seconds // 3600
        minutes = (new_total_seconds % 3600) // 60
        seconds = new_total_seconds % 60
        total_str = f"{int(hours):02}:{int(minutes):02}:{int(seconds):02}"

        # Format session duration for individual session
        session_hours = int(session_seconds // 3600)
        session_minutes = int((session_seconds % 3600) // 60)
        session_secs = int(session_seconds % 60)
        session_duration_str = f"{session_hours:02d}:{session_minutes:02d}:{session_secs:02d}"

        ist = pytz.timezone('Asia/Kolkata')
        current_ist = datetime.now(ist).replace(microsecond=0)

        # Update total session time with formatted string
        frappe.db.sql("""
            UPDATE `tabSecurity Gate Checkin`
            SET total_session_time = %s, modified = %s
            WHERE name = %s
        """, (total_str, current_ist, record_name))

        # Update individual session duration (same as overtime)
        frappe.db.sql("""
            UPDATE `tabSecurity Gate Sessions`
            SET session_duration = %s, modified = %s
            WHERE parent = %s AND name = %s
        """, (session_duration_str, current_ist, record_name, child_name))

    except Exception as e:
        frappe.log_error(f"Error calculating security time: {str(e)}", "Security Calculation Error")
