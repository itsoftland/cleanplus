import io
import frappe
from frappe import _
from frappe.utils import flt
from openpyxl import Workbook
from frappe.utils.pdf import get_pdf
from openpyxl.utils import get_column_letter
from openpyxl.styles import Font, Alignment, PatternFill, Border, Side
import clean_plus.services.export_slip     as export_pdf
import clean_plus.services.export_pf       as pf_export
import clean_plus.services.export_allowance as allowance_export   # <-- new import


@frappe.whitelist()
def export_options(from_date, to_date, verification_status):
    """
    Main API endpoint that routes to the appropriate function
    based on the verification_status value from the dialog.
    """
    try:
        if verification_status == "pdf":
            return export_pdf.export_employee_slips_pdf(from_date, to_date)

        elif verification_status == "excel":
            return pf_export.export_employee_slips_excel(from_date, to_date)

        elif verification_status == "allowance":                            # <-- new route
            return allowance_export.export_allowances_excel(from_date, to_date)

        else:
            frappe.throw(_("Invalid verification status: {}".format(verification_status)))

    except Exception as e:
        frappe.log_error(frappe.get_traceback(), "Export Employee Slips Error")
        frappe.throw(_("Error generating export: {}".format(str(e))))
