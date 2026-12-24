from django.urls import path

from ..views import pos as v

urlpatterns = [
    path(r"", v.PosCounterView.as_view(), name="weapi.pos-counter"),
    path(r"/scan", v.PosScan.as_view(), name="weapi.pos-scan"),
    path(r"/customers", v.PosCustomers.as_view(), name="weapi.pos-customers"),
    path(r"/checkout", v.PosCheckout.as_view(), name="weapi.pos-checkout"),
    path(r"/sales", v.PosSales.as_view(), name="weapi.pos-sales"),
    path(r"/parked", v.PosParked.as_view(), name="weapi.pos-parked"),
    path(r"/parked/<uuid:uid>", v.PosParkedOne.as_view(), name="weapi.pos-parked-one"),
]
