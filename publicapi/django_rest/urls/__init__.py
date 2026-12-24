from django.urls import path, include

from ..views import attendance_devices
from . import idcards

urlpatterns = [
    path(
        "/subscription-plans", include("publicapi.django_rest.urls.subscription_plan")
    ),
    path("/live-demo", include("publicapi.django_rest.urls.live_demo")),
    path("/categories", include("publicapi.django_rest.urls.categories")),
    path("/attendance-devices/<str:token>/events", attendance_devices.device_events,
         name="public.attendance-device-events"),
    path("/idcards", include("publicapi.django_rest.urls.idcards")),
    path("/idcard-media", include((idcards.media, "idcard-media"))),
]
