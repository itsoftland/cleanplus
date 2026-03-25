import frappe
from frappe.utils import format_datetime, time_diff_in_hours, today, getdate
from collections import OrderedDict, defaultdict
from datetime import datetime, date, timedelta,time as time_class


def _close_log(unclosed_logs,checkin_date):
    try:
        auto_closed_employees=[]
        for log in unclosed_logs:
            employee=log['employee']
            employee_name=log['employee_name']
            last_in=log['time']
            last_in_device=log['device_id']
            shift_end=log['shift_end']
            if isinstance(last_in,str):
                last_in_datetime = datetime.strptime(last_in, "%Y-%m-%d %H:%M:%S")        
                last_in_date = last_in_datetime.date()
                last_in_time = last_in_datetime.time()
            elif isinstance(last_in,datetime):
                last_in_date=last_in.date()
                last_in_time=last_in.time()
            else:
                continue

            if isinstance(shift_end,timedelta):
                shift_end_str=str(shift_end)
                shift_end=datetime.strptime(shift_end_str,"%H:%M:%S").time()
        
            # we can use .get_doc() or .new_doc() . if we use .get we can pass dict for creating new entry
            # if .new_doc is used we set all individual fields on our own
            if last_in_time>=shift_end:
                auto_out_time=last_in_time
            else:
                auto_out_time=shift_end

            auto_out=datetime.combine(last_in_date,auto_out_time)

            doc=frappe.new_doc("Employee Checkin")
            doc.employee=employee
            doc.employee_name=employee_name
            doc.log_type="OUT"
            doc.time=auto_out
            doc.device_id=last_in_device
            doc.custom_auto_closed=1
            doc.insert(ignore_permissions=True)

            log_doc=frappe.new_doc("Employee Checkin Log")
            log_doc.employee=employee
            log_doc.is_valid="Valid"
            log_doc.time=auto_out
            log_doc.log_type="OUT"
            log_doc.custom_rejection_reason="Autoclosed since the employee didnt have last log type OUT"
            log_doc.insert(ignore_permissions=True)
            
            if employee not in auto_closed_employees:
                auto_closed_employees.append(employee)

        frappe.db.commit()
        
        return {"status": "success","employees":auto_closed_employees}
    
    except Exception as e:
        frappe.log_error("Error in adding auto checkout",str(e))
        frappe.db.rollback()
        return  {"error":"Unsuccessful auto logging"}



# get all employees' last log only with the help of subquery
@frappe.whitelist(allow_guest=True)
def _get_unclosed_logs(start_date,end_date):
    try:
        # query = """
        #         SELECT
        #             em.name as employee,
        #             em.employee_name,
        #             ec.time, 
        #             ec.log_type,
        #             ec.device_id,
        #             st.end_time AS shift_end
        #         FROM `tabEmployee` AS em
        #         JOIN (
        #             SELECT
        #                 employee,
        #                 MAX(time) AS time,
        #                 SUBSTRING_INDEX(GROUP_CONCAT(log_type ORDER BY time DESC), ',', 1) AS log_type,
        #                 SUBSTRING_INDEX(GROUP_CONCAT(device_id ORDER BY time DESC), ',', 1) AS device_id
        #             FROM `tabEmployee Checkin`
        #             WHERE time >= %s AND time <%s
        #             GROUP BY employee
        #             HAVING SUBSTRING_INDEX(GROUP_CONCAT(log_type ORDER BY time DESC), ',', 1) = 'IN'
        #         ) AS ec ON ec.employee = em.name
        #         JOIN `tabShift Type` AS st ON em.default_shift = st.name
        #         WHERE em.status = 'Active' AND st.custom_auto_close=0
        #         ORDER BY em.name;
        #     """

        query = """
            SELECT
                em.name AS employee,
                em.employee_name,
                latest_checkin.time,
                latest_checkin.log_type,
                latest_checkin.device_id,
                st.end_time AS shift_end
            FROM `tabEmployee` AS em
            INNER JOIN (
                SELECT
                    ec1.employee,
                    ec1.time,
                    ec1.log_type,
                    ec1.device_id
                FROM `tabEmployee Checkin` AS ec1
                INNER JOIN (
                    SELECT
                        employee,
                        MAX(time) AS max_time
                    FROM `tabEmployee Checkin`
                    WHERE time >= %s AND time < %s
                    GROUP BY employee
                ) AS ec2 ON ec1.employee = ec2.employee AND ec1.time = ec2.max_time
                WHERE ec1.log_type = 'IN'
            ) AS latest_checkin ON latest_checkin.employee = em.name
            INNER JOIN `tabShift Type` AS st ON em.default_shift = st.name
            WHERE em.status = 'Active' AND st.custom_auto_close = 0
            ORDER BY em.name
        """

        unclosed_logs = frappe.db.sql(query, (start_date,end_date), as_dict=True)
        
        return unclosed_logs
    
    except Exception as e:
        frappe.log_error("Error in getting checkin data query", str(e))
        return []


@frappe.whitelist(allow_guest=True)
def closeAttendance(checkin_date=None):
    try:
        if checkin_date is None or not checkin_date:
            checkin_date = getdate(today())

        if isinstance(checkin_date, (str, date)):
            checkin_date = getdate(checkin_date)

        current_datetime = datetime.now()
        cutoff_time = time_class(23, 40, 0)  # 11:40 PM

        if checkin_date == getdate(today()):
            if current_datetime.time() < cutoff_time:
                frappe.log_error(
                    title="Auto Close Skipped",
                    message=f"Time check failed. Current: {current_datetime.strftime('%H:%M')}, Cutoff: {cutoff_time.strftime('%H:%M')}"
                )
                return

        checkin_start_date = datetime.combine(checkin_date, time_class(0, 0, 0))
        checkin_end_date = checkin_start_date + timedelta(days=1)

        unclosed_logs = _get_unclosed_logs(checkin_start_date, checkin_end_date)

        if not unclosed_logs:
            frappe.log_error(
                title="Auto Close - No Data",
                message=f"No unclosed check-ins found for {checkin_date}"
            )
            return

        result = _close_log(unclosed_logs, checkin_date)

        frappe.log_error(
            title="Auto Close - Success",
            message=f"Date: {checkin_date}\nEmployees auto-closed: {', '.join(result.get('employees', []))}"
        )

    except Exception as e:
        frappe.log_error(
            title="Auto Close - Critical Error",
            message=str(e)
        )
