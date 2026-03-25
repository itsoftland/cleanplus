import frappe
from frappe import _

@frappe.whitelist(allow_guest=True)
def check_health():
    """
    Health check endpoint that verifies:
    1. Web server is running (implicit - if this runs, web server is up)
    2. Database connection is working (explicit test)
    
    Returns:
        dict: {
            "status": "ok" | "error",
            "database": "connected" | "failed",
            "message": "description"
        }
    """
    try:
        # Test actual database connectivity with a simple query
        # This will fail if database connection is lost
        frappe.db.sql("SELECT 1", as_dict=True)
        
        # If we reach here, database is working
        return {
            "status": "ok",
            "database": "connected",
            "message": "System healthy - database connection verified"
        }
        
    except Exception as e:
        # Database connection failed
        frappe.log_error(
            title="Health Check Failed",
            message=f"Database connection error: {str(e)}"
        )
        
        return {
            "status": "error",
            "database": "failed",
            "message": f"Database connection failed: {str(e)}"
        }
