import frappe
from frappe.utils import nowtime, nowdate,now
from datetime import datetime
import json

@frappe.whitelist(allow_guest=True)
def get_all_employees():
    try:
        grades_list=frappe.db.get_value(doctype="Attendance Display Config",fieldname="employee_grades")
        if grades_list:
            grades_list=json.loads(grades_list)
        # gets all employees id and employee_name and return a list of dicts
        all_employees=frappe.get_all(doctype="Employee",filters=[["status","=","Active"]],fields=["name","attendance_device_id","employee_name"])
        return all_employees
    except Exception as e:
        frappe.log_error("Error in getting all employees",str(e))
        return []


@frappe.whitelist(allow_guest=True)
def get_all_device_mappings():
    try:
        # get all device mappings(id and location)
        device_doc = frappe.get_single("Biometric Device Mapping")
        device_mappings=[]

        for device_rec in device_doc.table_sgvh:
            entry={"device_id":device_rec.get("serial_number"),"device_shorthand":device_rec.get("device_shorthand")}
            device_mappings.append(entry)

        return device_mappings

    except Exception as e:
        frappe.log_error("Error in getting device mappings",str(e))
        return []


@frappe.whitelist(allow_guest=True)
def get_current_datetime():
    
    now = datetime.now()
    return {
        "date": now.strftime("%Y-%m-%d"),
        "time": now.strftime("%H:%M:%S"),
        "datetime": now.strftime("%Y-%m-%d %H:%M:%S")
    }


@frappe.whitelist(allow_guest=True)
def get_display_config():
    try:
        config_values=(frappe.get_single(doctype="Attendance Display Config")).as_dict()
        configs={
            "rows":int(config_values.rows) if isinstance(config_values.rows,str) else config_values.rows,
            "columns":int(config_values.columns) if isinstance(config_values.columns,str) else config_values.columns,
            "font_size":int(config_values.font_size) if isinstance(config_values.font_size,str) else config_values.font_size,
            "display_mode":config_values.display_mode,
            "default_background_color":config_values.default_color,
            "checkin_color":config_values.checkin_color,
            "serial_number":config_values.serial_number,
            "sort_order":int(config_values.sort_order) if isinstance(config_values.sort_order,str) else config_values.sort_order
        }

        return configs
    except Exception as e:
        frappe.log_error("Error in fetching display config",str(e))
        return {}
