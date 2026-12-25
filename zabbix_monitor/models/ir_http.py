from odoo import models
from odoo.http import request

from .. import stats


class IrHttp(models.AbstractModel):
    _inherit = "ir.http"

    def _register_hook(self):
        result = super()._register_hook()
        stats.watch(self.env.cr.dbname)
        return result

    @classmethod
    def _dispatch(cls, endpoint):
        # stats never raises: a monitoring problem must not break a request.
        ticket = stats.request_start(request)
        try:
            response = super()._dispatch(endpoint)
        except BaseException as exc:
            stats.request_end(ticket, error=exc)
            raise
        stats.request_end(ticket, status=getattr(response, "status_code", 200))
        return response
