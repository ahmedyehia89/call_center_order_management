# -*- coding: utf-8 -*-
{
    'name': 'Restaurant Call Center Order Management',
    'version': '20.0.1.3.0',
    'category': 'Point of Sale',
    'summary': 'Call center console, branch routing, POS/KDS push, complaints and supervisor dashboard for restaurants',
    'description': """
Restaurant Call Center Order Management
=======================================
* Unified agent console (caller lookup, saved addresses, branch-aware menu & cart)
* Smart branch routing with delivery zones, mandatory override reason
* Branch-level stock visibility, product descriptions, payment method, dual notes
* Scheduled orders, dedicated call-center POS registers, queue when no session is open
* Live status tracking, courier details, two-way cancellation with reasons wizard
* Complaints with SLA (kanban/list/form), supervisor dashboard, caller-ID webhook
""",
    'author': 'RTS Egypt',
    'website': 'https://rtstechhub.com',
    'license': 'LGPL-3',
    'depends': [
        'base', 'mail', 'contacts', 'point_of_sale', 'pos_restaurant',
        'hr', 'account', 'stock', 'base_geolocalize',
    ],
    'data': [
        'security/security.xml',
        'security/ir.access.csv',
        'data/ir_sequence_data.xml',
        'data/cancel_reason_data.xml',
        'data/delivery_product_data.xml',
        'data/complaint_type_data.xml',
        'data/ir_cron_data.xml',
        'wizards/payment_wizard_views.xml',
        'report/report_paperformat.xml',
        'report/call_center_receipt.xml',
        'wizards/cancel_wizard_views.xml',
        'wizards/branch_override_wizard_views.xml',
        'views/agent_views.xml',
        'views/cancel_reason_views.xml',
        'views/branch_views.xml',
        'views/order_views.xml',
        'views/call_views.xml',
        'views/complaint_views.xml',
        'views/pos_config_views.xml',
        'views/pos_order_views.xml',
        'views/res_partner_views.xml',
        'views/dashboard_views.xml',
        'views/menus.xml',
    ],
    'assets': {
        'web.assets_backend': [
            'restaurant_call_center/static/src/scss/*.scss',
            'restaurant_call_center/static/src/js/*.js',
            'restaurant_call_center/static/src/xml/*.xml',
        ],
    },
    'post_init_hook': 'post_init_hook',
    'application': True,
    'installable': True,
    'auto_install': False,
}
