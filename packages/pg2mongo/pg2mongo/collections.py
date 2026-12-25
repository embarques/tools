"""
MongoDB collection names and related document field names.

Multi-word names use snake_case to match the database.
"""

# Collections (single-word names stay lowercase without underscores)
BRANCHES = "branches"
CUSTOMERS = "customers"
INVOICES = "invoices"
INVOICE_DETAILS = "invoice_details"
PICKUPS = "pickups"
PREDEFINED_ROUTES = "predefined_routes"
CONTAINERS = "containers"
DELIVERIES = "deliveries"
EMPLOYEES = "employees"
EMPLOYEE_TITLES = "employee_titles"
EMPLOYEE_DEPARTMENTS = "employee_departments"
LEGACY_EMPLOYEE_MAPPINGS = "legacy_employee_id_mappings"
USERS = "users"
COUNTERS = "counters"
ACCOUNTS = "accounts"
CHART_ACCOUNTS = ACCOUNTS
CHART_ACCOUNT_POSTED_FIELD = "hasPostedJournal"
BARCODE_STATUSES = "barcode_statuses"
INCOME_STATEMENTS = "income_statements"
ROLES = "roles"
PERMISSIONS = "permissions"
CITIES = "cities"
INVOICE_DESCRIPTIONS = "invoice_descriptions"
ACTIVITY_LOG = "activity_log"
ACTIVITY_LOGS = ACTIVITY_LOG
JOURNALS = "journals"
BARCODES = "barcodes"

# Invoice document field holding references to invoice_details documents
INVOICE_DETAILS_FIELD = "invoiceDetails"


def qualified(db_name: str, collection: str) -> str:
    """Format ``database.collection`` for log output."""
    return f"{db_name}.{collection}"
