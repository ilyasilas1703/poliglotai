"""The Gemini tutor survives an overloaded model: one retry, then the backup model."""

import io
import json
import urllib.error

import pytest

from chat import llm

REPLY = {
    "reply": "Hi! What did you do yesterday?",
    "reply_kk": "Сәлем!",
    "answer_template": "Yesterday I …",
    "learner_correct": None,
    "corrections": [],
    "new_words": [],
    "finished": False,
    "off_topic": False,
}
HISTORY = [{"role": "user", "content": "Hello"}]


def _ok():
    body = {"candidates": [{"content": {"parts": [{"text": json.dumps(REPLY)}]}}]}
    return io.BytesIO(json.dumps(body).encode())


def _sse():
    text = json.dumps(REPLY)
    chunks = [text[:20], text[20:]]
    lines = [f"data: {json.dumps({'candidates': [{'content': {'parts': [{'text': c}]}}]})}\n" for c in chunks]
    return io.BytesIO("".join(lines).encode())


def _error(code):
    return urllib.error.HTTPError("https://x", code, "err", {}, io.BytesIO(b"{}"))


@pytest.fixture
def gemini(settings, monkeypatch):
    settings.GEMINI_API_KEY = "test-key"
    settings.GEMINI_MODEL = "main-model"
    settings.GEMINI_FALLBACK_MODEL = "backup-model"
    monkeypatch.setattr(llm, "GEMINI_RETRY_DELAY", 0)
    calls = []

    def install(*answers):
        queue = list(answers)

        def fake_urlopen(request, timeout):
            calls.append(request.full_url.split("/models/")[1].split(":")[0])
            answer = queue.pop(0)
            if isinstance(answer, Exception):
                raise answer
            return answer

        monkeypatch.setattr(llm.urllib.request, "urlopen", fake_urlopen)
        return calls

    return install


def test_a_503_is_retried_on_the_same_model(gemini):
    calls = gemini(_error(503), _ok())
    assert llm.ask_tutor(system="", history=HISTORY).reply == REPLY["reply"]
    assert calls == ["main-model", "main-model"]


def test_a_model_that_stays_down_hands_over_to_the_backup(gemini):
    calls = gemini(_error(503), _error(503), _ok())
    assert llm.ask_tutor(system="", history=HISTORY).reply == REPLY["reply"]
    assert calls == ["main-model", "main-model", "backup-model"]


def test_out_of_quota_goes_straight_to_the_backup(gemini):
    calls = gemini(_error(429), _ok())
    llm.ask_tutor(system="", history=HISTORY)
    assert calls == ["main-model", "backup-model"]


def test_everything_down_gives_the_unavailable_message(gemini):
    gemini(_error(503), _error(503), _error(503), _error(503))
    with pytest.raises(llm.TutorUnavailable):
        llm.ask_tutor(system="", history=HISTORY)


def test_a_bad_key_is_not_retried(gemini):
    calls = gemini(_error(400))
    with pytest.raises(llm.TutorUnavailable):
        llm.ask_tutor(system="", history=HISTORY)
    assert calls == ["main-model"]


def test_streaming_also_falls_back(gemini):
    calls = gemini(_error(503), _error(503), _sse())
    events = list(llm.stream_tutor(system="", history=HISTORY))
    assert events[-1][0] == "final" and events[-1][1].reply == REPLY["reply"]
    assert any(kind == "reply" for kind, _ in events[:-1])
    assert calls == ["main-model", "main-model", "backup-model"]


def test_no_backup_configured(gemini, settings):
    settings.GEMINI_FALLBACK_MODEL = ""
    calls = gemini(_error(503), _error(503))
    with pytest.raises(llm.TutorUnavailable):
        llm.ask_tutor(system="", history=HISTORY)
    assert calls == ["main-model", "main-model"]


def test_chat_endpoint_answers_through_the_backup(client, gemini):
    gemini(_ok(), _error(503), _error(503), _ok())  # opening line, then the reply via the backup
    conv = client.post("/api/chat/conversations/", {"mode": "free"}, format="json")
    assert conv.status_code == 201
    r = client.post(f"/api/chat/conversations/{conv.json()['id']}/messages/", {"text": "I like tea."}, format="json")
    assert r.status_code == 201


def test_a_list_of_backups_is_tried_in_order_skipping_missing_models(gemini, settings):
    settings.GEMINI_FALLBACK_MODEL = "backup-model, gone-model ,old-model"
    calls = gemini(_error(503), _error(503), _error(503), _error(503), _error(404), _ok())
    assert llm.ask_tutor(system="", history=HISTORY).reply == REPLY["reply"]
    assert calls == ["main-model", "main-model", "backup-model", "backup-model", "gone-model", "old-model"]


def test_the_tries_stop_when_the_time_budget_is_spent(gemini, monkeypatch):
    clock = iter(range(0, 1000, 25))  # every look at the clock: 25 s later
    monkeypatch.setattr(llm.time, "monotonic", lambda: next(clock))
    calls = gemini(_error(503), _error(503), _error(503), _ok())
    with pytest.raises(llm.TutorUnavailable):
        llm.ask_tutor(system="", history=HISTORY)
    assert len(calls) < 4
