import io
import frappe
import calendar
import pandas as pd
from datetime import datetime, date, timedelta
from collections import OrderedDict, defaultdict
from typing import List, Dict, Any, Tuple, Optional, Set
from frappe.utils import format_datetime, time_diff_in_hours, today, getdate


def _calculate_daily_work_hours(logs):
    # Handle absent case with complete structure
    try:
        if not logs:
            return {
                "employee": None, "department": None,
                "date": None, "work_time": 0.0, "entry_time": None,
                "exit_time": None, "status": "Absent", "checkin_pairs": []
            }

        total_hours = 0.0
        last_in_time = None
        first_in_time = None
        last_out_time = None
        checkin_pairs = []

        for log in logs:
            if log['log_type'] == "IN":
                if first_in_time is None:
                    first_in_time = log['time']
                if last_in_time is None:
                    last_in_time = log['time']

            elif log['log_type'] == "OUT":
                if last_in_time:
                    work_duration = time_diff_in_hours(log['time'], last_in_time)
                    total_hours += work_duration
                    checkin_pairs.append({
                        "in_time": last_in_time.strftime("%H:%M"),
                        "out_time": log['time'].strftime("%H:%M"),
                        "duration": round(work_duration, 2)
                    })
                    last_in_time = None
                
                last_out_time = log['time']
        
        # Handle unmatched IN entries
        if last_in_time:
            checkin_pairs.append({
                "in_time": last_in_time.strftime("%H:%M"),
                "out_time": None,
                "duration": None
            })

        # Absent only if no logs at all
        if not first_in_time and not last_out_time:
            status = "Absent"
        else:
            status = "Present"

        formatted_checkin_pairs = {}
        for pos,pair in enumerate(checkin_pairs,1):
            if pair['in_time']:
                formatted_checkin_pairs[f"In {pos}"]=pair['in_time']
            if pair['out_time']:
                formatted_checkin_pairs[f"Out {pos}"]=pair['out_time']

        result= {
            "Employee ID": logs[0]['employee'],
            "Employee Name": logs[0]['employee_name'],
            "Department": logs[0]['department'],
            "Date": (logs[0]['time'].strftime("%d/%m/%Y")),
            "Daily Hours": round(total_hours, 2),
            "Entry": first_in_time.strftime("%H:%M") if first_in_time else None,
            "Exit": last_out_time.strftime("%H:%M") if last_out_time else None,
            "Status": status,
        }

        result.update(formatted_checkin_pairs)

        return result

    except Exception as e:
        frappe.log_error(f"Error in calculation: {str(e)}")
        return []


def _get_employee_data(start,end,emp=None,dept=None):
    try:
        conditions="DATE(ec.time) BETWEEN %(start)s AND %(end)s"
        params={"start":start,"end":end}

        if emp:
            conditions+="AND em.name= %(emp)s"
            params["emp"]=emp
        if dept:
            conditions+="AND em.department= %(dept)s"
            params["dept"]=dept

        query = f"""
            SELECT
                ec.employee, ec.time, ec.log_type,em.department,em.employee_name
            FROM `tabEmployee Checkin` AS ec
            JOIN `tabEmployee` AS em ON ec.employee = em.name
            WHERE {conditions} AND em.status = 'Active'
            ORDER BY ec.employee, ec.time
        """

        raw_data = frappe.db.sql(query, params, as_dict=True)
        if not raw_data: return []

        grouped_data=defaultdict(lambda:defaultdict(list))
        for entry in raw_data:
            date_str=format_datetime(entry['time'],"yyyy-MM-DD")
            grouped_data[entry['employee']][date_str].append(entry)

        daily_summaries = []
        for employee, days in grouped_data.items():
            for date_key, logs in days.items():
                if logs:
                    daily_summary = _calculate_daily_work_hours(logs)
                    daily_summaries.append(daily_summary)
        
        return daily_summaries

    except Exception as e:
        frappe.log_error(f"Error fetching employee data: {str(e)}")
        return []

@frappe.whitelist()
def export_attendance(start,end,emp=None,dept=None):
    try:
        if not start or not end:
            raise ValueError("Both dates are needed !!")
        
        factored_data=_get_employee_data(start,end,emp,dept)

        if not factored_data:
            csv_content = "No attendance data found for the specified criteria.\n"
        else:
            df=pd.DataFrame(factored_data)  #this convert our row data to dataframe

            # Convert DataFrame to CSV string
            csv_content = df.to_csv(index=False, quoting=1)

            # Generate dynamic filename matching frontend expectation
            filename = f"attendance_report_{start}_to_{end}.csv"
            
            frappe.response['result'] = csv_content
            frappe.response['doctype']="Employee_Checkin"
            frappe.response['type'] = 'csv'

    except ValueError as ve:
        frappe.log_error(f"Missing dates: {str(ve)}")
        return {"error": "Missing required dates"}
    except Exception as e:
        frappe.log_error(f"Error in main export: {str(e)}")
        return {"error": "Export failed"}


# ==================== OVERTIME EXPORT FUNCTIONS ====================

def _parse_time_string(time_str):
    """Convert time string (HH:MM:SS or H:MM:SS) to total hours"""
    try:
        if not time_str or time_str == '-':
            return 0.0
        parts = time_str.split(':')
        hours = int(parts[0])
        minutes = int(parts[1])
        seconds = int(parts[2]) if len(parts) > 2 else 0
        return round(hours + minutes/60 + seconds/3600, 2)
    except:
        return 0.0


def _calculate_overtime_sessions(sessions):
    """Process overtime sessions and format them for export"""
    if not sessions:
        return {
            "first_in": None,
            "last_out": None,
            "total_overtime_hours": 0.0,
            "formatted_sessions": {}
        }
    
    first_in_time = None
    last_out_time = None
    total_hours = 0.0
    formatted_sessions = {}
    session_num = 1
    
    # Sort sessions by idx to maintain order
    sorted_sessions = sorted(sessions, key=lambda x: x.get('idx', 0))
    
    for session in sorted_sessions:
        time_val = session.get('time')
        log_type = session.get('log_type')
        duration = session.get('session_duration')
        
        if not time_val:
            continue
            
        # Convert time to string format
        if isinstance(time_val, timedelta):
            total_seconds = int(time_val.total_seconds())
            hours = total_seconds // 3600
            minutes = (total_seconds % 3600) // 60
            time_str = f"{hours:02d}:{minutes:02d}"
        elif isinstance(time_val, str):
            time_str = time_val
        else:
            time_str = str(time_val)
        
        # Track first IN and last OUT
        if log_type == "IN":
            if first_in_time is None:
                first_in_time = time_str
            formatted_sessions[f"Session {session_num} In"] = time_str
            
        elif log_type == "OUT":
            last_out_time = time_str
            formatted_sessions[f"Session {session_num} Out"] = time_str
            
            # Add duration if available
            if duration:
                duration_hours = _parse_time_string(duration)
                total_hours += duration_hours
                formatted_sessions[f"Session {session_num} Duration"] = duration
            
            session_num += 1
    
    return {
        "first_in": first_in_time,
        "last_out": last_out_time,
        "total_overtime_hours": round(total_hours, 2),
        "formatted_sessions": formatted_sessions
    }


def _get_overtime_data(start, end, emp=None, dept=None):
    """Fetch overtime checkin data from database"""
    try:
        conditions = "DATE(oc.date) BETWEEN %(start)s AND %(end)s"
        params = {"start": start, "end": end}
        
        if emp:
            conditions += " AND em.name = %(emp)s"
            params["emp"] = emp
        if dept:
            conditions += " AND em.department = %(dept)s"
            params["dept"] = dept
        
        query = f"""
            SELECT
                oc.name as parent_id,
                oc.employee,
                oc.date,
                oc.total_overtime,
                em.employee_name,
                em.department,
                os.time,
                os.log_type,
                os.session_duration,
                os.idx
            FROM `tabOvertime Checkin` AS oc
            JOIN `tabEmployee` AS em ON oc.employee = em.name
            LEFT JOIN `tabOvertime Sessions` AS os ON os.parent = oc.name
            WHERE {conditions} AND em.status = 'Active'
            ORDER BY oc.employee, oc.date, os.idx
        """
        
        raw_data = frappe.db.sql(query, params, as_dict=True)
        if not raw_data:
            return []
        
        # Group data by employee and date
        grouped_data = defaultdict(lambda: {
            "employee": None,
            "employee_name": None,
            "department": None,
            "date": None,
            "total_overtime": None,
            "sessions": []
        })
        
        for entry in raw_data:
            key = f"{entry['employee']}_{entry['date']}"
            
            if grouped_data[key]["employee"] is None:
                grouped_data[key]["employee"] = entry['employee']
                grouped_data[key]["employee_name"] = entry['employee_name']
                grouped_data[key]["department"] = entry['department']
                grouped_data[key]["date"] = entry['date']
                grouped_data[key]["total_overtime"] = entry['total_overtime']
            
            # Add session if it exists
            if entry.get('time') is not None:
                grouped_data[key]["sessions"].append({
                    "time": entry['time'],
                    "log_type": entry['log_type'],
                    "session_duration": entry['session_duration'],
                    "idx": entry['idx']
                })
        
        # Process each employee-date combination
        overtime_summaries = []
        for key, data in grouped_data.items():
            session_info = _calculate_overtime_sessions(data["sessions"])
            
            # Format date
            date_obj = data["date"]
            if isinstance(date_obj, str):
                date_obj = datetime.strptime(date_obj, "%Y-%m-%d").date()
            formatted_date = date_obj.strftime("%d/%m/%Y")
            
            result = {
                "Employee ID": data["employee"],
                "Employee Name": data["employee_name"],
                "Department": data["department"],
                "Date": formatted_date,
                "First Check In": session_info["first_in"] or "-",
                "Last Check Out": session_info["last_out"] or "-",
                "Total Overtime": data["total_overtime"] or "-",
                "Overtime Hours": session_info["total_overtime_hours"]
            }
            
            # Add session details
            result.update(session_info["formatted_sessions"])
            
            overtime_summaries.append(result)
        
        return overtime_summaries
    
    except Exception as e:
        frappe.log_error(f"Error fetching overtime data: {str(e)}")
        return []


@frappe.whitelist()
def export_overtime_attendance(start, end, emp=None, dept=None):
    """Export overtime attendance data to CSV"""
    try:
        if not start or not end:
            raise ValueError("Both dates are needed !!")
        
        overtime_data = _get_overtime_data(start, end, emp, dept)
        
        if not overtime_data:
            csv_content = "No overtime attendance data found for the specified criteria.\n"
        else:
            df = pd.DataFrame(overtime_data)
            
            # Convert DataFrame to CSV string
            csv_content = df.to_csv(index=False, quoting=1)
            
            # Generate dynamic filename
            filename = f"overtime_report_{start}_to_{end}.csv"
            
            frappe.response['result'] = csv_content
            frappe.response['doctype'] = "Overtime_Checkin"
            frappe.response['type'] = 'csv'
    
    except ValueError as ve:
        frappe.log_error(f"Missing dates: {str(ve)}")
        return {"error": "Missing required dates"}
    except Exception as e:
        frappe.log_error(f"Error in overtime export: {str(e)}")
        return {"error": "Overtime export failed"}
