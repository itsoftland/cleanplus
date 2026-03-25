import frappe
from frappe.utils import getdate, nowdate
from datetime import date


@frappe.whitelist(allow_guest=True)
def get_all_employees():
    try:
        # gets all employees id and employee_name and return a list of dicts
        all_employees=frappe.get_all(doctype="Employee",filters={"status":"Active"},fields=["name","employee_name"])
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
            entry={"device_id":device_rec.get("serial_number"),
                   "device_location":device_rec.get("location"),
                   "device_db_table":device_rec.get("database_table")}
            device_mappings.append(entry)
        
        return device_mappings

    except Exception as e:
        frappe.log_error("Error in getting device mappings",str(e))
        return []
