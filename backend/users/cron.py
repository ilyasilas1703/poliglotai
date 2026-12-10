"""The hourly reminders, run from outside: Render's free plan has no cron and puts the site to sleep.

A scheduler (the GitHub Actions workflow reminders.yml) calls POST /api/internal/send-reminders/ every hour.

The call can only send what is already due: each learner gets at most one reminder a day (reminder_sent_on)
and one weekly summary (weekly_sent_on), at their own hour. So the address may stay open: a stranger
calling it sends nobody an extra email. It runs at most once per MIN_INTERVAL, which also keeps two calls
from sending the same email twice. With CRON_SECRET set, it also requires "Authorization: Bearer <it>".
"""

import hmac
import logging

from django.conf import settings
from django.core.cache import cache
from django.http import JsonResponse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from .reminders import send_due, send_weekly

logger = logging.getLogger(__name__)

MIN_INTERVAL = 5 * 60  # seconds
LOCK_KEY = "cron:send-reminders"


@csrf_exempt
@require_POST
def send_reminders(request):
    secret = settings.CRON_SECRET
    if secret:
        given = request.headers.get("Authorization", "").removeprefix("Bearer ").strip()
        if not hmac.compare_digest(given.encode(), secret.encode()):
            return JsonResponse({"detail": "forbidden"}, status=403)
    if not cache.add(LOCK_KEY, True, MIN_INTERVAL):
        return JsonResponse({"detail": "ran recently", "reminders": 0, "weekly": 0}, status=429)
    result = {"reminders": send_due(), "weekly": send_weekly()}
    logger.info("Cron reminders: %s", result)
    return JsonResponse(result)
