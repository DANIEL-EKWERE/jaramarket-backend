from django.urls import path
from . import rider_views as rv
from . import views as v

urlpatterns = [
    path("orders", v.orders_collection),
    path("orders/<int:order>", v.order_show),
    path("orders/<int:order>/cancel", v.order_cancel),
    path("orders/<int:order>/complete", v.order_mark_completed),
    path("orders/<int:order>/received", v.order_mark_received),
    path("orders/<int:order>/reorder", v.order_reorder),
    path("orders/items/<int:item_id>/replacements", v.order_item_replacements),
    path("orders/items/<int:item_id>/replace", v.order_item_replace),
    path("orders/items/<int:item_id>/forgo", v.order_item_forgo),
    path("vendor/dashboard", v.vendor_dashboard),
    path("vendor/orders", v.vendor_available_orders),
    path("vendor/orders/accepted", v.vendor_my_orders),
    path("vendor/orders/<int:item_id>", v.vendor_order_item),
    path("vendor/orders/item/<int:item_id>/decision", v.vendor_decide),
    path("vendor/orders/item/<int:item_id>/deliver", v.vendor_deliver),
    # ── Rider app (ryda) ──
    path("rider/register", rv.rider_register),
    path("rider/onboarding", rv.rider_onboarding_status),
    path("rider/onboarding/details", rv.rider_onboarding_details),
    path("rider/onboarding/documents", rv.rider_onboarding_document),
    path("rider/onboarding/documents/<int:document_id>/remove",
         rv.rider_onboarding_document_remove),
    path("rider/onboarding/submit", rv.rider_onboarding_submit),
    path("rider/me", rv.rider_me),
    path("rider/online", rv.rider_set_online),
    path("rider/location", rv.rider_update_location),
    path("rider/deliveries/incoming", rv.rider_incoming),
    path("rider/incoming/<int:order_id>/pass", rv.rider_pass_incoming),
    path("rider/deliveries/pool", rv.rider_pool),
    path("rider/deliveries/active", rv.rider_active),
    path("rider/deliveries/history", rv.rider_history),
    path("rider/deliveries/<int:delivery_id>/accept", rv.rider_accept),
    path("rider/deliveries/<int:delivery_id>/pickup", rv.rider_confirm_pickup),
    path("rider/deliveries/<int:delivery_id>/delivered", rv.rider_confirm_delivery),
    path("rider/deliveries/<int:delivery_id>/failed", rv.rider_report_failure),

    path("settings", v.settings_view),
]
