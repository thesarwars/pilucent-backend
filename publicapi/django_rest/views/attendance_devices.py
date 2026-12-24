"""Where attendance devices send their events. The secret in the address is
the authentication: these terminals cannot sign a request. A plain view, since
a device's multipart body is for its adapter to read, not for DRF's parsers.

Answers: 404 for an unknown or switched-off address, 400 for a body that is
not the brand's, 200 for everything understood -- heartbeats and door events
included, so the device does not send them again.
"""

import logging

from django.http import JsonResponse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from intakeio.services import devices
from intakeio.services.adapters import Unreadable

logger = logging.getLogger(__name__)


@csrf_exempt
@require_POST
def device_events(request, token):
    device = devices.by_token(token)
    if device is None:
        return JsonResponse({"message": "Unknown device."}, status=404)
    try:
        results = devices.receive(device, request.body, request.content_type or "")
    except Unreadable as exc:
        logger.warning("Attendance device %s sent an unreadable event (%s, %d bytes): %s", device.uid,
                       request.content_type, len(request.body), exc)
        return JsonResponse({"message": str(exc)}, status=400)
    return JsonResponse({"results": results})
