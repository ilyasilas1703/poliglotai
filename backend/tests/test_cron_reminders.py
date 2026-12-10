import pytest
from django.core.cache import cache
from django.test import Client

pytestmark = pytest.mark.django_db
URL = "/api/internal/send-reminders/"


@pytest.fixture(autouse=True)
def fake_send(monkeypatch):
    cache.clear()
    monkeypatch.setattr("users.cron.send_due", lambda: 2)
    monkeypatch.setattr("users.cron.send_weekly", lambda: 0)
    yield
    cache.clear()


def test_open_without_a_secret_but_runs_once_per_interval(settings):
    settings.CRON_SECRET = ""
    first = Client().post(URL)
    assert first.status_code == 200
    assert first.json() == {"reminders": 2, "weekly": 0}
    assert Client().post(URL).status_code == 429
    assert Client().get(URL).status_code == 405


def test_with_a_secret_it_must_match(settings):
    settings.CRON_SECRET = "s3cret-value"
    assert Client().post(URL).status_code == 403
    assert Client().post(URL, HTTP_AUTHORIZATION="Bearer wrong").status_code == 403
    assert Client().post(URL, HTTP_AUTHORIZATION="Bearer s3cret-value").status_code == 200
