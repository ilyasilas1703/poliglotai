from datetime import timedelta

from django.db.models import F
from django.utils import timezone

from .models import ProgressLog


def log_activity(user, **increments):
    """Adds counters to today's progress_log row, creating it when needed."""
    increments = {k: v for k, v in increments.items() if v}
    if not increments:
        return
    today = timezone.localdate()
    ProgressLog.objects.get_or_create(user=user, date=today)
    ProgressLog.objects.filter(user=user, date=today).update(**{k: F(k) + v for k, v in increments.items()})


# A pause longer than this between two lines of a chat is not counted as conversation time.
CHAT_GAP_CAP_SECONDS = 120
# The learner's first line of a chat counts as this much (reading the tutor's opening and writing).
FIRST_LINE_SECONDS = 30


def chat_minutes_today(user) -> int:
    """Minutes spent in AI conversations today, from the times of the saved lines.

    Each learner line counts the time since the line before it, at most 2 minutes, so a chat left open
    in another tab does not count as talking.
    """
    from chat.models import Message

    start = timezone.make_aware(
        timezone.datetime.combine(timezone.localdate(), timezone.datetime.min.time()),
        timezone.get_current_timezone(),
    )
    rows = (
        Message.objects.filter(conversation__user=user, created_at__gte=start)
        .order_by("conversation_id", "created_at", "id")
        .values_list("conversation_id", "role", "created_at")
    )
    seconds = 0.0
    previous = {}
    for conversation_id, role, created_at in rows:
        before = previous.get(conversation_id)
        if role == "user":
            gap = (created_at - before).total_seconds() if before else FIRST_LINE_SECONDS
            seconds += min(max(gap, 0), CHAT_GAP_CAP_SECONDS)
        previous[conversation_id] = created_at
    return int(seconds // 60)


def streak_days(user) -> int:
    """Consecutive active days ending today (or yesterday, if today has no activity yet)."""
    dates = set(ProgressLog.objects.filter(user=user).values_list("date", flat=True))
    day = timezone.localdate()
    if day not in dates:
        day -= timedelta(days=1)
    count = 0
    while day in dates:
        count += 1
        day -= timedelta(days=1)
    return count
