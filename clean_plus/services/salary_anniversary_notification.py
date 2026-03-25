import frappe
from frappe.utils import getdate, nowdate
from datetime import date


# Handle leap years safely when replacing year.
def _safe_replace_year(d: date, year: int) -> date:
    try:
        return d.replace(year=year)
    except ValueError:
        # Feb 29 doesn't exist in non-leap years, use Feb 28
        return d.replace(year=year, day=28)


def _create_notification_message(emp_review_data):
    
    employee_name = emp_review_data.get('employee_name') or emp_review_data['employee']
    employee_id = emp_review_data['employee']
    anniversary = emp_review_data['sal_anniv_date'].strftime('%d-%m-%Y')
    last_update = emp_review_data['last_salary_update'].strftime('%d-%m-%Y')
    assignment_name = emp_review_data['last_assignment_name']

    # Build the simple message
    message = f"""
    <div style="font-family: Arial, sans-serif; font-size: 14px; line-height: 1.6;">
        <h3 style="color: #333;">Salary Review Required</h3>
        
        <p>
            <strong>Employee:</strong> {employee_name} ({employee_id})<br>
            <strong>Anniversary:</strong> {anniversary}<br>
            <strong>Last Salary Update:</strong> {last_update}
        </p>
        
        <p>Please review the employee's salary structure.</p>
        
        <div style="margin-top: 20px;">
            <a href="/app/salary-structure-assignment/{assignment_name}" 
               style="display: inline-block; padding: 10px 15px; background-color: #0066cc; 
                      color: white; text-decoration: none; border-radius: 5px;">
                View Last Assignment
            </a>
            
            <a href="/app/employee/{employee_id}" 
               style="display: inline-block; padding: 10px 15px; background-color: #5cb85c; 
                      color: white; text-decoration: none; border-radius: 5px; margin-left: 10px;">
                View Employee
            </a>
        </div>
    </div>
    """

    return message



def _send_notification_to_user(recipient_user_id, emp_review_data):

    last_assignment_name = emp_review_data['last_assignment_name'] 
    
    subject = f"Salary Review Required - {emp_review_data.get('employee_name') or emp_review_data['employee']}"
    message = _create_notification_message(emp_review_data)

    try:
        # Create Notification Log with link to Salary Structure Assignment
        notification_doc = frappe.get_doc({
            "doctype": "Notification Log",
            "subject": subject,
            "email_content": message,
            "for_user": recipient_user_id,
            "type": "Alert",
            "document_type": "Salary Structure Assignment",  
            "document_name": last_assignment_name,
            "from_user": "Administrator",
            "read": 0
        })
        notification_doc.insert(ignore_permissions=True)
        
        # Trigger real-time notification
        frappe.publish_realtime(
            event='notification',
            message={
                'type': 'alert',
                'message': subject,
                'indicator': 'orange',
                'read': 0
            },
            user=recipient_user_id,
            after_commit=True
        )
        
        frappe.db.commit()
        
        print(f"✓ Notification sent to {recipient_user_id} → Opens {last_assignment_name}")
        
    except Exception as e:
        frappe.log_error(
            title=f"Salary Review Notification Failed: {emp_review_data.get('employee_name') or emp_review_data['employee']}",
            message=f"Error: {str(e)}\nRecipient: {recipient_user_id}"
        )


# checks if an employee needs review or not
def _check_employee_needs_salary_review(employee):

    today = getdate(nowdate())
    sal_assignment_date = getdate(employee.get("assignment_date"))
    
    # Skip if no date of assignment
    if not sal_assignment_date:
        return None
    
    # Get this year's salary assignment anniversary date
    this_years_anniv = _safe_replace_year(sal_assignment_date, today.year)
    
    # If today is before this year's anniversary, do nothing.
    if today < this_years_anniv:
        return None

    # Today is on or after the anniversary.
    # Check if the last assignment date is *before* this year's anniversary.
    if sal_assignment_date < this_years_anniv:
        
        # Calculate years completed
        years_completed = this_years_anniv.year - sal_assignment_date.year
        
        return {
            'needs_review': True,
            'employee': employee['name'],
            'employee_name': employee["employee_name"],
            'sal_anniv_date': this_years_anniv,  # Use the calculated anniversary
            'years_completed': years_completed,
            'last_salary_update': employee["assignment_date"],
            'last_assignment_name': employee["assignment_name"]
        }
    
    # Last assignment was on or after this year's anniversary, so no review needed
    return None



def _get_notification_recipients():
    # get all recipients
    recipients = frappe.get_all(
        "Employee",
        filters={
            "status": "Active",
            "grade": ["in", ["Admin", "Management"]],
            "user_id": ["!=", ""]
        },
        fields=["name", "user_id", "employee_name"]
    )
    
    # Extract just the user IDs
    recipient_user_ids = [r["user_id"] for r in recipients if r.get("user_id")]
    
    # If no Admin/Management found, notify Administrator
    if not recipient_user_ids:
        recipient_user_ids = ["Administrator"]
        frappe.log_error(
            title="Salary Review: No Recipients Found",
            message="No Admin/Management grade employees found. Defaulting to Administrator."
        )
    
    return recipient_user_ids


def _get_assignment_data():
    query = """
        SELECT 
            em.name,
            em.employee_name,
            sa.name as assignment_name,
            sa.from_date as assignment_date
        FROM `tabEmployee` AS em
        JOIN `tabSalary Structure Assignment` AS sa
            ON em.name = sa.employee
        JOIN (
            SELECT 
                employee,
                MAX(from_date) as latest_from_date
            FROM `tabSalary Structure Assignment`
            WHERE docstatus = 1
            GROUP BY employee
        ) AS latest
            ON sa.employee = latest.employee
            AND sa.from_date = latest.latest_from_date
        WHERE em.status = 'Active'
            AND sa.docstatus = 1
    """

    employee_assignment_data = frappe.db.sql(query, as_dict=True)
    return employee_assignment_data



@frappe.whitelist()
def check_salary_anniversary_and_notify():

    # Get all who will receive notifications
    recipients = _get_notification_recipients()

    # get all employees with id,name,assignment record name and from date
    employee_assignments=_get_assignment_data()

    notifications_sent = 0
    employees_pending_review = []

    for employee in employee_assignments:
        emp_review_data = _check_employee_needs_salary_review(employee)

        if emp_review_data and emp_review_data.get("needs_review"):
            employees_pending_review.append(emp_review_data)

    
    for emp_review_data in employees_pending_review:
        for recipient_id in recipients:
            _send_notification_to_user(recipient_id, emp_review_data)
            notifications_sent += 1


    # Log summary
    if employees_pending_review:
        summary_message = f"""
        Salary Review Notifications Sent
        ---------------------------------
        Employees needing review: {len(employees_pending_review)}
        Total notifications sent: {notifications_sent}
        Recipients: {len(recipients)}
        
        Employees:
        {chr(10).join([f"- {r['employee_name']} ({r['employee']})" 
               for r in employees_pending_review])}
        """
        
        frappe.log_error(
            title="Salary Review: Notifications Sent",
            message=summary_message
        )

        return(f"✓ Sent {notifications_sent} salary review notifications")
    else:
        return("✓ No employees need salary review today")
