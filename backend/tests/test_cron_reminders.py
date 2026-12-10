import pytest
from django.test import Client

pytestmark = pytest.mark.django_db
URL = "/api/internal/send-reminders/"


def test_off_without_a_secret(settings):
    settings.CRON_SECRET = ""
    assert Client().post(URL).status_code == 404


def test_needs_the_right_secret(settings):
    settings.CRON_SECRET = "s3cret-value"
    assert Client().post(URL).status_code == 403
    assert Client().post(URL, HTTP_AUTHORIZATION="Bearer wrong").status_code == 403
    assert Client().get(URL, HTTP_AUTHORIZATION="Bearer s3cret-value").status_code == 405


def test_sends_due_reminders(settings, monkeypatch):
    settings.CRON_SECRET = "s3cret-value"
    monkeypatch.setattr("users.cron.send_due", lambda: 2)
    monkeypatch.setattr("users.cron.send_weekly", lambda: 0)
    r = Client().post(URL, HTTP_AUTHORIZATION="Bearer s3cret-value")
    assert r.status_code == 200
    assert r.json() == {"reminders": 2, "weekly": 0}
