"""The hourly reminders, run from outside: Render's free plan has no cron and puts the site to sleep.

A scheduler (the GitHub Actions workflow reminders.yml) calls POST /api/internal/send-reminders/ every hour
with "Authorization: Bearer <CRON_SECRET>". Without CRON_SECRET the address does not exist.
"""

import hmac
import logging

from django.conf import settings
from django.http import Http404, JsonResponse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from .reminders import send_due, send_weekly

logger = logging.getLogger(__name__)


@csrf_exempt
@require_POST
def send_reminders(request):
    secret = settings.CRON_SECRET
    if not secret:
        raise Http404
    given = request.headers.get("Authorization", "").removeprefix("Bearer ").strip()
    if not hmac.compare_digest(given.encode(), secret.encode()):
        return JsonResponse({"detail": "forbidden"}, status=403)
    result = {"reminders": send_due(), "weekly": send_weekly()}
    logger.info("Cron reminders: %s", result)
    return JsonResponse(result)
