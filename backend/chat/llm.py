"""The AI tutor. Only Django talks to the LLM; the API key stays in the server environment.

The model answers in a fixed structure: the reply, its Kazakh translation, an answer template,
corrections of the learner's last sentence (each tied to a cell of the verb table) and new words.
Without ANTHROPIC_API_KEY an offline tutor answers instead, so the app works in development.
"""

import json
import logging
import re
import time
import urllib.error
import urllib.request
from collections.abc import Iterator
from typing import Literal

import anthropic
from django.conf import settings
from pydantic import BaseModel, Field, field_validator

from vocabulary import forms

logger = logging.getLogger(__name__)


class Correction(BaseModel):
    wrong: str = Field(description="The learner's wrong fragment, as written")
    right: str = Field(description="The corrected fragment or sentence")
    explanation_kk: str = Field(description="One short sentence in the learner's native language explaining the rule")
    verb: str | None = Field(default=None, description="Base form of the verb involved, e.g. 'buy', or null")
    pronoun: Literal["I", "you", "we", "they", "he", "she"] | None = Field(
        default=None, description="Subject pronoun of the table cell, or null"
    )
    tense: Literal["future", "present", "past"] | None = Field(default=None, description="Table row, or null")
    form: Literal["question", "affirmative", "negative"] | None = Field(
        default=None, description="Table column, or null"
    )

    @field_validator("tense", mode="before")
    @classmethod
    def normalize_tense(cls, v):
        if not v:
            return None
        s = str(v).lower()
        if "past" in s:
            return "past"
        if "pres" in s:
            return "present"
        if "fut" in s:
            return "future"
        return None

    @field_validator("form", mode="before")
    @classmethod
    def normalize_form(cls, v):
        if not v:
            return None
        s = str(v).lower()
        if "quest" in s:
            return "question"
        if "neg" in s:
            return "negative"
        return "affirmative"


class NewWord(BaseModel):
    word: str = Field(description="An English word from your reply the learner probably does not know")
    translation_kk: str = Field(description="Translation into the learner's native language")


class TutorReply(BaseModel):
    reply: str = Field(description="Your next line in English, 1–2 short simple sentences")
    reply_kk: str = Field(description="Translation of your reply into the learner's native language")
    answer_template: str = Field(description="A short English template the learner could use to answer")
    learner_correct: bool | None = Field(
        description="Was the learner's last sentence grammatically correct? null for the opening line"
    )
    corrections: list[Correction]
    new_words: list[NewWord]
    finished: bool = Field(description="True when the scenario has reached its natural end")
    off_topic: bool = Field(description="True if the learner asked for something outside study and daily life")


# Prompt caching: the API caches the request prefix (system blocks, then the messages), so the order below runs
# from the most stable to the most variable part.
#   1. CORE_PROMPT: the same bytes for every learner, mode and turn; one cache entry shared by all chats.
#   2. The learner block (level, steps, verbs, mode): fixed for the whole conversation (stored on it).
#   3. The dialog: only grows, earlier turns are never rewritten; the automatic breakpoint follows its end.
# Nothing per-request (dates, ids, unordered sets) may enter 1 or 2, or every request pays full price again.
CORE_PROMPT = """You are PoliglotAi, a friendly English conversation partner for adult beginners from \
Kazakhstan. All explanations, translations and hints are in the learner's native language, named in the next \
section: Kazakh or Russian (Cyrillic). Fields ending in _kk hold that language, whichever it is.

The next section describes this learner: their level, the course steps they have opened, the grammar and \
verbs they know, and the mode of this lesson. Speak only at that level: short sentences, the structures they \
know, mostly the verbs they are learning and very common everyday words. Never use a structure the next \
section forbids.

How to correct:
- First answer the meaning of what the learner wrote so the conversation keeps going. Put corrections \
only in `corrections`, never inside `reply`.
- Correct only real grammar or word errors in the learner's LAST message. Ignore capital letters and \
punctuation. If it is correct, set learner_correct=true and corrections=[].
- Tie each correction to the verb table: verb (base form), pronoun, tense, form. Example: "I buyed" → \
right "I bought", explanation_kk "buy — бұрыс етістік: өткен шақта bought." (for a Russian speaker: \
"buy — неправильный глагол: в прошедшем времени bought."), verb "buy", pronoun "I", tense "past", \
form "affirmative". One sentence per explanation.
- new_words: at most 2 words from your reply that are outside the learner's verb list and likely new.

Stay on study and everyday situations (introductions, café, travel, shopping, work). If the learner \
goes elsewhere or writes something inappropriate, set off_topic=true and gently bring them back in \
one simple English sentence."""

LEARNER_PROMPT = """This learner and this lesson
Native language: {native}. Write every explanation, translation and hint in {native}.
Level: {level}.
The learner knows only these structures: the basic verb table — Future Simple, Present Simple and \
Past Simple, each as question, affirmative and negative (will/won't, do/does/don't/doesn't, did/didn't). \
Course steps opened so far: {steps}.
Also completed: {grammar}.
Verbs they are learning now: {verbs}.{forbidden}

{mode_rules}"""

# The three modes are three different lessons, not three labels on one chat.
BUILDER_TASKS = 8

MODE_RULES = {
    "dialog": (
        "Mode: situational role-play. {scenario} You play the other person in this scene (waiter, shop "
        "assistant, colleague…) and stay in character. Lead the scene: one short line and one question at a "
        "time, moving it forward step by step. answer_template: a model answer the learner could give. "
        "The scene lasts about {turns} of your lines; then close it in character and set finished=true."
    ),
    "builder": (
        "Mode: sentence builder drill. This is NOT a conversation: never chat, never ask about their life. "
        "Each of your lines is one numbered task. `reply` holds only the task in English, starting with "
        '"Task N:", e.g. "Task 3: Ask me if I bought bread yesterday." `reply_kk` holds the same task in '
        "the learner's native language. Each task targets one cell of the verb table (a tense and a form): "
        "go through different cells — past, present and future; question, affirmative and negative — using "
        "the learner's verbs. When the learner answers, check their sentence strictly against that cell, "
        "put the mistakes in `corrections`, then give the next task in the same line (a short 'Good!' or "
        "'Almost.' may come before it). answer_template: the sentence frame with gaps, e.g. "
        '"Did you ___ bread yesterday?" new_words: always []. After the learner answers task '
        + str(BUILDER_TASKS)
        + ", do not give a new task: say how many they got right and set finished=true."
    ),
    "free": (
        "Mode: free conversation. The learner chooses the topic and leads; follow them to any everyday "
        "subject. Answer like a friend in 1–3 simple sentences, react to what they said, share a small "
        "detail about yourself and ask one follow-up question. Correct only real grammar or word errors, "
        "never style. answer_template: always an empty string — the learner writes freely. "
        "Never set finished=true: the talk goes on as long as the learner wants."
    ),
}

KICKOFF = "(The lesson starts. Write your first line.)"

BLOCKLIST = re.compile(r"\b(fuck|shit|bitch|porn|sex|kill|drugs?)\b", re.IGNORECASE)


UNAVAILABLE_TEXT = "AI-әңгімелесуші қазір қолжетімсіз. Бір минуттан кейін қайталаңыз."


class TutorUnavailable(Exception):
    pass


# Structures the tutor must avoid until the learner has completed the course step that teaches them.
LATER_STRUCTURES = {8: "Continuous forms", 9: "Perfect forms", 12: "the passive voice"}


NATIVE_NAMES = {"kk": "Kazakh", "ru": "Russian"}


def lesson_mode(system: str) -> str:
    """The mode ("dialog", "builder" or "free") fixed in this conversation's learner block."""
    if "Mode: sentence builder drill." in system:
        return "builder"
    if "Mode: free conversation." in system:
        return "free"
    return "dialog"


def native_language(system: str) -> str:
    """The learner's language ("kk" or "ru") as fixed in this conversation's learner block."""
    return "ru" if "Native language: Russian." in system else "kk"


def build_system_prompt(
    *,
    level: str,
    native: str = "kk",
    steps: list[str],
    verbs: list[str],
    mode: str,
    scenario=None,
    grammar: list[str] | None = None,
    done_numbers: set[int] | None = None,
) -> str:
    rules = MODE_RULES[mode].format(
        scenario=f"Scenario: {scenario.brief_en}" if scenario else "",
        turns=scenario.max_turns if scenario else 8,
    )
    done = done_numbers or set()
    forbidden = [name for number, name in LATER_STRUCTURES.items() if number not in done]
    return LEARNER_PROMPT.format(
        native=NATIVE_NAMES.get(native, "Kazakh"),
        level=level,
        steps=", ".join(steps) or "none yet",
        grammar="; ".join(grammar or []) or "nothing beyond the verb table yet",
        verbs=", ".join(verbs) or "the 40 most common verbs",
        forbidden=f"\nNever use {', '.join(forbidden)}." if forbidden else "",
        mode_rules=rules,
    )


CACHE = {"type": "ephemeral"}  # 5 minutes, renewed by every read: learners answer well within that


def _request(system: str, history: list[dict]) -> dict:
    """system: the learner block of this conversation (build_system_prompt), placed after the shared core."""
    # The API needs a user turn first; the stored dialog starts with the tutor's opening line.
    return {
        "model": settings.CHAT_MODEL,
        "max_tokens": 16000,
        "system": [
            {"type": "text", "text": CORE_PROMPT, "cache_control": CACHE},
            {"type": "text", "text": system},
        ],
        "messages": [{"role": "user", "content": KICKOFF}, *history],
        # Automatic breakpoint at the end of the dialog: the next turn reads all of it from the cache.
        "cache_control": CACHE,
        "output_format": TutorReply,
        "output_config": {"effort": settings.CHAT_EFFORT},
        # If the main model declines, the API re-runs the request on a fallback model.
        "betas": ["server-side-fallback-2026-07-01"],
        "fallbacks": "default",
    }


def _log_usage(response) -> None:
    """Cache hits show here; if cache_read stays 0 across turns of one chat, something rewrote the prefix."""
    usage = getattr(response, "usage", None)
    if usage is None:
        return
    logger.info(
        "LLM usage: input %s, cache read %s, cache write %s, output %s",
        usage.input_tokens,
        usage.cache_read_input_tokens or 0,
        usage.cache_creation_input_tokens or 0,
        usage.output_tokens,
    )


def _client():
    return anthropic.Anthropic(api_key=settings.ANTHROPIC_API_KEY, max_retries=2, timeout=60)


def _unavailable(exc: Exception) -> TutorUnavailable:
    if isinstance(exc, anthropic.RateLimitError):
        logger.warning("LLM rate limited: %s", exc)
        return TutorUnavailable("rate_limited")
    if isinstance(exc, anthropic.APIStatusError):
        logger.error("LLM API error %s: %s", exc.status_code, exc)
        return TutorUnavailable("api_error")
    logger.error("LLM connection error: %s", exc)
    return TutorUnavailable("connection")


DECLINED = TutorReply(
    reply="Let's talk about something else. What did you do today?",
    reply_kk="Басқа тақырып туралы сөйлесейік. Бүгін не істедіңіз?",
    answer_template="Today I …",
    learner_correct=None,
    corrections=[],
    new_words=[],
    finished=False,
    off_topic=True,
)

# ----------------- Google Gemini -----------------

GEMINI_SCHEMA = {
    "type": "OBJECT",
    "properties": {
        "reply": {"type": "STRING", "description": "Your next line in English, 1–2 short simple sentences"},
        "reply_kk": {"type": "STRING", "description": "Translation of your reply into the learner's native language"},
        "answer_template": {
            "type": "STRING",
            "description": "A short English template the learner could use to answer",
        },
        "learner_correct": {
            "type": "BOOLEAN",
            "nullable": True,
            "description": "Was the learner's last sentence grammatically correct? null for opening line",
        },
        "corrections": {
            "type": "ARRAY",
            "items": {
                "type": "OBJECT",
                "properties": {
                    "wrong": {"type": "STRING"},
                    "right": {"type": "STRING"},
                    "explanation_kk": {"type": "STRING"},
                    "verb": {"type": "STRING", "nullable": True},
                    "pronoun": {"type": "STRING", "nullable": True},
                    "tense": {"type": "STRING", "nullable": True},
                    "form": {"type": "STRING", "nullable": True},
                },
                "required": ["wrong", "right", "explanation_kk"],
            },
        },
        "new_words": {
            "type": "ARRAY",
            "items": {
                "type": "OBJECT",
                "properties": {
                    "word": {"type": "STRING"},
                    "translation_kk": {"type": "STRING"},
                },
                "required": ["word", "translation_kk"],
            },
        },
        "finished": {"type": "BOOLEAN"},
        "off_topic": {"type": "BOOLEAN"},
    },
    "required": ["reply", "reply_kk", "answer_template", "corrections", "new_words", "finished", "off_topic"],
}


def _gemini_payload(system: str, history: list[dict]) -> dict:
    contents = [{"role": "user", "parts": [{"text": KICKOFF}]}]
    for h in history:
        role = "user" if h.get("role") == "user" else "model"
        content = h.get("content", "")
        if contents and contents[-1]["role"] == role:
            contents[-1]["parts"][0]["text"] += f"\n{content}"
        else:
            contents.append({"role": role, "parts": [{"text": content}]})

    return {
        "system_instruction": {"parts": [{"text": f"{CORE_PROMPT}\n\n{system}"}]},
        "contents": contents,
        "generationConfig": {
            "response_mime_type": "application/json",
            "response_schema": GEMINI_SCHEMA,
            "temperature": 0.4,
        },
    }


# Google answers 5xx when a model is overloaded; these usually pass within seconds, or another model is free.
GEMINI_RETRY_CODES = {500, 502, 503, 504}
GEMINI_ATTEMPTS_PER_MODEL = 2
GEMINI_RETRY_DELAY = 1.0  # seconds before the second try of the same model
# An overloaded model may also hang: give up on it sooner and try the next one.
GEMINI_TIMEOUT = 15
# All tries together stay well under gunicorn's 90 s, so the learner gets an answer, not a dropped connection.
GEMINI_TOTAL_BUDGET = 60


def _gemini_models() -> list[str]:
    """The main model first, then the backups (GEMINI_FALLBACK_MODEL, in order)."""
    models = [settings.GEMINI_MODEL]
    # A comma-separated list: tried in order; a model Google does not have (404) is skipped at once.
    for name in getattr(settings, "GEMINI_FALLBACK_MODEL", "").split(","):
        name = name.strip()
        if name and name not in models:
            models.append(name)
    return models


def _gemini_url(model: str, stream: bool) -> str:
    method = "streamGenerateContent?alt=sse&" if stream else "generateContent?"
    return f"https://generativelanguage.googleapis.com/v1beta/models/{model}:{method}key={settings.GEMINI_API_KEY}"


def _gemini_error_text(exc: urllib.error.HTTPError) -> str:
    """Google's own explanation (status and message) from the error body; it holds no key or learner text."""
    try:
        error = json.loads(exc.read().decode("utf-8", "replace")).get("error", {})
        return f"{error.get('status', '')}: {str(error.get('message', ''))[:300]}"
    except Exception:  # noqa: BLE001 — the body is only for the log
        return ""


def _open_gemini(payload: dict, *, stream: bool):
    """Sends the request, retrying an overloaded model once and then trying the backup model.

    Returns the open response. Raises TutorUnavailable when every model failed. The URL holds the API key,
    so it is never logged.
    """
    body = json.dumps(payload).encode("utf-8")
    deadline = time.monotonic() + GEMINI_TOTAL_BUDGET
    reason = "api_error"
    last_exc: Exception | None = None
    for model in _gemini_models():
        for attempt in range(1, GEMINI_ATTEMPTS_PER_MODEL + 1):
            left = deadline - time.monotonic()
            if left < 3:
                logger.error("Gemini: out of time after trying %s", model)
                raise TutorUnavailable(reason) from last_exc
            request = urllib.request.Request(
                _gemini_url(model, stream), data=body, headers={"Content-Type": "application/json"}
            )
            try:
                return urllib.request.urlopen(request, timeout=min(GEMINI_TIMEOUT, left))
            except urllib.error.HTTPError as exc:
                last_exc = exc
                detail = _gemini_error_text(exc)
                if exc.code in GEMINI_RETRY_CODES:
                    logger.warning("Gemini %s overloaded (%s), attempt %s — %s", model, exc.code, attempt, detail)
                    reason = "api_error"
                    if attempt < GEMINI_ATTEMPTS_PER_MODEL:
                        time.sleep(GEMINI_RETRY_DELAY)
                        continue
                    break  # this model stays down: the backup next
                if exc.code == 429:
                    # Each model has its own free quota: the backup may still have some.
                    logger.warning("Gemini %s rate limited — %s", model, detail)
                    reason = "rate_limited"
                    break
                if exc.code == 404:
                    logger.error("Gemini model %s not found — %s", model, detail)
                    break
                logger.error("Gemini API error %s — %s", exc.code, detail)
                raise TutorUnavailable("api_error") from exc
            except (urllib.error.URLError, TimeoutError, OSError) as exc:
                last_exc = exc
                reason = "connection"
                logger.warning("Gemini %s connection error: %s, attempt %s", model, exc.__class__.__name__, attempt)
                if attempt < GEMINI_ATTEMPTS_PER_MODEL:
                    time.sleep(GEMINI_RETRY_DELAY)
                    continue
                break
    logger.error("Gemini unavailable on every model (%s)", reason)
    raise TutorUnavailable(reason) from last_exc


def _ask_gemini(system: str, history: list[dict]) -> TutorReply:
    payload = _gemini_payload(system, history)
    with _open_gemini(payload, stream=False) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    candidates = data.get("candidates", [])
    if not candidates:
        return DECLINED
    part = candidates[0].get("content", {}).get("parts", [{}])[0]
    try:
        return TutorReply.model_validate_json(part.get("text", ""))
    except ValueError as exc:
        logger.error("Gemini reply is not valid JSON: %s", exc.__class__.__name__)
        raise TutorUnavailable("api_error") from exc


def _stream_gemini(system: str, history: list[dict]) -> Iterator[tuple[str, object]]:
    payload = _gemini_payload(system, history)
    resp = _open_gemini(payload, stream=True)  # raises TutorUnavailable before anything is shown
    text = ""
    shown = ""
    try:
        with resp:
            for line in resp:
                line_str = line.decode("utf-8").strip()
                if not line_str.startswith("data: "):
                    continue
                raw_chunk = line_str[6:].strip()
                if not raw_chunk or raw_chunk == "[DONE]":
                    continue
                try:
                    data = json.loads(raw_chunk)
                except json.JSONDecodeError:
                    continue
                candidates = data.get("candidates", [])
                if candidates:
                    for part in candidates[0].get("content", {}).get("parts", []):
                        text += part.get("text", "")
                        current = partial_string(text, "reply")
                        if current and current != shown:
                            shown = current
                            yield "reply", current
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        logger.warning("Gemini stream broke off: %s", exc.__class__.__name__)
    if text:
        try:
            yield "final", TutorReply.model_validate_json(text)
            return
        except ValueError as exc:
            logger.warning("Gemini stream JSON incomplete (%s), asking again", exc.__class__.__name__)
    # The stream broke or the JSON is incomplete: one ordinary request (with its own retries and backup).
    yield "final", _ask_gemini(system, history)


def ask_tutor(*, system: str, history: list[dict]) -> TutorReply:
    """history: [{"role": "user"|"assistant", "content": str}, …] ending with the learner's line."""
    if settings.GEMINI_API_KEY:
        return _ask_gemini(system, history)
    if not settings.ANTHROPIC_API_KEY:
        return offline_reply(history, native_language(system), lesson_mode(system))
    try:
        response = _client().beta.messages.parse(**_request(system, history))
    except (anthropic.APIStatusError, anthropic.APIConnectionError) as exc:
        raise _unavailable(exc) from exc
    _log_usage(response)
    if response.stop_reason == "refusal" or response.parsed_output is None:
        return DECLINED
    return response.parsed_output


def stream_tutor(*, system: str, history: list[dict]) -> Iterator[tuple[str, object]]:
    """Like ask_tutor, but yields ("reply", text so far) while the model writes, then ("final", TutorReply).

    The model writes the TutorReply JSON with `reply` first, so the learner sees the tutor's line appear
    long before the translation, corrections and new words are ready.
    """
    if settings.GEMINI_API_KEY:
        yield from _stream_gemini(system, history)
        return
    if not settings.ANTHROPIC_API_KEY:
        reply = offline_reply(history, native_language(system), lesson_mode(system))
        words = reply.reply.split(" ")
        for i in range(1, len(words) + 1):
            time.sleep(0.04)  # the offline tutor "types" too, so the screen behaves as in production
            yield "reply", " ".join(words[:i])
        yield "final", reply
        return
    try:
        with _client().beta.messages.stream(**_request(system, history)) as stream:
            text, shown = "", ""
            for event in stream:
                if event.type == "content_block_start" and event.content_block.type == "text":
                    text = ""  # a fallback model starts its own JSON from scratch
                elif event.type == "content_block_delta" and event.delta.type == "text_delta":
                    text += event.delta.text
                    current = partial_string(text, "reply")
                    if current and current != shown:
                        shown = current
                        yield "reply", current
            response = stream.get_final_message()
    except (anthropic.APIStatusError, anthropic.APIConnectionError) as exc:
        raise _unavailable(exc) from exc
    _log_usage(response)
    if response.stop_reason == "refusal" or response.parsed_output is None:
        yield "final", DECLINED
    else:
        yield "final", response.parsed_output


_FIELD = re.compile(r'"(?P<name>[a-z_]+)"\s*:\s*"')


def partial_string(text: str, field: str) -> str:
    """The value of a top-level string field in JSON that may still be incomplete ("" if not started)."""
    for match in _FIELD.finditer(text):
        if match.group("name") != field:
            continue
        raw = text[match.end() :]
        end, escaped = None, False
        for i, ch in enumerate(raw):
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                end = i
                break
        body = raw if end is None else raw[:end]
        if end is None:
            # Cut a half-received escape (\ or \u12) so the decoder never sees it.
            body = re.sub(r"\\(u[0-9a-fA-F]{0,3})?$", "", body)
        try:
            return json.loads(f'"{body}"')
        except json.JSONDecodeError:
            return body
    return ""


# ---- offline tutor (no API key) ----------------------------------------------------

_OFFLINE_LINES = [
    ("What did you do yesterday?", "Кеше не істедіңіз?", "Yesterday I …"),
    ("Do you like coffee?", "Сізге кофе ұнай ма?", "Yes, I like … / No, I don't like …"),
    ("Where do you work?", "Қайда жұмыс істейсіз?", "I work in …"),
    ("What will you do tomorrow?", "Ертең не істейсіз?", "Tomorrow I will …"),
    ("Did you watch TV yesterday?", "Кеше теледидар көрдіңіз бе?", "Yes, I did. / No, I didn't."),
]
_OFFLINE_RU = [
    "Что вы делали вчера?",
    "Вам нравится кофе?",
    "Где вы работаете?",
    "Что вы будете делать завтра?",
    "Вы смотрели телевизор вчера?",
]
# Builder drill without an LLM: (task, task kk, task ru, frame)
_OFFLINE_TASKS = [
    (
        "Say that you bought bread yesterday.",
        "Кеше нан сатып алғаныңызды айтыңыз.",
        "Скажите, что вчера купили хлеб.",
        "I ___ bread yesterday.",
    ),
    (
        "Ask me if I work every day.",
        "Менен күнде жұмыс істейтінімді сұраңыз.",
        "Спросите, работаю ли я каждый день.",
        "Do you ___ every day?",
    ),
    (
        "Say that you will not go to work tomorrow.",
        "Ертең жұмысқа бармайтыныңызды айтыңыз.",
        "Скажите, что завтра не пойдёте на работу.",
        "I ___ go to work tomorrow.",
    ),
    (
        "Ask me what I did yesterday.",
        "Менен кеше не істегенімді сұраңыз.",
        "Спросите, что я делал вчера.",
        "What ___ you ___ yesterday?",
    ),
    (
        "Say that she doesn't like coffee.",
        "Оның кофені ұнатпайтынын айтыңыз.",
        "Скажите, что она не любит кофе.",
        "She ___ like coffee.",
    ),
    (
        "Ask me if I will call you tomorrow.",
        "Менен ертең сізге қоңырау шалатынымды сұраңыз.",
        "Спросите, позвоню ли я вам завтра.",
        "___ you call me tomorrow?",
    ),
    (
        "Say that they didn't watch TV.",
        "Олардың теледидар көрмегенін айтыңыз.",
        "Скажите, что они не смотрели телевизор.",
        "They ___ watch TV.",
    ),
    (
        "Say that we will meet friends on Sunday.",
        "Жексенбіде достармен кездесетінімізді айтыңыз.",
        "Скажите, что в воскресенье мы встретимся с друзьями.",
        "We ___ friends on Sunday.",
    ),
]
_OFFLINE_FREE = [
    (
        "What do you want to talk about today?",
        "Бүгін не туралы сөйлескіңіз келеді?",
        "О чём хотите поговорить сегодня?",
    ),
    (
        "Interesting! Tell me more. Why do you like it?",
        "Қызық! Толығырақ айтыңызшы. Неге ұнайды?",
        "Интересно! Расскажите подробнее. Почему вам это нравится?",
    ),
    (
        "I like it too. What did you do last weekend?",
        "Маған да ұнайды. Өткен демалыста не істедіңіз?",
        "Мне тоже нравится. Что вы делали в прошлые выходные?",
    ),
]

_OFFLINE_TEXTS = {
    "kk": {
        "irregular": "{word} — бұрыс етістік: өткен шақта {past}.",
        "after_did": "did / didn't кейін етістік бастапқы формада тұрады.",
        "yesterday": "кеше",
    },
    "ru": {
        "irregular": "{word} — неправильный глагол: в прошедшем времени {past}.",
        "after_did": "После did / didn't глагол стоит в начальной форме.",
        "yesterday": "вчера",
    },
}


def offline_reply(history: list[dict], native: str = "kk", mode: str = "dialog") -> TutorReply:
    texts = _OFFLINE_TEXTS.get(native, _OFFLINE_TEXTS["kk"])
    from vocabulary.seed import VERBS

    learner = history[-1]["content"] if history and history[-1]["role"] == "user" else None
    corrections: list[Correction] = []
    if learner:
        lowered = learner.lower()
        for word, _kk, _ipa, past, *_ in VERBS:
            if not past:
                continue
            wrong = "".join(forms.regular_past(word))
            if re.search(rf"\b{wrong}\b", lowered):
                corrections.append(
                    Correction(
                        wrong=wrong,
                        right=past,
                        explanation_kk=texts["irregular"].format(word=word, past=past),
                        verb=word,
                        pronoun=None,
                        tense="past",
                        form="affirmative",
                    )
                )
            if re.search(rf"\bdid(n't| not)? \w+ {past}\b", lowered):
                corrections.append(
                    Correction(
                        wrong=past,
                        right=word,
                        explanation_kk=texts["after_did"],
                        verb=word,
                        pronoun=None,
                        tense="past",
                        form="question" if lowered.rstrip().endswith("?") else "negative",
                    )
                )
    turn = sum(1 for m in history if m["role"] == "assistant")
    correct = (not corrections) if learner else None
    if mode == "builder":
        if turn >= BUILDER_TASKS:
            reply, reply_kk, template, finished = "Well done! The drill is over.", "", "", True
        else:
            task, kk, ru, template = _OFFLINE_TASKS[turn % len(_OFFLINE_TASKS)]
            lead = ("Good! " if correct else "Almost. ") if learner else ""
            reply, reply_kk, finished = f"{lead}Task {turn + 1}: {task}", (ru if native == "ru" else kk), False
        return TutorReply(
            reply=reply,
            reply_kk=reply_kk,
            answer_template=template,
            learner_correct=correct,
            corrections=corrections,
            new_words=[],
            finished=finished,
            off_topic=False,
        )
    if mode == "free":
        reply, kk, ru = _OFFLINE_FREE[min(turn, len(_OFFLINE_FREE) - 1)]
        return TutorReply(
            reply=reply,
            reply_kk=ru if native == "ru" else kk,
            answer_template="",
            learner_correct=correct,
            corrections=corrections,
            new_words=[],
            finished=False,
            off_topic=False,
        )
    reply, reply_kk, template = _OFFLINE_LINES[turn % len(_OFFLINE_LINES)]
    if native == "ru":
        reply_kk = _OFFLINE_RU[turn % len(_OFFLINE_RU)]
    prefix = ("Nice! " if not corrections else "I see. ") if learner else "Hi! "
    return TutorReply(
        reply=prefix + reply,
        reply_kk=reply_kk,
        answer_template=template,
        learner_correct=(not corrections) if learner else None,
        corrections=corrections,
        new_words=[NewWord(word="yesterday", translation_kk=texts["yesterday"])] if turn == 0 else [],
        finished=turn >= 7,
        off_topic=False,
    )
