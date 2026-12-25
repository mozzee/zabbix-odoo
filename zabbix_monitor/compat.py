"""The few calls that differ between Odoo 17 and 20."""

try:
    from odoo.http import db_list       # noqa: F401
except ImportError:                     # Odoo 20
    from odoo.http.router import db_list   # noqa: F401

TOKEN_KEY = "zabbix_monitor.token"


def get_param(env, key):
    params = env["ir.config_parameter"].sudo()
    if hasattr(params, "get_str"):      # Odoo 20
        return params.get_str(key) or ""
    return params.get_param(key) or ""


def set_param(env, key, value):
    params = env["ir.config_parameter"].sudo()
    if hasattr(params, "set_str"):      # Odoo 20
        params.set_str(key, value)
    else:
        params.set_param(key, value)
