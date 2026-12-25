import hmac
import json

from odoo import SUPERUSER_ID, api, http
from odoo.http import request
from odoo.modules.registry import Registry

from ..collector import collect
from ..compat import TOKEN_KEY, db_list, get_param


def reply(data, status=200):
    return request.make_response(
        json.dumps(data),
        headers=[("Content-Type", "application/json"), ("Cache-Control", "no-store")],
        status=status)


class ZabbixMonitor(http.Controller):

    @http.route("/zabbix_monitor/metrics", type="http", auth="none", methods=["GET"],
                csrf=False, save_session=False)
    def metrics(self, **_params):
        given = request.httprequest.headers.get("X-Zabbix-Token", "")
        if request.db:
            return self._answer(request.env(user=SUPERUSER_ID, su=True), given)

        # Several databases on one address. Odoo 19 and later read this header
        # themselves; Odoo 17 and 18 need this add-on in server_wide_modules.
        name = request.httprequest.headers.get("X-Odoo-Database", "")
        if name and name in db_list(force=True):
            registry = Registry(name)
            if "zabbix_monitor" in registry._init_modules:
                with registry.cursor() as cr:
                    return self._answer(api.Environment(cr, SUPERUSER_ID, {}), given)
        return reply({"error": "access denied"}, 403)

    def _answer(self, env, given):
        token = get_param(env, TOKEN_KEY)
        if not token or not hmac.compare_digest(token.encode(), given.encode()):
            return reply({"error": "access denied"}, 403)
        return reply(collect(env))
