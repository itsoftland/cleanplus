import frappe
from frappe.utils import flt
from openpyxl import Workbook
from openpyxl.styles import Font, Alignment, PatternFill, Border, Side
from openpyxl.utils import get_column_letter
import io


@frappe.whitelist(allow_guest=True)
def export_employee_slips_excel(from_date=None, to_date=None):   
    try:
        # 0. PRE-FETCH: Component Name Map (Name -> Print Name)
        component_map = get_component_name_map()

        # 1. Fetch all slips in the date range
        slips = frappe.get_all(
            "Salary Slip",
            filters={
                "start_date": [">=", from_date],
                "end_date": ["<=", to_date]
            },
            fields=["name", "employee", "designation", "employee_name", 
                    "start_date", "end_date", "salary_structure", "posting_date"],
            order_by="employee"
        )

        # 2. Process each slip into a flat row structure
        excel_rows = []
        
        for slip in slips:
            # Get the full salary slip document
            slip_doc = frappe.get_doc("Salary Slip", slip.name)
            
            # Get structure assignment for this slip
            assignment_data = get_structure_assignment(
                slip.employee, 
                slip.salary_structure, 
                slip.posting_date or slip.start_date
            )
            
            # Extract structure values
            structure_basic, structure_hra, structure_sum = get_structure_values(assignment_data)
            
            # Extract actual earnings (Basic and HRA)
            earned_basic, earned_hra, earned_sum = get_earned_values(slip_doc)
            
            # --- NEW: Extract Employer Contributions ---
            employer_pf, employer_esi = get_employer_contributions(slip_doc)
            
            payment_days = flt(slip_doc.payment_days)

            # Extract all deductions (Pass the component map here)
            deductions_dict = get_deductions_dict(slip_doc, component_map)
            total_deductions = flt(slip_doc.total_deduction)
            
            # Calculate net pay
            calculated_net_pay = earned_sum - total_deductions
            
            # Build the row dictionary
            row = {
                'employee_id': slip.employee,
                'employee_name': slip.employee_name,
                'designation': slip.designation,
                'structure_basic': structure_basic,
                'structure_hra': structure_hra,
                'structure_sum': structure_sum,
                'payment_days': payment_days,
                'earned_basic': earned_basic,
                'earned_hra': earned_hra,
                'earned_sum': earned_sum,
                # New fields
                'employer_pf': employer_pf,
                'employer_esi': employer_esi,
                
                'deductions': deductions_dict,
                'total_deductions': total_deductions,
                'net_pay': calculated_net_pay 
            }
            
            excel_rows.append(row)

        # 3. Convert to Excel
        excel_bytes = create_excel_file(excel_rows)
        
        # 4. Set response for file download
        frappe.local.response.filename = f"salary_slips_{from_date}_to_{to_date}.xlsx"
        frappe.local.response.filecontent = excel_bytes
        frappe.local.response.type = "download"

    except Exception as e:
        frappe.log_error(f"Error in export_employee_slips_excel: {str(e)}")
        return {"status": "error", "message": str(e)}


# ============================================================================
# SECTION 2: HELPER FUNCTIONS
# ============================================================================

def get_component_name_map():
    """
    Returns a dictionary mapping internal Component Name to Print Name.
    Logic: If field_print_name exists, use it. Else use name.
    """
    components = frappe.get_all("Salary Component", fields=["name", "field_print_name"])
    
    # Create the map: { "Basic": "Basic Salary", "HRA": "House Rent" }
    mapping = {}
    for c in components:
        # Use field_print_name if it is not None/Empty, otherwise use name
        mapping[c.name] = c.field_print_name if c.field_print_name else c.name
        
    return mapping


def get_structure_assignment(employee, salary_structure, posting_date):
    """
    Fetches the salary structure assignment for an employee
    """
    assignment = frappe.db.sql("""
        SELECT * FROM `tabSalary Structure Assignment`
        WHERE employee = %s 
        AND salary_structure = %s
        AND from_date <= %s 
        AND docstatus = 1                                     
        ORDER BY from_date DESC 
        LIMIT 1
    """, (employee, salary_structure, posting_date), as_dict=True)

    return assignment[0] if assignment else {}


def get_structure_values(assignment_data):
    if not assignment_data:
        return (0, 0, 0)
    
    basic = flt(assignment_data.get('base', 0))
    hra = flt(assignment_data.get('base_hra', 0))
    if hra == 0:
        hra = flt(assignment_data.get('food_allowance', 0))
    
    total = basic + hra
    return (basic, hra, total)


def get_earned_values(slip_doc):
    basic = 0
    hra = 0
    
    # Note: We still match against internal component names here for logic accuracy
    # Display names are handled in the output stages
    for earning in slip_doc.earnings:
        component_name = earning.salary_component.upper()
        if 'BASIC' in component_name:
            basic = flt(earning.amount)
            break
    
    # Find HRA
    for earning in slip_doc.earnings:
        component_name = earning.salary_component.upper()
        if earning.abbr == "HRA" or earning.salary_component == "House Rent Allowance":
            hra = flt(earning.amount)
            break
    
    # Fallback Food Allowance
    if hra == 0:
        for earning in slip_doc.earnings:
            component_name = earning.salary_component.upper()
            if 'FOOD' in component_name and 'ALLOWANCE' in component_name:
                hra = flt(earning.amount)
                break
    
    total = basic + hra
    return (basic, hra, total)


def get_employer_contributions(slip_doc):
    """
    New Helper: Extracts Employer PF and ESI from Earnings table
    """
    pf = 0.0
    esi = 0.0

    for earning in slip_doc.earnings:
        abbr = (earning.abbr or "").upper()
        name = (earning.salary_component or "").upper()
        
        if "EMPLOYER_PF" in abbr or "EMPLOYER - PROVIDENT FUND" in name or "EMPLOYER PF" in name:
            pf = flt(earning.amount)
            
        if "EMPLOYER_ESI" in abbr or "EMPLOYER - EMPLOYEE STATE" in name or "EMPLOYER ESI" in name:
            esi = flt(earning.amount)

    return pf, esi


def get_deductions_dict(slip_doc, component_map):
    """
    Creates dict of {Print Name : Amount}
    """
    deductions = {}
    for deduction in slip_doc.deductions:
        # Get internal name
        internal_name = deduction.salary_component
        
        # Resolve to Print Name (fallback to internal name if not in map)
        display_name = component_map.get(internal_name, internal_name)
        
        amount = flt(deduction.amount)
        deductions[display_name] = amount
        
    return deductions


def create_excel_file(excel_rows):
    """
    Creates Excel file with grouped headers
    """
    
    # 1. Collect all unique deduction components (These are now Print Names)
    all_deduction_components = set()
    for row in excel_rows:
        all_deduction_components.update(row['deductions'].keys())
    
    deduction_columns = sorted(list(all_deduction_components))
    
    # 2. Define individual column headers (Row 2) - ALL AT ONCE
    individual_headers = [
        'Employee ID',
        'Employee Name',
        'Designation',
        'Structure Basic',
        'Structure HRA',
        'Structure Sum',
        'Payment Days',
        'Earned Basic',
        'Earned HRA',
        'Earned Sum'
    ] + deduction_columns + [
        'Total Deductions',
        'Net Earned',
        'Employer PF',
        'Employer ESI'
    ]
    
    # 3. Define group headers with their column spans
    group_headers = [
        ('Employee Details', 3),
        ('Structure Assignment', 3),
        ('Payment Days', 1),
        ('Earned', 2),
        ('Total Earned', 1),
        ('Deductions', len(deduction_columns)),
        ('Total Deductions', 1),
        ('Net Earned', 1),
        ('Employer Contributions', 2)
    ]
    
    # 4. Create workbook
    wb = Workbook()
    ws = wb.active
    ws.title = "Salary Slips"
    
    # 5. Define styles
    group_header_font = Font(bold=True, color="FF0000", size=12)
    group_header_fill = PatternFill(start_color="FFE6E6", end_color="FFE6E6", fill_type="solid")
    group_header_alignment = Alignment(horizontal='center', vertical='center')
    
    individual_header_font = Font(bold=True)
    individual_header_fill = PatternFill(start_color="CCE5FF", end_color="CCE5FF", fill_type="solid")
    individual_header_alignment = Alignment(horizontal='center', vertical='center')
    
    thin_border = Border(
        left=Side(style='thin'),
        right=Side(style='thin'),
        top=Side(style='thin'),
        bottom=Side(style='thin')
    )
    
    # 6. Write GROUP HEADERS (Row 1)
    current_col = 1
    for group_name, col_span in group_headers:
        start_col = current_col
        end_col = current_col + col_span - 1
        
        cell = ws.cell(row=1, column=start_col)
        cell.value = group_name
        cell.font = group_header_font
        cell.fill = group_header_fill
        cell.alignment = group_header_alignment
        cell.border = thin_border
        
        if col_span > 1:
            ws.merge_cells(
                start_row=1, 
                start_column=start_col, 
                end_row=1, 
                end_column=end_col
            )
            
            for col in range(start_col, end_col + 1):
                ws.cell(row=1, column=col).border = thin_border
        
        current_col = end_col + 1
    
    # 7. Write INDIVIDUAL HEADERS (Row 2)
    for col_num, header in enumerate(individual_headers, 1):
        cell = ws.cell(row=2, column=col_num)
        cell.value = header
        cell.font = individual_header_font
        cell.fill = individual_header_fill
        cell.alignment = individual_header_alignment
        cell.border = thin_border
    
    # 8. Write DATA ROWS (starting from Row 3)
    for row_num, row_data in enumerate(excel_rows, 3):
        col_num = 1
        
        # Employee Details
        ws.cell(row=row_num, column=col_num, value=row_data['employee_id']).border = thin_border
        col_num += 1
        ws.cell(row=row_num, column=col_num, value=row_data['employee_name']).border = thin_border
        col_num += 1
        ws.cell(row=row_num, column=col_num, value=row_data['designation']).border = thin_border
        col_num += 1
        
        # Structure Assignment
        ws.cell(row=row_num, column=col_num, value=row_data['structure_basic']).border = thin_border
        col_num += 1
        ws.cell(row=row_num, column=col_num, value=row_data['structure_hra']).border = thin_border
        col_num += 1
        ws.cell(row=row_num, column=col_num, value=row_data['structure_sum']).border = thin_border
        col_num += 1
        
        # Payment Days
        ws.cell(row=row_num, column=col_num, value=row_data['payment_days']).border = thin_border
        col_num += 1
        
        # Earned
        ws.cell(row=row_num, column=col_num, value=row_data['earned_basic']).border = thin_border
        col_num += 1
        ws.cell(row=row_num, column=col_num, value=row_data['earned_hra']).border = thin_border
        col_num += 1
        ws.cell(row=row_num, column=col_num, value=row_data['earned_sum']).border = thin_border
        col_num += 1

        # Deductions
        for deduction_component in deduction_columns:
            amount = row_data['deductions'].get(deduction_component, 0)
            ws.cell(row=row_num, column=col_num, value=amount).border = thin_border
            col_num += 1
        
        # Total Deductions
        ws.cell(row=row_num, column=col_num, value=row_data['total_deductions']).border = thin_border
        col_num += 1
        
        # Net Earned
        ws.cell(row=row_num, column=col_num, value=row_data['net_pay']).border = thin_border
        col_num += 1

        # --- Employer Contributions (MOVED TO LAST) ---
        ws.cell(row=row_num, column=col_num, value=row_data['employer_pf']).border = thin_border
        col_num += 1
        ws.cell(row=row_num, column=col_num, value=row_data['employer_esi']).border = thin_border
        col_num += 1
    
    # 9. Final Adjustments
    ws.row_dimensions[1].height = 25
    ws.row_dimensions[2].height = 20
    
    # Auto-adjust column widths
    for col_idx in range(1, len(individual_headers) + 1):
        max_length = 0
        column_letter = get_column_letter(col_idx)
        
        header_cell = ws.cell(row=2, column=col_idx)
        if header_cell.value:
            max_length = len(str(header_cell.value))
        
        for row_idx in range(3, ws.max_row + 1):
            cell_value = ws.cell(row=row_idx, column=col_idx).value
            if cell_value:
                try:
                    cell_length = len(str(cell_value))
                    if cell_length > max_length:
                        max_length = cell_length
                except:
                    pass
        
        adjusted_width = max(10, min(max_length + 2, 50))
        ws.column_dimensions[column_letter].width = adjusted_width
    
    ws.freeze_panes = 'A3'
    
    # Convert to bytes
    output = io.BytesIO()
    wb.save(output)
    excel_bytes = output.getvalue()
    
    return excel_bytes
