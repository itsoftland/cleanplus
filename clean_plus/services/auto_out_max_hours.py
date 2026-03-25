import frappe
from frappe.utils import getdate, today, get_datetime, now_datetime
from datetime import datetime, date, time, timedelta
from collections import defaultdict


# Pairs IN and OUT check-ins.
# Handles:
# - Multiple unpaired INs: uses first IN
# - Unpaired OUTs: assumes shift start time as IN
# - Unpaired INs: pairs with current time

# Returns: List of paired check-ins with their IDs
# [{
#     'in_time': datetime,
#     'out_time': datetime,
#     'in_id': checkin_id or None,
#     'out_id': checkin_id or None,
#     'is_unpaired_in': bool,
#     'is_unpaired_out': bool
# }]
def _pair_checkins(checkins_list, shift_start_time):
    pairs = []
    unpaired_in = None

    for checkin in checkins_list:
        log_type = checkin.get('log_type')
        log_time = get_datetime(checkin.get('log_time'))
        checkin_id = checkin.get('name')
        
        if log_type == 'IN':
            # If there's already an unpaired IN, use the first one
            if unpaired_in is None:
                unpaired_in = {
                    'log_time': log_time,
                    'id': checkin_id,
                    'data': checkin
                }
        
        elif log_type == 'OUT':
            if unpaired_in:
                # Normal pair: IN -> OUT
                pairs.append({
                    'in_time': unpaired_in['log_time'],
                    'out_time': log_time,
                    'in_id': unpaired_in['id'],
                    'out_id': checkin_id,
                    'is_unpaired_in': False,
                    'is_unpaired_out': False,
                    'in_data': unpaired_in['data'],
                    'out_data': checkin
                })
                unpaired_in = None
            else:
                # Unpaired OUT: use shift start time as IN
                shift_start_datetime = datetime.combine(
                    log_time.date(), 
                    shift_start_time
                )
                pairs.append({
                    'in_time': shift_start_datetime,
                    'out_time': log_time,
                    'in_id': None,
                    'out_id': checkin_id,
                    'is_unpaired_in': False,
                    'is_unpaired_out': True,
                    'in_data': None,
                    'out_data': checkin
                })
    
    # Handle remaining unpaired IN - pair with current time
    if unpaired_in:
        pairs.append({
            'in_time': unpaired_in['log_time'],
            'out_time': now_datetime(),
            'in_id': unpaired_in['id'],
            'out_id': None,
            'is_unpaired_in': True,
            'is_unpaired_out': False,
            'in_data': unpaired_in['data'],
            'out_data': None
        })
    
    return pairs


# Calculate hours between two datetime objects
# Returns: hours as float
def _calculate_hours(start_time, end_time):
    time_diff = end_time - start_time
    hours = time_diff.total_seconds() / 3600
    return hours


# Finds the point where cumulative hours reach/exceed max_hours.
# Returns: {
#     'should_close': bool,
#     'close_pair_index': int or None,
#     'actual_close_time': datetime or None,
#     'total_hours': float
# }
def _find_autoclose_point(pairs, max_hours, epsilon_minutes=1):
    eps = epsilon_minutes / 60.0  # minutes → hours
    cumulative_hours = 0.0
    
    for idx, pair in enumerate(pairs):
        session_hours = _calculate_hours(pair['in_time'], pair['out_time'])
        cumulative_hours += session_hours
        
        # consider it reached if we're within eps of the limit
        if cumulative_hours >= (max_hours - eps):
            overflow_hours = max(0.0, cumulative_hours - max_hours)
            actual_close_time = pair['out_time'] - timedelta(hours=overflow_hours)
            return {
                'should_close': True,
                'close_pair_index': idx,
                'actual_close_time': actual_close_time,
                'total_hours': max_hours,
                'overflow_hours': overflow_hours
            }

    return {
        'should_close': False,
        'close_pair_index': None,
        'actual_close_time': None,
        'total_hours': cumulative_hours
    }


# Moves check-in data to Employee Checkin Log table with Invalid status
def _move_to_checkin_log(checkin_data, reason):
    try:
        doc = frappe.new_doc("Employee Checkin Log")
        doc.employee = checkin_data.get('employee')
        doc.log_type = checkin_data.get('log_type')
        doc.time = checkin_data.get('log_time')
        doc.is_valid = "Invalid"
        doc.custom_rejection_reason = reason
        doc.original_checkin_id = checkin_data.get('name')
        doc.insert(ignore_permissions=True)
        
        return True
    except Exception as e:
        frappe.log_error(f"Error moving checkin to log: {str(e)}", "Auto Close Attendance")
        raise  # Re-raise to trigger rollback


# Updates existing OUT check-in with new time and auto_closed flag.
# Moves original data to log before updating.
def _update_existing_checkin(checkin_id, new_time, employee_name):
    try:
        # Get original check-in data
        checkin_doc = frappe.get_doc("Employee Checkin", checkin_id)
        
        # Move to log with original data
        original_data = {
            'name': checkin_doc.name,
            'employee': checkin_doc.employee,
            'log_type': checkin_doc.log_type,
            'log_time': checkin_doc.time
        }
        _move_to_checkin_log(original_data, f"Auto-closed: Original time {checkin_doc.time}, adjusted to {new_time}")
        
        # Update check-in
        checkin_doc.time = new_time
        checkin_doc.custom_auto_closed = 1
        checkin_doc.save(ignore_permissions=True)
        
        return True
    except Exception as e:
        frappe.log_error(f"Error updating checkin {checkin_id}: {str(e)}", "Auto Close Attendance")
        raise  # Re-raise to trigger rollback


def _create_autoclose_checkin(employee_id, close_time, shift_name):
    """
    Creates a new OUT check-in with auto_closed flag for unpaired INs.
    """
    try:
        new_checkin = {
            "doctype": "Employee Checkin",
            "employee": employee_id,
            "log_type": "OUT",
            "time": close_time,
            "custom_auto_closed": 1,
            "shift": shift_name
        }
        
        frappe.get_doc(new_checkin).insert(ignore_permissions=True)
        return True
    except Exception as e:
        frappe.log_error(f"Error creating auto-close checkin: {str(e)}", "Auto Close Attendance")
        raise  # Re-raise to trigger rollback


# Processes all check-ins for a single employee.
# Determines if auto-close is needed and executes it
def _process_employee_attendance(employee_name, checkins_data):
    try:
        # Extract shift info from first checkin
        first_checkin = checkins_data[0]
        shift_start_time = first_checkin.get('start_time')
        shift_end_time = first_checkin.get('end_time')
        max_hours_seconds = first_checkin.get('custom_daily_working_hours', 0)
        max_hours = max_hours_seconds / 3600
        shift_name = first_checkin.get('shift')
        
        if not max_hours or max_hours <= 0:
            return {
                'status': 'skipped',
                'reason': 'No max working hours defined'
            }
        
        # Convert shift end time string to time object
        if isinstance(shift_start_time, str):
            shift_start_time = datetime.strptime(shift_start_time, "%H:%M:%S").time()
        
        if isinstance(shift_end_time, str):
            shift_end_time = datetime.strptime(shift_end_time, "%H:%M:%S").time()
        
        # Pair check-ins
        pairs = _pair_checkins(checkins_data, shift_start_time)
        
        if not pairs:
            return {
                'status': 'skipped',
                'reason': 'No valid pairs found'
            }

        # Find auto-close point
        autoclose_info = _find_autoclose_point(pairs, max_hours)
        
        if not autoclose_info['should_close']:
            return {
                'status': 'skipped',
                'reason': f"Max hours not reached (Total: {autoclose_info['total_hours']:.2f}h / {max_hours}h)"
            }
        
        # Auto-close needed
        close_pair_idx = autoclose_info['close_pair_index']
        close_pair = pairs[close_pair_idx]
        actual_close_time = autoclose_info['actual_close_time']
        
        # Check if it's an unpaired IN or normal OUT
        if close_pair['is_unpaired_in']:
            # Create new OUT check-in
            _create_autoclose_checkin(
                employee_name, 
                actual_close_time,
                shift_name
            )
            action = "Created new OUT check-in"
        else:
            # Update existing OUT check-in
            _update_existing_checkin(
                close_pair['out_id'],
                actual_close_time,
                employee_name
            )
            action = "Updated existing OUT check-in"
        
        return {
            'status': 'success',
            'action': action,
            'close_time': actual_close_time,
            'total_hours': autoclose_info['total_hours']
        }
            
    except Exception as e:
        frappe.log_error(f"Error processing employee {employee_name}: {str(e)}", "Auto Close Attendance")
        return {
            'status': 'error',
            'reason': str(e)
        }


# group checkins with employee_name:[checkin_data]
def _group_checkins(raw_checkin_data):
    try:
        grouped_data = defaultdict(list)
        for checkin in raw_checkin_data:
            emp_name = checkin.get("employee")
            grouped_data[emp_name].append(checkin)
        return grouped_data
    except Exception as e:
        frappe.log_error("Error in grouping checkins", str(e))
        raise  # Re-raise to trigger rollback


# gets checkin data
def _get_raw_checkin_data(checkin_date):
    """Gets raw check-in data for a specific date."""
    try:
        if isinstance(checkin_date, (str, date)):
            checkin_date = getdate(checkin_date)
        
        start_time = datetime.combine(checkin_date, time(0, 0, 0))
        end_time = datetime.combine(checkin_date, time(23, 59, 59))
        
        query = """
            SELECT
                em.name as employee,
                ec.name,
                ec.time as log_time, 
                ec.log_type,
                st.start_time,
                st.end_time,
                st.custom_daily_working_hours,
                em.default_shift as shift
            FROM `tabEmployee Checkin` AS ec
            JOIN `tabEmployee` AS em ON ec.employee = em.name
            LEFT JOIN `tabShift Type` AS st on em.default_shift = st.name
            WHERE ec.time >= %s 
                AND ec.time <= %s 
                AND em.status = 'Active' 
                AND em.default_shift IS NOT NULL 
                AND st.custom_auto_close = 1
            ORDER BY ec.employee, ec.time
        """
        
        raw_checkin_data = frappe.db.sql(query, (start_time, end_time), as_dict=True)
        return raw_checkin_data
    except Exception as e:
        frappe.log_error("Error in employee data sql", str(e))
        raise  # Re-raise to trigger rollback


# main function
@frappe.whitelist(allow_guest=True)
def closeAttendance(checkin_date=None):
    """
    Main function to auto-close attendance for employees.
    Called by cron job every 30 minutes.
    """
    try:
        if checkin_date is None or not checkin_date:
            checkin_date = getdate(today())
        
        if isinstance(checkin_date, (str, date)):
            checkin_date = getdate(checkin_date)
        
        # Cutoff time check
        current_datetime = datetime.now()
        cutoff_time = time(22, 30, 0)  # 10:30 PM
        
        # Only enforce time check if processing today's attendance
        if checkin_date == getdate(today()):
            if current_datetime.time() < cutoff_time:
                return {
                    "status": "skipped",
                    "message": f"Auto-close will run only after {cutoff_time.strftime('%H:%M')}. Current time: {current_datetime.strftime('%H:%M')}"
                }
        
        # Get all check-ins for the date
        raw_checkin_data = _get_raw_checkin_data(checkin_date)
        
        if not raw_checkin_data:
            return {
                'status': 'no_data',
                'message': 'No check-in data found for auto-closing'
            }
        
        # Group by employee
        grouped_checkins = _group_checkins(raw_checkin_data)
        
        # Process each employee
        results = {}
        for employee_name, checkins in grouped_checkins.items():
            result = _process_employee_attendance(employee_name, checkins)
            results[employee_name] = result
        
        # Single commit after all processing
        frappe.db.commit()
        
        return {
            'status': 'completed',
            'date': str(checkin_date),
            'processed_employees': len(results),
            'results': results
        }
        
    except Exception as e:
        frappe.db.rollback()  # Rollback on error
        frappe.log_error(f"Error in closeAttendance: {str(e)}", "Auto Close Attendance")
        return {
            'status': 'error',
            'message': str(e)
        }
