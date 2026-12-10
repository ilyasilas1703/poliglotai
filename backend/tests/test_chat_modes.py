"""The three chat modes are three different lessons (offline tutor, no API key)."""

import pytest

from chat.llm import BUILDER_TASKS, build_system_prompt, lesson_mode

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def offline(settings):
    settings.GEMINI_API_KEY = ""
    settings.ANTHROPIC_API_KEY = ""
    settings.CHAT_DAILY_LIMIT = 100


def _start(client, mode, **extra):
    r = client.post("/api/chat/conversations/", {"mode": mode, **extra}, format="json")
    assert r.status_code == 201, r.content
    return r.json()


def _say(client, conv, text):
    r = client.post(f"/api/chat/conversations/{conv['id']}/messages/", {"text": text}, format="json")
    assert r.status_code in (200, 201), r.content
    return r.json()


def test_each_mode_has_its_own_rules():
    prompts = {m: build_system_prompt(level="A1", steps=[], verbs=[], mode=m) for m in ("dialog", "builder", "free")}
    assert len(set(prompts.values())) == 3
    assert {m: lesson_mode(p) for m, p in prompts.items()} == {"dialog": "dialog", "builder": "builder", "free": "free"}


def test_builder_gives_numbered_tasks_with_a_frame(client):
    conv = _start(client, "builder")
    first = conv["messages"][0]
    assert first["text"].startswith("Task 1:")
    assert "___" in first["hint_en"]


def test_builder_ends_after_its_last_task(client):
    conv = _start(client, "builder")
    for _ in range(BUILDER_TASKS):
        _say(client, conv, "I bought bread yesterday.")
    assert client.get(f"/api/chat/conversations/{conv['id']}/").json()["finished"] is True


def test_free_talk_never_ends_and_gives_no_template(client):
    conv = _start(client, "free")
    for _ in range(10):
        _say(client, conv, "I like football.")
    state = client.get(f"/api/chat/conversations/{conv['id']}/").json()
    assert state["finished"] is False
    assert all(m["hint_en"] == "" for m in state["messages"] if m["role"] == "assistant")
