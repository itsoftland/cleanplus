import frappe
import json
from frappe.utils.pdf import get_pdf


@frappe.whitelist()
def print_letter(data):
    try:
        # isinstance cannot be used to compare json. so use try-except instead
        try:
            data_dict = json.loads(data)
        except (TypeError, json.JSONDecodeError):
            data_dict = data 
        
        employee_data={
            "employee_id": "",
            "employee_name": "",
            "department": "",
            "designation": "",
            "cell_number": "",
            "custom_address": "",
            "reason": "",
            "action": "",
            "description": ""
        }

        employee_id=data_dict.get("employee")
        
        employee_data["employee_id"] =employee_id
        employee_data["employee_name"] =data_dict.get("employee_name",'')
        employee_data["department"] =data_dict.get("department",'')
        employee_data["reason"]=data_dict.get("warning_reason",'')
        employee_data["action"]=data_dict.get("action_taken",'')
        employee_data["description"]=data_dict.get("issue_description",'')

        emp = frappe.db.get_value("Employee",{"name": employee_id},
            ["cell_number", "designation", "current_address"],as_dict=True)

        employee_data["cell_number"] = emp.cell_number
        employee_data["designation"] = emp.designation
        employee_data["custom_address"] = emp.current_address

        
        print_lang=data_dict.get("letter_language")

        paths = {"English": "clean_plus/templates/warning_letter_en.html",
                "Malayalam": "clean_plus/templates/warning_letter_ml.html",
                "Hindi": "clean_plus/templates/warning_letter_hn.html",}

        if print_lang:
            template_path = paths.get(print_lang, "clean_plus/templates/warning_letter_en.html")  
        else:
            template_path = "clean_plus/templates/warning_letter_en.html"


        html_template = frappe.render_template(template_path,
                        {"employee_data": employee_data,"logo_url": "/assets/clean_plus/images/cleanplusn.png"})

        # convert to pdf
        pdf = get_pdf(html_template)

        # Return PDF as a downloadable response
        frappe.response.filename = f"Warning Letter-{employee_data.get('employee_name')}.pdf"
        frappe.response.filecontent = pdf
        frappe.response.type = "download"


    except Exception as e:
        frappe.log_error("Error in Printing Letter",str(e))
        return {"error":"Error in Printing Warning letter"}
