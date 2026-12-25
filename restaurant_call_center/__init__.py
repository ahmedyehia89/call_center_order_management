# -*- coding: utf-8 -*-
import secrets

from . import models
from . import wizards
from . import controllers


def post_init_hook(env):
    """Generate the webhook token on first install."""
    params = env['ir.config_parameter'].sudo()
    if not params.get_str('call_center.webhook_token', ''):
        params.set_str('call_center.webhook_token', secrets.token_urlsafe(32))
    product = env.ref('restaurant_call_center.product_delivery_fee', raise_if_not_found=False)
    if product:
        params.set_param('call_center.delivery_product_id', str(product.id))
