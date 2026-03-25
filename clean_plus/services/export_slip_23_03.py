import frappe
from frappe.utils import flt
from frappe.utils.pdf import get_pdf


@frappe.whitelist(allow_guest=True)
def export_employee_slips_pdf(from_date=None, to_date=None):   
    try:
        # 0. PRE-FETCH: Component Name Map (Name -> Print Name)
        component_map = get_component_name_map()

        # 1. Fetch all slips in the range
        slips = frappe.get_all(
                "Salary Slip",
                filters={
                    "start_date": [">=", from_date],
                    "end_date": ["<=", to_date]},
                fields=["name", "employee", "company", "employee_name", "start_date", "end_date", "salary_structure", "posting_date"],
                order_by="employee")

        # 2. Initialize Result Storage (Dictionary with Employee ID as key)
        employee_data = {}

        for slip in slips:
            # Initialize the key if it doesn't exist
            if slip.employee not in employee_data:
                employee_data[slip.employee] = []

            # --- Part A: Allocated Salary Components (Structure Assignment) ---
            assignment = frappe.db.sql("""
                SELECT * FROM `tabSalary Structure Assignment`
                WHERE employee = %s AND salary_structure = %s
                AND from_date <= %s AND docstatus=1                                     
                ORDER BY from_date DESC LIMIT 1
                """, (slip.employee, slip.salary_structure, slip.posting_date or slip.start_date,), as_dict=True)

            assignment_data = assignment[0] if assignment else {}
            assigned_salary_components = {}

            if assignment_data:
                # Get the DocType definition
                meta = frappe.get_meta("Salary Structure Assignment")
                
                # Dynamically find all numeric fields (Currency or Float)
                numeric_fields = [df.fieldname for df in meta.fields 
                                  if df.fieldtype in ["Currency", "Float"]]

                # Loop through the dynamic list and fetch values
                for fieldname in numeric_fields:
                    val = assignment_data.get(fieldname)
                    
                    if val and flt(val) > 0:
                        assigned_salary_components[fieldname] = flt(val)

            # --- Part B: Fetch Full Slip Details ---
            slip_doc = frappe.get_doc("Salary Slip", slip.name)
            
            # --- Part C: Actual Earnings (Apply Print Name Map) ---
            actual_earnings = []
            for earning in slip_doc.earnings:
                if earning.abbr and earning.abbr not in ["Employer_ESI", "Employer_PF"]:
                    
                    # Resolve Name: Use Map, fallback to standard component name
                    display_name = component_map.get(earning.salary_component, earning.salary_component)
                    
                    actual_earnings.append({
                        "component": display_name,
                        "abbr": earning.abbr,
                        "amount": flt(earning.amount)
                    })


            # --- Part D: Actual Deductions (Apply Print Name Map) ---
            actual_deductions = []
            for deduction in slip_doc.deductions:
                
                # Resolve Name: Use Map, fallback to standard component name
                display_name = component_map.get(deduction.salary_component, deduction.salary_component)

                actual_deductions.append({
                    "component": display_name,
                    "abbr": deduction.abbr,
                    "amount": flt(deduction.amount)
                })

            # --- Part E: Overtime Data ---
            overtime_worked = slip_doc.custom_total_overtime_worked or ""
            overtime_hours = flt(slip_doc.custom_total_overtime_in_hours or 0)

            # --- Part F: Payment Day Calculations & Summaries ---
            slip_details = {
                "slip_id": slip.name,
                "employee_id": slip.employee,
                "company": slip.company,
                "employee_name": slip.employee_name,
                "posting_date": slip.posting_date,
                "start_date": slip.start_date,
                "end_date": slip.end_date,
                "salary_structure": slip.salary_structure,
                "assignment_data": assignment_data,
                "allocated_components": assigned_salary_components,
                "actual_earnings_details": actual_earnings,
                "actual_deductions_details": actual_deductions,

                # Overtime Data
                "overtime_worked": overtime_worked,
                "overtime_hours": overtime_hours,

                # Payment Day Summary (mini table)
                "working_days": flt(slip_doc.total_working_days or 0),
                "payment_days": flt(slip_doc.payment_days or 0),

                # Payroll Data (formula inputs)
                "calculation_working_days": slip_doc.calculation_working_days or 0,
                "leave_without_pay": flt(slip_doc.leave_without_pay or 0),
                "absent_days": flt(slip_doc.absent_days or 0),
                "half_days_in_period": flt(slip_doc.half_days_in_period or 0),
                "paid_leaves_in_period": flt(slip_doc.paid_leaves_in_period or 0),
                "threshold_for_leaves": slip_doc.threshold_for_leaves or 0,
                "max_working_hours": slip_doc.max_working_hours or 0,
                "payable_overtime_days": slip_doc.payable_overtime_days or 0,

                # Summary Totals
                "gross_pay": flt(slip_doc.gross_pay),
                "total_deduction": flt(slip_doc.total_deduction),
                "net_pay": flt(slip_doc.net_pay),
                "rounded_total": flt(slip_doc.rounded_total)
            }

            employee_data[slip.employee].append(slip_details)
        
        # Convert to PDF using Frappe's built-in PDF generator
        pdf_bytes = convert_employee_data_to_pdf(employee_data)
        
        # Set response headers for PDF download
        frappe.local.response.filename = f"salary_slips_{from_date}_to_{to_date}.pdf"
        frappe.local.response.filecontent = pdf_bytes
        frappe.local.response.type = "pdf"

    except Exception as e:
        frappe.log_error(f"Error in export_employee_slips_pdf: {str(e)}")
        return {"status": "error", "message": str(e)}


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


def generate_slip_html(slip_details):
    """
    Takes one slip's data and converts it to formatted HTML.
    Updated for 2-slips-per-page layout.
    """

    # --- 1. Extract data from slip_details ---
    employee_name = slip_details.get("employee_name", "")
    employee_id = slip_details.get("employee_id", "")
    company = slip_details.get("company", "")
    allocated_components = slip_details.get("allocated_components", {})
    actual_earnings = slip_details.get("actual_earnings_details", [])
    actual_deductions = slip_details.get("actual_deductions_details", [])
    
    # Overtime data
    overtime_worked = slip_details.get("overtime_worked", "")
    overtime_hours = slip_details.get("overtime_hours", 0)
    payable_overtime_days = slip_details.get("payable_overtime_days", 0)

    # Payment Day Summary (mini table)
    working_days = slip_details.get("working_days", 0)
    payment_days = slip_details.get("payment_days", 0)

    # Payroll Data (formula inputs)
    calculation_working_days = slip_details.get("calculation_working_days", 0)
    leave_without_pay = slip_details.get("leave_without_pay", 0)
    absent_days = slip_details.get("absent_days", 0)
    half_days_in_period = slip_details.get("half_days_in_period", 0)
    paid_leaves_in_period = slip_details.get("paid_leaves_in_period", 0)
    threshold_for_leaves = slip_details.get("threshold_for_leaves", 0)
    max_working_hours = slip_details.get("max_working_hours", 0)
    
    # Totals
    gross_pay = slip_details.get("gross_pay", 0)
    total_deduction = slip_details.get("total_deduction", 0)
    net_pay = slip_details.get("net_pay", 0)
    rounded_total = slip_details.get("rounded_total", 0)
    
    # --- 2. Start building HTML ---
    # Wrapped in slip-container for height control
    html = f"""
    <div class="slip-container">
        <div class="employee-header">
            <div id="employee-name">{employee_id} - {employee_name}</div>
            <div id="company-name">{company}</div>
        </div>
    """
    
    # --- 3. SIDE-BY-SIDE: Left = Salary Structure + Payment Summary | Right = Payroll Data ---
    html += """
        <div class="two-column-row">
            <div class="column-left">
                <h3>Salary Structure</h3>
                <table class="data-table">
                    <thead>
                        <tr>
                            <th>Component</th>
                            <th class="amount-col">Amount</th>
                        </tr>
                    </thead>
                    <tbody>
    """

    # Loop through allocated components — single value per row in left col
    for fieldname, amount in allocated_components.items():
        component_label = fieldname.replace("_", " ").title()
        html += f"""
                        <tr>
                            <td>{component_label}</td>
                            <td class="amount-col">{amount:.2f}</td>
                        </tr>
        """

    html += f"""
                    </tbody>
                </table>

                <h3>Payment Summary</h3>
                <table class="data-table">
                    <thead>
                        <tr>
                            <th>Particulars</th>
                            <th class="amount-col">Days</th>
                        </tr>
                    </thead>
                    <tbody>
                        <tr>
                            <td>Working Days</td>
                            <td class="amount-col">{working_days:.2f}</td>
                        </tr>
                        <tr>
                            <td><strong>Payment Days</strong></td>
                            <td class="amount-col"><strong>{payment_days:.2f}</strong></td>
                        </tr>
                    </tbody>
                </table>
            </div>

            <div class="column-right">
                <h3>Payroll Data</h3>
                <table class="data-table">
                    <thead>
                        <tr>
                            <th>Particulars</th>
                            <th class="amount-col">Value</th>
                        </tr>
                    </thead>
                    <tbody>
    """

    # --- Payroll Data rows (Payable OT Days removed from here) ---
    payroll_rows = [
        ("Calculation Working Days", calculation_working_days),
        ("Leave Without Pay",        leave_without_pay),
        ("Absent Days",              absent_days),
        ("Half Days",                half_days_in_period),
        ("Paid Leaves",              paid_leaves_in_period),
        ("Threshold for Leaves",     threshold_for_leaves),
        ("Max Working Hours",        max_working_hours),
    ]

    for label, val in payroll_rows:
        html += f"""
                        <tr>
                            <td>{label}</td>
                            <td class="amount-col">{val}</td>
                        </tr>
        """

    html += """
                    </tbody>
                </table>
            </div>
        </div>
    """

    # --- 4. OVERTIME SECTION (Conditional) ---
    # Now also checks payable_overtime_days so section shows if any OT data exists
    if overtime_worked or overtime_hours > 0 or payable_overtime_days > 0:
        html += """
        <div class="overtime-section">
            <h3>Overtime Details</h3>
            <table class="data-table">
                <thead>
                    <tr>
                        <th>Particulars</th>
                        <th class="amount-col">Value</th>
                    </tr>
                </thead>
                <tbody>
        """
        
        html += f"""
                    <tr>
                        <td>Total Overtime Worked</td>
                        <td class="amount-col">{overtime_worked}</td>
                    </tr>
                    <tr>
                        <td>Total Overtime Hours</td>
                        <td class="amount-col">{overtime_hours:.3f}</td>
                    </tr>
                    <tr>
                        <td>Payable OT Days</td>
                        <td class="amount-col">{payable_overtime_days}</td>
                    </tr>
        """
        
        html += """
                </tbody>
            </table>
        </div>
        """
    
    # --- 5. SECOND ROW: Earnings (Left) and Deductions (Right) ---
    html += """
        <div class="two-column-row">
            <div class="column-left">
                <h3>Earnings</h3>
                <table class="data-table">
                    <thead>
                        <tr>
                            <th>Component</th>
                            <th class="amount-col">Amount</th>
                        </tr>
                    </thead>
                    <tbody>
    """
    
    # Loop through earnings
    for earning in actual_earnings:
        component = earning.get("component", "")
        amount = earning.get("amount", 0)
        html += f"""
                        <tr>
                            <td>{component}</td>
                            <td class="amount-col">{amount:.2f}</td>
                        </tr>
        """
    
    # Total Earnings Row
    html += f"""
                        <tr class="total-row">
                            <td><strong>Total Earnings</strong></td>
                            <td class="amount-col"><strong>{gross_pay:.2f}</strong></td>
                        </tr>
                    </tbody>
                </table>
            </div>
            
            <div class="column-right">
                <h3>Deductions</h3>
                <table class="data-table">
                    <thead>
                        <tr>
                            <th>Component</th>
                            <th class="amount-col">Amount</th>
                        </tr>
                    </thead>
                    <tbody>
    """
    
    # Loop through deductions
    for deduction in actual_deductions:
        component = deduction.get("component", "")
        amount = deduction.get("amount", 0)
        html += f"""
                        <tr>
                            <td>{component}</td>
                            <td class="amount-col">{amount:.2f}</td>
                        </tr>
        """
    
    # Total Deductions Row
    html += f"""
                        <tr class="total-row">
                            <td><strong>Total Deductions</strong></td>
                            <td class="amount-col"><strong>{total_deduction:.2f}</strong></td>
                        </tr>
                    </tbody>
                </table>
            </div>
        </div>
    """
    
    # --- 6. SUMMARY SECTION ---
    html += f"""
        <div class="summary-section">
            <div class="summary-row">
                <span class="summary-label">Gross Pay:</span>
                <span class="summary-value">{gross_pay:.2f}</span>
            </div>
            <div class="summary-row">
                <span class="summary-label">Total Deduction:</span>
                <span class="summary-value">{total_deduction:.2f}</span>
            </div>
            <div class="summary-row">
                <span class="summary-label">Net Pay:</span>
                <span class="summary-value"><strong>{net_pay:.2f}</strong></span>
            </div>
            <div class="summary-row">
                <span class="summary-label">Rounded Total:</span>
                <span class="summary-value"><strong>{rounded_total:.2f}</strong></span>
            </div>
        </div>
        
    </div> """
    
    # NOTE: Page break has been removed from here.
    # It is now handled in the main loop in `convert_employee_data_to_pdf`.
    
    return html


def get_pdf_styles():
    """
    Returns CSS styles for the PDF - Compressed for 2 slips per page
    """
    return """
        <style>
            body {
                font-family: Arial, sans-serif;
                margin: 2px;
                padding: 0px;
                font-size: 12px;
            }
            
            /* Wrapper for a single slip */
            .slip-container {
                padding: 4px 8px;
                height: auto;  /* Changed from 48% - let it flow naturally */
                max-height: 48%;  /* Add constraint */
                box-sizing: border-box;
                display: block;
            }

            .employee-header {
                margin-bottom: 3px;  /* Reduced from 5px */
                padding-bottom: 2px;
                border-bottom: 1px solid #333;
            }

            #employee-name {
                font-size: 16px;  /* Reduced from 18px */
                font-weight: bold;
            }

            #company-name {
                font-size: 13px;  /* Reduced from 14px */
            }
            
            .two-column-row {
                display: table;
                width: 100%;
                margin: 3px 0;  /* Reduced from 5px */
            }
            
            .column-left {
                display: table-cell;
                width: 49%;
                vertical-align: top;
                padding-right: 3px;  /* Reduced from 5px */
            }
            
            .column-right {
                display: table-cell;
                width: 49%;
                vertical-align: top;
                padding-left: 3px;  /* Reduced from 5px */
            }
            
            h3 {
                font-size: 12px;
                margin: 6px 0 3px 0;  /* top gap from prev section, bottom gap before table */
                padding: 2px 0;
                border-bottom: 1px solid #666;
                text-transform: uppercase;
            }
            
            .data-table {
                width: 100%;
                border-collapse: collapse;
                margin: 1px 0;  /* Reduced from 2px */
            }
            
            .data-table th,
            .data-table td {
                padding: 1.5px 3px;  /* Reduced from 2.5px 4.5px */
                border: 1px solid #ddd;
                text-align: left;
                font-size: 11px;  /* Reduced from 12px */
            }

            .data-table thead {
                background-color: #f0f0f0;
            }
            
            .amount-col {
                text-align: right !important;
                width: 70px;  /* Reduced from 80px */
            }
            
            .summary-section {
                margin-top: 3px;  /* Reduced from 5px */
                padding: 3px;  /* Reduced from 5px */
                background-color: #f9f9f9;
                border: 1px solid #333;
            }
            
            .summary-row {
                display: flex;
                justify-content: space-between;
                padding: 0.5px 0;  /* Reduced from 1px */
                font-size: 11px;  /* Reduced from 12px */
            }
            
            .overtime-section {
                margin: 3px 0;  /* Add this to control overtime spacing */
            }

            .full-width-section {
                width: 100%;
                margin: 3px 0;
            }

            .two-col-table {
                width: 100%;
            }

            .two-col-table td,
            .two-col-table th {
                width: 25%;
            }

            /* Visual separator between the two slips */
            .slip-separator {
                width: 100%;
                border-bottom: 2px dashed #999;
                margin: 3px 0;  /* Reduced from 5px */
                height: 1px;
                opacity:0;
            }
            
            .page-break {
                page-break-after: always;
            }
        </style>
    """

def convert_employee_data_to_pdf(employee_data):
    """
    Takes the employee_data dictionary and converts it to PDF
    Groups 2 slips per page.
    """
    
    html_content = """
    <!DOCTYPE html>
    <html>
    <head>
        <meta charset="UTF-8">
        <title>Salary Slips</title>
    """
    
    html_content += get_pdf_styles()
    
    html_content += """
    </head>
    <body>
    """
    
    # 1. Flatten the dictionary into a single list of all slips to print
    all_slips = []
    for emp_id, slips_list in employee_data.items():
        all_slips.extend(slips_list)
        
    # 2. Iterate through the list in steps of 2
    total_slips = len(all_slips)
    
    for i in range(0, total_slips, 2):
        # --- First Slip of the pair ---
        html_content += generate_slip_html(all_slips[i])
        
        # --- Second Slip of the pair (check if it exists) ---
        if i + 1 < total_slips:
            # Add a visual separator line
            html_content += '<div class="slip-separator"></div>'
            html_content += '<div class="slip-separator"></div>'
            html_content += '<div class="slip-separator"></div>'
            # Add the second slip
            html_content += generate_slip_html(all_slips[i+1])
            
        # --- Page Break ---
        # Add a page break only if there are still more slips to come
        if i + 2 < total_slips:
            html_content += '<div class="page-break"></div>'
    
    html_content += """
    </body>
    </html>
    """
    
    pdf_bytes = get_pdf(html_content)

    return pdf_bytes
