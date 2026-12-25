# -*- coding: utf-8 -*-
import math

from lxml import etree

from odoo import tools

DESCRIPTION_FIELDS = ('public_description', 'description_sale', 'description_pos', 'description')


def haversine_km(lat1, lon1, lat2, lon2):
    """Great-circle distance in kilometres."""
    r = 6371.0088
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dphi = p2 - p1
    dlmb = math.radians(lon2 - lon1)
    a = math.sin(dphi / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dlmb / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def point_in_polygon(lat, lng, polygon):
    """Ray casting; polygon is a list of [lat, lng] pairs."""
    inside = False
    n = len(polygon)
    if n < 3:
        return False
    j = n - 1
    for i in range(n):
        yi, xi = polygon[i]
        yj, xj = polygon[j]
        if (xi > lng) != (xj > lng):
            if lat < (yj - yi) * (lng - xi) / ((xj - xi) or 1e-12) + yi:
                inside = not inside
        j = i
    return inside


def to_plain_text(value):
    if not value:
        return ''
    value = str(value)
    if '<' in value and '>' in value:
        try:
            return tools.html2plaintext(value).strip()
        except (etree.ParserError, ValueError):
            return value.strip()
    return value.strip()


def get_product_description(product):
    """Product description with fallback: public/POS, sales, then internal."""
    for fname in DESCRIPTION_FIELDS:
        if fname in product._fields:
            text = to_plain_text(product[fname])
            if text:
                return text
    return ''


def is_stock_tracked(product):
    if 'is_storable' in product._fields:
        return bool(product.is_storable)
    return getattr(product, 'type', None) == 'product'
