"""US-3 profile, US-5 CEFR levels, US-6 daily goal, US-12 native language, US-13 chat words, US-17 level."""

from datetime import timedelta

import pytest
from django.utils import timezone

from chat.llm import build_system_prompt, native_language, offline_reply
from chat.models import Conversation, Message
from progress.services import chat_minutes_today
from srs.models import UserVocabulary
from users.models import Profile
from vocabulary.models import Vocabulary
from vocabulary.placement import QUESTIONS
from vocabulary.wiktionary import cefr_for_rank

from .conftest import PASSWORD

pytestmark = pytest.mark.django_db


# ---- US-3: learning profile ---------------------------------------------------------


def test_profile_keeps_languages_level_and_goal_across_logins(client, user, anon):
    r = client.patch(
        "/api/auth/profile/",
        {"native_language": "ru", "level": "B1", "daily_new_limit": 5, "daily_chat_minutes": 10, "onboarded": True},
        format="json",
    )
    assert r.status_code == 200
    client.post("/api/auth/logout/")
    anon.post("/api/auth/login/", {"email": user.email, "password": PASSWORD}, format="json")
    profile = anon.get("/api/auth/me/").json()["profile"]
    assert (profile["native_language"], profile["target_language"], profile["level"]) == ("ru", "en", "B1")
    assert (profile["daily_new_limit"], profile["daily_chat_minutes"]) == (5, 10)


@pytest.mark.parametrize(
    "field,value", [("level", "C2"), ("level", "Z9"), ("native_language", "de"), ("daily_chat_minutes", 7)]
)
def test_profile_rejects_values_outside_the_lists(client, field, value):
    assert client.patch("/api/auth/profile/", {field: value}, format="json").status_code == 400


# ---- US-5: vocabulary with CEFR levels ------------------------------------------------


def test_at_least_3000_words_with_pos_cefr_and_translation():
    imported = Vocabulary.objects.filter(source="wiktionary")
    assert imported.count() >= 3000
    assert not imported.filter(cefr_level="").exists()
    assert not imported.filter(pos="").exists()
    assert not imported.filter(translation_kk="").exists()
    # Course words take the level of their step.
    assert set(Vocabulary.objects.filter(course_step__number=1).values_list("cefr_level", flat=True)) == {"A1"}


def test_cefr_bands_follow_frequency():
    assert [cefr_for_rank(r) for r in (1, 1000, 1001, 2600, 6000, 20000)] == ["A1", "A1", "A2", "B1", "B2", "C1"]


def test_word_api_shows_the_level(client):
    word = Vocabulary.objects.filter(source="wiktionary").first()
    cards = client.get("/api/srs/today/").json()["new"]
    assert all("cefr_level" in c for c in cards)
    assert word.cefr_level in {"A1", "A2", "B1", "B2", "C1"}


# ---- US-6: daily goal ---------------------------------------------------------------


def _tasks(client):
    return {t["key"]: t for t in client.get("/api/progress/").json()["goal"]["tasks"]}


def test_goal_change_applies_the_same_day(client):
    client.patch("/api/auth/profile/", {"daily_new_limit": 5, "daily_chat_minutes": 5}, format="json")
    tasks = _tasks(client)
    assert tasks["new"]["target"] == 5 and tasks["chat"]["target"] == 5
    client.patch("/api/auth/profile/", {"daily_new_limit": 15, "daily_chat_minutes": 10}, format="json")
    tasks = _tasks(client)
    assert tasks["new"]["target"] == 15 and tasks["chat"]["target"] == 10


def test_words_only_goal_has_no_chat_task(client):
    client.patch("/api/auth/profile/", {"daily_chat_minutes": 0}, format="json")
    assert "chat" not in _tasks(client)


def test_conversation_minutes_are_counted_without_long_pauses(user):
    conv = Conversation.objects.create(user=user, mode="free")
    start = timezone.localtime().replace(hour=12, minute=0, second=0)

    def line(role, minutes):
        m = Message.objects.create(conversation=conv, role=role, text="x")
        Message.objects.filter(pk=m.pk).update(created_at=start + timedelta(minutes=minutes))

    line("assistant", 0)
    line("user", 1)  # 1 min
    line("assistant", 1.1)
    line("user", 2.1)  # 1 min
    line("assistant", 2.2)
    line("user", 40)  # a long pause: at most 2 min
    assert chat_minutes_today(user) == 4


# ---- US-12: explanations in the learner's language ------------------------------------------


def test_learner_block_names_the_native_language():
    system = build_system_prompt(level="A1", native="ru", steps=[], verbs=[], mode="free")
    assert "Native language: Russian." in system and native_language(system) == "ru"
    assert native_language(build_system_prompt(level="A1", steps=[], verbs=[], mode="free")) == "kk"


def test_offline_tutor_explains_in_russian():
    history = [{"role": "assistant", "content": "Hi!"}, {"role": "user", "content": "I buyed a phone."}]
    reply = offline_reply(history, "ru")
    assert reply.corrections and "неправильный глагол" in reply.corrections[0].explanation_kk
    assert offline_reply(history, "kk").corrections[0].explanation_kk.startswith("buy — бұрыс")


def test_russian_chat_end_to_end(client, user, settings):
    settings.ANTHROPIC_API_KEY = ""
    Profile.objects.filter(user=user).update(native_language="ru")
    conv = client.post("/api/chat/conversations/", {"mode": "free"}, format="json").json()
    r = client.post(f"/api/chat/conversations/{conv['id']}/messages/", {"text": "I buyed a car."}, format="json")
    corrections = r.json()["user_message"]["corrections"]
    assert corrections and "в прошедшем времени" in corrections[0]["explanation_kk"]


# ---- US-13: a word saved from the chat comes up in the next session ----------------------------


def test_word_saved_from_chat_is_in_the_next_session(client, user):
    vocab = Vocabulary.objects.filter(source="wiktionary").exclude(course_step__isnull=False).first()
    conv = Conversation.objects.create(user=user, mode="free")
    Message.objects.create(
        conversation=conv, role="assistant", text="x", new_words=[{"word": vocab.word, "translation_kk": "x"}]
    )
    assert client.post("/api/srs/add/", {"word": vocab.word}, format="json").status_code == 201
    review = client.get("/api/srs/today/").json()["review"]
    assert vocab.id in [c["id"] for c in review]
    item = UserVocabulary.objects.get(user=user, vocabulary=vocab)
    assert item.lapses == 0 and item.last_reviewed_at is None  # not reviewed yet: a new card


def test_russian_speaker_cannot_put_a_russian_translation_into_the_shared_dictionary(client, user):
    Profile.objects.filter(user=user).update(native_language="ru")
    conv = Conversation.objects.create(user=user, mode="free")
    Message.objects.create(
        conversation=conv, role="assistant", text="x", new_words=[{"word": "zzyzzx", "translation_kk": "слово"}]
    )
    r = client.post("/api/srs/add/", {"word": "zzyzzx"}, format="json")
    assert r.status_code == 400 and not Vocabulary.objects.filter(word="zzyzzx").exists()


# ---- US-17: the placement test sets the level ------------------------------------------------


def test_placement_through_step_8_sets_a2(client, user):
    answers = [q["answer"] if step <= 8 else "" for step, q in QUESTIONS]
    r = client.post("/api/placement/", {"answers": answers}, format="json").json()
    assert r["level"] == "A2" and Profile.objects.get(user=user).level == "A2"


def test_placement_never_lowers_a_self_assessed_higher_level(client, user):
    Profile.objects.filter(user=user).update(onboarded=True, level="B1")
    client.post("/api/placement/", {"answers": []}, format="json")
    assert Profile.objects.get(user=user).level == "B1"
