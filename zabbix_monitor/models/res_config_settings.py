from odoo import fields, models


class ResConfigSettings(models.TransientModel):
    _inherit = "res.config.settings"

    zabbix_monitor_token = fields.Char(
        string="Zabbix token", config_parameter="zabbix_monitor.token")
