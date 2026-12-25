import secrets

from . import collector, controllers, models, stats
from .compat import TOKEN_KEY, get_param, set_param


def new_token(env):
    """Replace the access token, save it and return it. For use in odoo-bin shell."""
    token = secrets.token_urlsafe(32)
    set_param(env, TOKEN_KEY, token)
    env.cr.commit()
    if hasattr(env.registry, "signal_changes"):     # Odoo 20 does this in commit
        env.registry.signal_changes()
    return token


def post_init_hook(env):
    """Create a random token, so the address is never open without one."""
    if not get_param(env, TOKEN_KEY):
        set_param(env, TOKEN_KEY, secrets.token_urlsafe(32))
