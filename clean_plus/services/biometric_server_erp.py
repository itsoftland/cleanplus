import frappe
from frappe.utils import get_datetime, getdate, time_diff_in_seconds
from frappe import _
from frappe.model.naming import make_autoname
from datetime import datetime, timedelta, time
import pytz


# to guard against time data 'Y%%m%d %H:%M:%S' does not match format '%d-%m-%Y %H:%M:%S'
def _parse_time_string(time_str):
    for fmt in ("%Y-%m-%d %H:%M:%S", "%d-%m-%Y %H:%M:%S"):
        try:
            return datetime.strptime(time_str, fmt)
        except ValueError:
            continue
    raise ValueError(f"Invalid time format: {time_str}")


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
            ["name", "employee_name", "status"]
        )

        if not employee:
            frappe.throw(_("No Employee found for Biometric ID: {0}").format(punchingcode))

        employee_id, full_name, employee_status = employee

        # Step 2: Block non-Active employees
        if employee_status != "Active":
            frappe.log_error(
                title=f"Checkin Blocked - {full_name}",
                message=f"Employee {employee_id} ({full_name}) has status '{employee_status}'. Checkin rejected."
            )
            log_doc = frappe.new_doc("Employee Checkin Log")
            log_doc.employee = employee_id
            log_doc.time = _parse_time_string(time)
            log_doc.is_valid = "Invalid"
            log_doc.custom_rejection_reason = f"Employee status is '{employee_status}'. Only Active employees are allowed."
            log_doc.insert(ignore_permissions=True)
            frappe.db.commit()
            return {
                "status": "rejected",
                "reason": f"Employee is not Active (current status: {employee_status})",
                "employee": employee_id
            }

        checkin_time = _parse_time_string(time)
        checkin_date = checkin_time.date()

        # Step 3: Get device mapping to determine target table
        device_mapping = get_device_mapping(device_id)

        if not device_mapping:
            # Default to Employee Checkin if no mapping found
            return handle_employee_checkin(employee_id, full_name, checkin_time, checkin_date, device_id, None)

        target_table = device_mapping.get('database_table')
        location = device_mapping.get('location')

        # Step 4: Clean target table name (remove backticks) and route to appropriate handler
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
    try:
        device_doc = frappe.get_single("Biometric Device Mapping")
        
        # Log all available devices
        all_devices = [f"{row.serial_number} -> {row.database_table}" for row in device_doc.table_sgvh]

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



def get_shift_interval(employee_id):
    """
    Get the minimum time interval from employee's shift settings
    Returns: interval in minutes
    """
    shift = frappe.db.get_value("Employee", employee_id, "default_shift")
    
    if shift:
        interval = frappe.db.get_value(
            "Shift Type",
            shift,
            "custom_attendance_capture_acceptance_interval"
        )
        if interval:
            return interval
    
    return 1  # Default 1 minutes if no shift or no setting


def log_rejected_checkin(employee_id, employee_name, checkin_time, table_name, duplicate_info, device_id=None):
    """
    Log rejected duplicate check-in attempts in two places:
    1. Frappe Error Log for system tracking
    """
    try:
        # 1. Log to Frappe Error Log
        error_message = f"""
            Duplicate Check-in Rejected
            =============================
            Employee ID: {employee_id}
            Employee Name: {employee_name}
            Attempted Time: {checkin_time}
            Target Table: {table_name}
            Device ID: {device_id or 'N/A'}

            Rejection Details:
            - Time Since Last Entry: {duplicate_info.get('time_since_last', 0):.2f} minutes
            - Required Interval: {duplicate_info.get('required_interval', 0)} minutes
            - Rejection Message: {duplicate_info.get('message', 'Duplicate entry')}
        """
        
        frappe.log_error(
            title=f"Duplicate Checkin - {employee_name}",
            message=error_message
        )
        
        
    except Exception as e:
        # Don't let logging errors break the main flow
        frappe.log_error(
            title="Error Logging Rejected Checkin",
            message=f"Failed to log rejected checkin for {employee_id}: {str(e)}"
        )


# ============================================================================
# DUPLICATE CHECK — DATE-SCOPED
# ============================================================================

def check_duplicate_across_all_entries(employee_id, current_time, table_name, checkin_date):
    """
    Check if the current check-in is a duplicate within the configured time interval,
    scoped ONLY to the same date as the incoming checkin.

    This prevents late-arriving punches from a previous day being incorrectly
    rejected because they appear "older" than today's entries.

    Logic:
    1. Get shift interval setting for the employee
    2. Find the LAST entry for that employee ON THE SAME DATE (checkin_date)
    3. Calculate time difference between that last entry and the incoming time
    4. If the difference is within the interval → reject (true duplicate)
    5. If no entry exists for that date yet → allow (first punch of the day)

    Args:
        employee_id  : Employee ID string
        current_time : datetime of the incoming checkin
        table_name   : One of "tabEmployee Checkin", "tabOvertime Checkin",
                       "tabSecurity Gate Checkin"
        checkin_date : date object derived from current_time (the incoming punch's date)

    Returns:
        dict with rejection status if duplicate, None if allowed
    """

    # Get interval from shift settings
    interval = get_shift_interval(employee_id)

    last_time_value = None

    # ------------------------------------------------------------------
    # Employee Checkin — flat table, time column holds full datetime
    # ------------------------------------------------------------------
    if table_name == "tabEmployee Checkin":
        last_time = frappe.db.sql("""
            SELECT time
            FROM `tabEmployee Checkin`
            WHERE employee = %s
              AND DATE(time) = %s
            ORDER BY time DESC
            LIMIT 1
        """, (employee_id, checkin_date), as_dict=True)

        if last_time:
            last_time_value = last_time[0]['time']
        else:
            return None  # No entry for this date yet, allow

    # ------------------------------------------------------------------
    # Overtime Checkin — parent has date, child (Overtime Sessions) has time
    # ------------------------------------------------------------------
    elif table_name == "tabOvertime Checkin":
        last_session = frappe.db.sql("""
            SELECT os.time, oc.date
            FROM `tabOvertime Sessions` os
            INNER JOIN `tabOvertime Checkin` oc ON os.parent = oc.name
            WHERE oc.employee = %s
              AND oc.date = %s
            ORDER BY os.idx DESC
            LIMIT 1
        """, (employee_id, checkin_date), as_dict=True)

        if last_session:
            last_date = last_session[0]['date']
            last_time_obj = last_session[0]['time']

            # MySQL can return time columns as timedelta — normalise to datetime
            if isinstance(last_time_obj, datetime):
                last_time_value = last_time_obj
            elif isinstance(last_time_obj, timedelta):
                total_seconds = int(last_time_obj.total_seconds())
                hours   = (total_seconds // 3600) % 24
                minutes = (total_seconds % 3600) // 60
                seconds = total_seconds % 60
                last_time_obj = time(hours, minutes, seconds)
                last_time_value = datetime.combine(last_date, last_time_obj)
            else:
                last_time_value = datetime.combine(last_date, last_time_obj)
        else:
            return None  # No entry for this date yet, allow

    # ------------------------------------------------------------------
    # Security Gate Checkin — parent has date, child (Security Gate Sessions) has time
    # ------------------------------------------------------------------
    elif table_name == "tabSecurity Gate Checkin":
        last_session = frappe.db.sql("""
            SELECT sgs.time, sgc.date
            FROM `tabSecurity Gate Sessions` sgs
            INNER JOIN `tabSecurity Gate Checkin` sgc ON sgs.parent = sgc.name
            WHERE sgc.employee = %s
              AND sgc.date = %s
            ORDER BY sgs.idx DESC
            LIMIT 1
        """, (employee_id, checkin_date), as_dict=True)

        if last_session:
            last_date = last_session[0]['date']
            last_time_obj = last_session[0]['time']

            # MySQL can return time columns as timedelta — normalise to datetime
            if isinstance(last_time_obj, datetime):
                last_time_value = last_time_obj
            elif isinstance(last_time_obj, timedelta):
                total_seconds = int(last_time_obj.total_seconds())
                hours   = (total_seconds // 3600) % 24
                minutes = (total_seconds % 3600) // 60
                seconds = total_seconds % 60
                last_time_obj = time(hours, minutes, seconds)
                last_time_value = datetime.combine(last_date, last_time_obj)
            else:
                last_time_value = datetime.combine(last_date, last_time_obj)
        else:
            return None  # No entry for this date yet, allow

    if not last_time_value:
        return None  # Safety fallback — allow

    # Calculate time difference in minutes (positive = new punch is later)
    time_diff_minutes = (current_time - last_time_value).total_seconds() / 60

    # Reject only if the incoming punch is within the interval of the last punch
    # (negative diff means incoming is earlier than last entry on same day — also reject)
    if time_diff_minutes < interval:
        return {
            "status": "rejected",
            "message": f"Duplicate check-in within {interval} minutes. Last entry was {time_diff_minutes:.1f} minutes ago.",
            "time_since_last": time_diff_minutes,
            "required_interval": interval
        }

    return None  # Allowed


def _blocked_by_autoclose_today(employee_id, checkin_date):
    """
    Return True if the employee already has an auto-closed checkin today.
    We look for any record on the same date with custom_auto_closed = 1.
    """
    row = frappe.db.sql("""
        SELECT name
        FROM `tabEmployee Checkin`
        WHERE employee = %s
          AND DATE(time) = %s
          AND IFNULL(custom_auto_closed, 0) = 1
        ORDER BY time DESC
        LIMIT 1
    """, (employee_id, checkin_date), as_dict=True)
    return bool(row)


# ============================================================================
# HANDLER FUNCTIONS
# ============================================================================

def handle_employee_checkin(employee_id, full_name, checkin_time, checkin_date, device_id, location):

    # block further checkins if a log was auto closed
    if _blocked_by_autoclose_today(employee_id, checkin_date):
        log_doc=frappe.new_doc("Employee Checkin Log")
        log_doc.employee=employee_id
        log_doc.time=checkin_time
        log_doc.is_valid="Invalid"
        log_doc.custom_rejection_reason="Attendance already auto-closed for today; new check-ins are blocked"
        log_doc.insert(ignore_permissions=True)
        frappe.db.commit()

        return {
            "status": "rejected",
            "reason": "Attendance already auto-closed for today",
            "employee": employee_id,
            "date": str(checkin_date)
        }
    
    # Check if this is a duplicate entry — scoped to checkin_date
    duplicate_check = check_duplicate_across_all_entries(
        employee_id,
        checkin_time,
        "tabEmployee Checkin",
        checkin_date
    )
    
    if duplicate_check:  # If returns rejection dict
        # Log the rejected attempt
        log_rejected_checkin(
            employee_id=employee_id,
            employee_name=full_name,
            checkin_time=checkin_time,
            table_name="Employee Checkin",
            duplicate_info=duplicate_check,
            device_id=device_id
        )
        return duplicate_check
    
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

    checkin_log_doc=frappe.new_doc("Employee Checkin Log")
    checkin_log_doc.employee=employee_id
    checkin_log_doc.is_valid="Valid"
    checkin_log_doc.log_type=log_type
    checkin_log_doc.time=checkin_time

    checkin_log_doc.insert(ignore_permissions=True)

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


# ============================================================================
# CREATE NEW RECORD FUNCTIONS
# ============================================================================

def create_new_overtime_record(employee_id, full_name, checkin_time, checkin_date, device_id, location):
    """
    Create new Overtime Checkin record for the day
    Now with server autoname (OT-.#####) + duplicate check preserved
    """
    # DUPLICATE CHECK — scoped to checkin_date
    duplicate_check = check_duplicate_across_all_entries(
        employee_id,
        checkin_time,
        "tabOvertime Checkin",
        checkin_date
    )
    if duplicate_check:
        log_rejected_checkin(
            employee_id=employee_id,
            employee_name=full_name,
            checkin_time=checkin_time,
            table_name="Overtime Checkin",
            duplicate_info=duplicate_check,
            device_id=device_id
        )
        return duplicate_check

    log_type = "IN"
    max_attempts = 5
    attempt = 0

    # Generate autoname for parent, retry on conflicts
    while attempt < max_attempts:
        attempt += 1
        parent_name = make_autoname('OT-.#####')

        try:
            overtime_doc = frappe.get_doc({
                "doctype": "Overtime Checkin",
                "name": parent_name,
                "employee": employee_id,
                "employee_name": full_name,
                "date": checkin_date,
                "total_overtime": 0,
                "device_id": device_id,
                "custom_device_location": location,
                "overtime_sessions": [
                    {
                        "time": checkin_time.time(),
                        "log_type": log_type
                    }
                ]
            })
            overtime_doc.insert(ignore_permissions=True)

            # get child name (Frappe-assigned)
            child_name = None
            if getattr(overtime_doc, "overtime_sessions", None):
                child_name = overtime_doc.overtime_sessions[0].name

            return {
                "status": "success",
                "name": overtime_doc.name,
                "parent_name": overtime_doc.name,
                "child_name": child_name,
                "log_type": log_type,
                "checkin_time": checkin_time,
                "table": "Overtime Checkin"
            }

        except Exception as e:
            msg = str(e).lower()
            if any(x in msg for x in ["duplicate", "unique", "1062"]):
                frappe.logger().warning(f"Retrying overtime autoname after conflict (attempt {attempt})")
                frappe.db.rollback()
                continue
            frappe.log_error(f"Overtime insert failed: {str(e)}", "Overtime Insert Error")
            raise

    frappe.throw(_("Could not create Overtime Checkin due to naming conflicts after multiple retries."))



def create_new_security_record(employee_id, full_name, checkin_time, checkin_date, device_id, location):
    """
    Create new Security Gate Checkin record for the day
    Now with server autoname (SEC-.#####) + duplicate check preserved
    """
    # DUPLICATE CHECK — scoped to checkin_date
    duplicate_check = check_duplicate_across_all_entries(
        employee_id,
        checkin_time,
        "tabSecurity Gate Checkin",
        checkin_date
    )
    if duplicate_check:
        log_rejected_checkin(
            employee_id=employee_id,
            employee_name=full_name,
            checkin_time=checkin_time,
            table_name="Security Gate Checkin",
            duplicate_info=duplicate_check,
            device_id=device_id
        )
        return duplicate_check

    log_type = "IN"
    max_attempts = 5
    attempt = 0

    while attempt < max_attempts:
        attempt += 1
        parent_name = make_autoname('SEC-.#####')

        try:
            security_doc = frappe.get_doc({
                "doctype": "Security Gate Checkin",
                "name": parent_name,
                "employee": employee_id,
                "employee_name": full_name,
                "date": checkin_date,
                "total_session_time": 0,
                "device_id": device_id,
                "custom_device_location": location,
                "security_gate_sessions": [
                    {
                        "time": checkin_time.time(),
                        "log_type": log_type
                    }
                ]
            })
            security_doc.insert(ignore_permissions=True)

            child_name = None
            if getattr(security_doc, "security_gate_sessions", None):
                child_name = security_doc.security_gate_sessions[0].name

            return {
                "status": "success",
                "name": security_doc.name,
                "parent_name": security_doc.name,
                "child_name": child_name,
                "log_type": log_type,
                "checkin_time": checkin_time,
                "table": "Security Gate Checkin"
            }

        except Exception as e:
            msg = str(e).lower()
            if any(x in msg for x in ["duplicate", "unique", "1062"]):
                frappe.logger().warning(f"Retrying security autoname after conflict (attempt {attempt})")
                frappe.db.rollback()
                continue
            frappe.log_error(f"Security insert failed: {str(e)}", "Security Insert Error")
            raise

    frappe.throw(_("Could not create Security Gate Checkin due to naming conflicts after multiple retries."))


# ============================================================================
# UPDATE SESSION FUNCTIONS
# ============================================================================

def update_overtime_session(record_name, employee_id, checkin_time, checkin_date):
    """
    Add new session to existing overtime record
    Autonaming handled by parent; Frappe assigns child name safely.
    Duplicate check scoped to checkin_date.
    """
    # DUPLICATE CHECK — scoped to checkin_date
    duplicate_check = check_duplicate_across_all_entries(
        employee_id,
        checkin_time,
        "tabOvertime Checkin",
        checkin_date
    )
    if duplicate_check:
        try:
            emp_name = frappe.db.get_value("Employee", employee_id, "employee_name") or ""
        except Exception:
            emp_name = ""
        log_rejected_checkin(
            employee_id=employee_id,
            employee_name=emp_name,
            checkin_time=checkin_time,
            table_name="Overtime Checkin",
            duplicate_info=duplicate_check
        )
        return duplicate_check

    doc = frappe.get_doc("Overtime Checkin", record_name)
    log_type = "IN"
    last_in_time = None

    if doc.overtime_sessions:
        last_session = doc.overtime_sessions[-1]
        log_type = "OUT" if last_session.log_type == "IN" else "IN"
        if log_type == "OUT":
            last_in_time = last_session.time

    # Append and save (Frappe assigns name, idx)
    doc.append("overtime_sessions", {
        "time": checkin_time.time(),
        "log_type": log_type
    })
    doc.save(ignore_permissions=True)

    new_child = doc.overtime_sessions[-1]
    child_name = new_child.name

    if log_type == "OUT" and last_in_time:
        calculate_and_update_overtime_total(
            record_name,
            last_in_time,
            checkin_time.time(),
            child_name
        )

    return {
        "status": "success",
        "name": record_name,
        "parent_name": record_name,
        "child_name": child_name,
        "log_type": log_type,
        "checkin_time": checkin_time,
        "table": "Overtime Checkin"
    }



def update_security_session(record_name, employee_id, checkin_time, checkin_date):
    """
    Add new session to existing security record
    Autonaming handled by parent; Frappe assigns child name safely.
    Duplicate check scoped to checkin_date.
    """
    # DUPLICATE CHECK — scoped to checkin_date
    duplicate_check = check_duplicate_across_all_entries(
        employee_id,
        checkin_time,
        "tabSecurity Gate Checkin",
        checkin_date
    )
    if duplicate_check:
        try:
            emp_name = frappe.db.get_value("Employee", employee_id, "employee_name") or ""
        except Exception:
            emp_name = ""
        log_rejected_checkin(
            employee_id=employee_id,
            employee_name=emp_name,
            checkin_time=checkin_time,
            table_name="Security Gate Checkin",
            duplicate_info=duplicate_check
        )
        return duplicate_check

    doc = frappe.get_doc("Security Gate Checkin", record_name)
    log_type = "IN"
    last_in_time = None

    if doc.security_gate_sessions:
        last_session = doc.security_gate_sessions[-1]
        log_type = "OUT" if last_session.log_type == "IN" else "IN"
        if log_type == "OUT":
            last_in_time = last_session.time

    # Append safely (Frappe handles name, parent linkage)
    doc.append("security_gate_sessions", {
        "time": checkin_time.time(),
        "log_type": log_type
    })
    doc.save(ignore_permissions=True)

    new_child = doc.security_gate_sessions[-1]
    child_name = new_child.name

    if log_type == "OUT" and last_in_time:
        calculate_and_update_security_total(
            record_name,
            last_in_time,
            checkin_time.time(),
            child_name
        )

    return {
        "status": "success",
        "name": record_name,
        "parent_name": record_name,
        "child_name": child_name,
        "log_type": log_type,
        "checkin_time": checkin_time,
        "table": "Security Gate Checkin"
    }

# ============================================================================
# CALCULATION FUNCTIONS
# ============================================================================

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
            # "HH:MM:SS" → time object
            h, m, *s = map(int, val.split(":"))
            return time(h, m, s[0] if s else 0)
        if isinstance(val, timedelta):
            # timedelta → wrap into 24h clock time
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
