import frappe
from frappe.utils import flt
from openpyxl import Workbook
from openpyxl.styles import Font, Alignment, PatternFill, Border, Side
from openpyxl.utils import get_column_letter
import io


# ============================================================================
# SECTION 1: MAIN EXPORT FUNCTION (entry point called from coordinator)
# ============================================================================

@frappe.whitelist(allow_guest=True)
def export_allowances_excel(from_date=None, to_date=None):
    try:
        # Step 1: Fetch all salary slips in date range
        slips = frappe.get_all(
            "Salary Slip",
            filters={
                "start_date": [">=", from_date],
                "end_date":   ["<=", to_date]
            },
            fields=["name", "employee", "employee_name", "designation",
                    "department", "start_date", "end_date", "posting_date"],
            order_by="employee"
        )

        # Step 2: Process each slip into a row dict
        excel_rows = []
        all_allowance_components = set()  # collect unique allowance names across all slips

        for slip in slips:
            slip_doc = frappe.get_doc("Salary Slip", slip.name)

            # Extract allowances (dynamic — whatever exists in this slip)
            allowances_dict = get_allowances(slip_doc)

            # Track all unique allowance component names seen so far
            all_allowance_components.update(allowances_dict.keys())

            # Extract overtime data
            overtime_data = get_overtime_data(slip_doc)

            row = {
                'employee_id':   slip.employee,
                'employee_name': slip.employee_name,
                'designation':   slip.designation,
                'department':    slip.department,
                'payment_days':  flt(slip_doc.payment_days),
                'allowances':    allowances_dict,
                'total_allowances': sum(allowances_dict.values()),
                **overtime_data   # unpacks all overtime fields into the row
            }

            excel_rows.append(row)

        # Step 3: Get print names for all allowance components we collected
        allowance_columns = sorted(list(all_allowance_components))
        print_name_map = get_print_names(allowance_columns)

        # Step 4: Build and return Excel file
        excel_bytes = create_excel_file(excel_rows, allowance_columns, print_name_map)

        frappe.local.response.filename = f"allowances_ot_{from_date}_to_{to_date}.xlsx"
        frappe.local.response.filecontent = excel_bytes
        frappe.local.response.type = "download"

    except Exception as e:
        frappe.log_error(f"Error in export_allowances_excel: {str(e)}")
        return {"status": "error", "message": str(e)}


# ============================================================================
# SECTION 2: DATA EXTRACTION HELPERS
# ============================================================================

def get_allowances(slip_doc):
    """
    Loops through the earnings child table and picks only allowance rows.

    An earning is treated as an allowance if:
    - It is NOT Basic (abbr != 'B' and name doesn't contain 'Basic')
    - It is NOT Overtime Pay (abbr != 'OT')
    - It is NOT an Employer contribution (abbr doesn't start with 'Employer_')
    - do_not_include_in_total == 0  (excludes informational/statistical rows)
    """
    allowances = {}

    for earning in slip_doc.earnings:
        abbr = (earning.abbr or "").strip()
        component = (earning.salary_component or "").strip()

        # Skip Basic
        if abbr == "B" or component.upper() == "BASIC":
            continue

        # Skip Overtime Pay
        if abbr == "OT" or component.upper() == "OVERTIME PAY":
            continue

        # Skip Employer contributions (Employer_PF, Employer_ESI, etc.)
        if abbr.upper().startswith("EMPLOYER_"):
            continue

        # Skip HRA   ← 8 spaces, same as all other comments
        if abbr == "HRA" or component.upper() == "HOUSE RENT ALLOWANCE":
            continue

        # Skip statistical / informational rows not counted in total
        if earning.do_not_include_in_total:
            continue

        allowances[component] = flt(earning.amount)

    return allowances


def get_overtime_data(slip_doc):
    """
    Pulls overtime-related fields from the salary slip.

    - overtime_pay:             the OT earnings row amount
    - total_overtime_worked:    custom_total_overtime_worked  (e.g. "175:13:44")
    - total_overtime_in_hours:  custom_total_overtime_in_hours (float)
    - payable_overtime_days:    payable_overtime_days (string/int field)
    """
    overtime_pay = 0.0

    # Find OT pay amount from earnings child table
    for earning in slip_doc.earnings:
        if (earning.abbr or "").strip() == "OT":
            overtime_pay = flt(earning.amount)
            break

    return {
        'overtime_pay':           overtime_pay,
        'total_overtime_worked':  slip_doc.custom_total_overtime_worked or "0:00:00",
        'total_overtime_in_hours': flt(slip_doc.custom_total_overtime_in_hours),
        'payable_overtime_days':  slip_doc.payable_overtime_days or "0",
    }


def get_print_names(component_names):
    """
    Fetches the field_print_name for each salary component.
    Falls back to the component name itself if print name is blank.

    Returns a dict: { 'Food Allowance': 'Food Allowance', 'HRA': 'House Rent Allowance', ... }
    """
    if not component_names:
        return {}

    components = frappe.get_all(
        "Salary Component",
        filters={"name": ["in", component_names]},
        fields=["name", "field_print_name"]
    )

    return {
        c.name: (c.field_print_name or c.name)
        for c in components
    }


# ============================================================================
# SECTION 3: EXCEL FILE BUILDER
# ============================================================================

def create_excel_file(excel_rows, allowance_columns, print_name_map):
    """
    Builds the Excel workbook with two header rows:
      Row 1 — group headers (merged cells)
      Row 2 — individual column headers
      Row 3+ — data
    """

    wb = Workbook()
    ws = wb.active
    ws.title = "Allowances & Overtime"

    # ---- Define styles ----
    group_font   = Font(bold=True, color="FFFFFF", size=11)
    group_fill   = PatternFill(start_color="2F5496", end_color="2F5496", fill_type="solid")
    group_align  = Alignment(horizontal='center', vertical='center')

    header_font  = Font(bold=True)
    header_fill  = PatternFill(start_color="D9E1F2", end_color="D9E1F2", fill_type="solid")
    header_align = Alignment(horizontal='center', vertical='center', wrap_text=True)

    thin_border = Border(
        left=Side(style='thin'), right=Side(style='thin'),
        top=Side(style='thin'),  bottom=Side(style='thin')
    )

    # ---- Define group header spans ----
    # Each tuple: (group label, number of columns it spans)
    group_headers = [
        ("Employee Details",  4),                       # ID, Name, Designation, Department
        ("Payment Days",      1),
        ("Allowances",        len(allowance_columns)),  # dynamic
        ("Total Allowances",  1),
        ("Overtime",          4),                       # Pay, Worked, Hours, Days
    ]

    # ---- Define individual column headers (Row 2) ----
    # Employee block
    individual_headers = [
        "Employee ID",
        "Employee Name",
        "Designation",
        "Department",
        "Payment Days",
    ]

    # Allowance columns — use print name for display
    for comp in allowance_columns:
        individual_headers.append(print_name_map.get(comp, comp))

    # Totals + Overtime block
    individual_headers += [
        "Total Allowances",
        "Overtime Pay",
        "Total OT Worked",
        "OT in Hours",
        "Payable OT Days",
    ]

    # ---- Write ROW 1: Group headers ----
    current_col = 1
    for group_label, span in group_headers:
        start_col = current_col
        end_col   = current_col + span - 1

        cell = ws.cell(row=1, column=start_col, value=group_label)
        cell.font      = group_font
        cell.fill      = group_fill
        cell.alignment = group_align
        cell.border    = thin_border

        if span > 1:
            ws.merge_cells(
                start_row=1, start_column=start_col,
                end_row=1,   end_column=end_col
            )
            # Apply border to all merged cells
            for col in range(start_col, end_col + 1):
                ws.cell(row=1, column=col).border = thin_border

        current_col = end_col + 1

    # ---- Write ROW 2: Individual headers ----
    for col_num, header in enumerate(individual_headers, 1):
        cell = ws.cell(row=2, column=col_num, value=header)
        cell.font      = header_font
        cell.fill      = header_fill
        cell.alignment = header_align
        cell.border    = thin_border

    # ---- Write ROW 3+: Data ----
    for row_num, row_data in enumerate(excel_rows, 3):
        col = 1

        # Employee details
        ws.cell(row=row_num, column=col, value=row_data['employee_id']).border       = thin_border; col += 1
        ws.cell(row=row_num, column=col, value=row_data['employee_name']).border     = thin_border; col += 1
        ws.cell(row=row_num, column=col, value=row_data['designation']).border       = thin_border; col += 1
        ws.cell(row=row_num, column=col, value=row_data['department']).border        = thin_border; col += 1

        # Payment days
        ws.cell(row=row_num, column=col, value=row_data['payment_days']).border      = thin_border; col += 1

        # Allowances — one column per component, 0 if missing for this employee
        for comp in allowance_columns:
            amount = row_data['allowances'].get(comp, 0)
            ws.cell(row=row_num, column=col, value=amount).border = thin_border
            col += 1

        # Total allowances
        ws.cell(row=row_num, column=col, value=row_data['total_allowances']).border  = thin_border; col += 1

        # Overtime block
        ws.cell(row=row_num, column=col, value=row_data['overtime_pay']).border           = thin_border; col += 1
        ws.cell(row=row_num, column=col, value=row_data['total_overtime_worked']).border   = thin_border; col += 1
        ws.cell(row=row_num, column=col, value=row_data['total_overtime_in_hours']).border = thin_border; col += 1
        ws.cell(row=row_num, column=col, value=row_data['payable_overtime_days']).border   = thin_border; col += 1

    # ---- Final adjustments ----
    ws.row_dimensions[1].height = 25
    ws.row_dimensions[2].height = 30

    # Auto-fit column widths based on content
    for col_idx in range(1, len(individual_headers) + 1):
        max_len = 0
        col_letter = get_column_letter(col_idx)

        header_val = ws.cell(row=2, column=col_idx).value
        if header_val:
            max_len = len(str(header_val))

        for row_idx in range(3, ws.max_row + 1):
            cell_val = ws.cell(row=row_idx, column=col_idx).value
            if cell_val:
                try:
                    max_len = max(max_len, len(str(cell_val)))
                except:
                    pass

        ws.column_dimensions[col_letter].width = max(12, min(max_len + 2, 40))

    ws.freeze_panes = 'A3'

    # Convert workbook to bytes for download
    output = io.BytesIO()
    wb.save(output)
    return output.getvalue()
