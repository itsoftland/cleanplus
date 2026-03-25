import frappe
from frappe import _

def get_context(context):
    """
    Load site-specific login template based on site_config.json
    """
    # Get the current site name
    site = frappe.local.site
    
    # Get login template from site config
    login_template = frappe.conf.get('login_template', 'default')
    
    # Map template names to file paths
    template_map = {
        'cleanplus': 'templates/login_pages/cleanplus_login.html',
        'shirin_asal': 'templates/login_pages/shirin_asal.html',
        'default': 'templates/login_pages/default_login.html'
    }
    
    # Set the template to use
    context.template = template_map.get(login_template, template_map['default'])
    
    # Load site-specific configurations for customization
    context.logo_url = frappe.conf.get('login_logo_url', '')
    context.site_title = frappe.conf.get('login_site_title', '')
    context.site_subtitle = frappe.conf.get('login_site_subtitle', '')
    context.brand_color = frappe.conf.get('login_brand_color', '')
    
    # Add site name for conditional rendering if needed
    context.site_name = site
    
    return context
