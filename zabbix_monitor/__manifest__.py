{
    "name": "Zabbix Monitor",
    "summary": "Application metrics for Zabbix over HTTP or HTTPS",
    "description": "Adds the token-protected address /zabbix_monitor/metrics. "
                   "One code base for Odoo 17, 18, 19 and 20.",
    "version": "1.0.1",
    "category": "Administration",
    "author": "Infrastructure Team",
    "license": "LGPL-3",
    "depends": ["base_setup"],
    "data": ["views/res_config_settings_views.xml"],
    "post_init_hook": "post_init_hook",
    "installable": True,
}
