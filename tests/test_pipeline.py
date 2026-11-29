"""Tests for src/pipeline.py (KAN-34).

OpenAI is never called here: `monkeypatch` temporarily replaces
model.generate_answer with a fake, because the GitHub tests check has
no API key, and real calls cost money and give different answers.
"""
import pytest

from src import model, pipeline


def test_empty_question_returns_prompt():
    # A blank question never reaches retrieval or OpenAI.
    assert pipeline.process_question("   ") == pipeline.EMPTY_MESSAGE


def test_off_topic_returns_fallback_and_skips_openai(monkeypatch):
    # Pretend retrieval found nothing relevant.
    monkeypatch.setattr(pipeline, "retrieve_context", lambda q: [])
    calls = []
    # raising=False: allowed even before generate_answer exists in model.py
    monkeypatch.setattr(model, "generate_answer",
                        lambda q, c: calls.append(q), raising=False)
    assert pipeline.process_question("best pizza in KL") == pipeline.FALLBACK_MESSAGE
    assert calls == []  # proves OpenAI was NOT called


def test_relevant_question_sends_context_and_returns_answer(monkeypatch):
    seen = {}

    def fake_generate(question, context):
        seen["question"], seen["context"] = question, context
        return "Fake answer."

    monkeypatch.setattr(model, "generate_answer", fake_generate, raising=False)
    out = pipeline.process_question("What is customer due diligence?")
    # Real retrieval ran, and its context was passed to "OpenAI".
    assert seen["question"] == "What is customer due diligence?"
    assert seen["context"].startswith("[1] Q:")
    # The answer is returned with the sources underneath.
    assert out.startswith("Fake answer.")
    assert "Sources:" in out


def test_api_error_returns_friendly_message(monkeypatch):
    def broken_generate(question, context):
        raise RuntimeError("API is down")

    monkeypatch.setattr(model, "generate_answer", broken_generate, raising=False)
    # The pipeline must not crash; the user sees a polite message.
    assert pipeline.process_question("What is riba?") == pipeline.ERROR_MESSAGE


def test_format_context_numbers_each_match():
    results = [
        {"question": "Q1", "answer": "A1", "source": "S1", "source_section": "p1"},
        {"question": "Q2", "answer": "A2", "source": "S2", "source_section": "p2"},
    ]
    text = pipeline.format_context(results)
    assert text.startswith("[1] Q: Q1")
    assert "[2] Q: Q2" in text
    assert "Source: S2, p2" in text


HISTORY = [
    {"role": "user", "content": "What is murabahah?"},
    {"role": "assistant", "content": "A cost-plus sale.\n\nSources:\n- BNM Murabahah PD"},
]

ROW = {"question": "What is murabahah?", "answer": "A cost-plus sale.",
       "source": "BNM Murabahah PD", "source_section": "para 1.3"}


def fake_search(searched, matches):
    """A fake retrieve_context that records each search and only matches some."""
    def fake_retrieve(q):
        searched.append(q)
        return [ROW] if matches(q) else []
    return fake_retrieve


def test_follow_up_searches_with_previous_topic(monkeypatch):
    searched = []
    monkeypatch.setattr(pipeline, "retrieve_context",
                        fake_search(searched, lambda q: "murabahah" in q))
    monkeypatch.setattr(model, "generate_answer", lambda q, c: "Fake answer.", raising=False)
    out = pipeline.process_question("Tell me more", HISTORY)
    assert searched == ["Tell me more", "What is murabahah? Tell me more"]
    assert out.startswith("Fake answer.")


def test_chained_follow_ups_keep_the_original_topic(monkeypatch):
    searched = []
    monkeypatch.setattr(pipeline, "retrieve_context",
                        fake_search(searched, lambda q: "murabahah" in q))
    monkeypatch.setattr(model, "generate_answer", lambda q, c: "Fake answer.", raising=False)
    history = HISTORY + [
        {"role": "user", "content": "Tell me more"},
        {"role": "assistant", "content": "More about murabahah."},
    ]
    pipeline.process_question("Terangkan lagi", history)
    # "Tell me more" is skipped: the topic is still the murabahah question.
    assert searched[-1] == "What is murabahah? Terangkan lagi"


def test_comparison_keeps_the_previous_topic(monkeypatch):
    searched = []
    seen = {}
    monkeypatch.setattr(pipeline, "retrieve_context",
                        fake_search(searched, lambda q: True))

    def fake_generate(question, context):
        seen["question"] = question
        return "Fake answer."

    monkeypatch.setattr(model, "generate_answer", fake_generate, raising=False)
    pipeline.process_question("How is it different from ijarah?", HISTORY)
    assert searched == ["How is it different from ijarah?",
                        "What is murabahah? How is it different from ijarah?"]
    assert "User: What is murabahah?" in seen["question"]
    assert "CURRENT QUESTION:\nHow is it different from ijarah?" in seen["question"]
    assert "Sources:" not in seen["question"]


@pytest.mark.parametrize("message", ["How do I cook nasi lemak?", "Write me a nasi lemak recipe", "hi"])
def test_off_topic_after_a_question_still_gets_fallback(monkeypatch, message):
    searched = []
    monkeypatch.setattr(pipeline, "retrieve_context",
                        fake_search(searched, lambda q: "murabahah" in q))
    out = pipeline.process_question(message, HISTORY)
    # A new topic is NOT combined with the earlier question.
    assert searched == [message]
    assert out == pipeline.FALLBACK_MESSAGE


def test_new_question_is_sent_without_earlier_messages(monkeypatch):
    seen = {}
    monkeypatch.setattr(pipeline, "retrieve_context", lambda q: [ROW])

    def fake_generate(question, context):
        seen["question"] = question
        return "Fake answer."

    monkeypatch.setattr(model, "generate_answer", fake_generate, raising=False)
    pipeline.process_question("What is ijarah?", HISTORY)
    assert seen["question"] == "What is ijarah?"


def test_only_the_last_six_messages_are_sent():
    history = []
    for n in range(1, 11):
        history.append({"role": "user", "content": f"Question {n}"})
        history.append({"role": "assistant", "content": f"Answer {n}"})
    text = pipeline.format_history(history)
    assert text.count("\n") + 1 == pipeline.MAX_HISTORY_MESSAGES == 6
    assert "Question 8" in text and "Question 7" not in text


def test_long_messages_are_shortened():
    history = [{"role": "assistant", "content": "x" * 2000}]
    text = pipeline.format_history(history)
    assert len(text) == len("FinWiseIQ: ") + pipeline.MAX_MESSAGE_CHARS

def test_chit_chat_does_not_replace_the_topic(monkeypatch):
    searched = []
    monkeypatch.setattr(pipeline, "retrieve_context",
                        fake_search(searched, lambda q: "murabahah" in q))
    monkeypatch.setattr(model, "generate_answer", lambda q, c: "Fake answer.", raising=False)
    history = HISTORY + [
        {"role": "user", "content": "oh ok"},
        {"role": "assistant", "content": pipeline.FALLBACK_MESSAGE},
    ]
    out = pipeline.process_question("Tell me more", history)
    # "oh ok" only got the fallback, so the topic is still the murabahah question.
    assert searched[-1] == "What is murabahah? Tell me more"
    assert out.startswith("Fake answer.")


@pytest.mark.parametrize("message", ["oh ok", "Okay!", "Thank you", "terima kasih", "bye"])
def test_small_talk_gets_a_friendly_reply_without_search(monkeypatch, message):
    searched = []
    monkeypatch.setattr(pipeline, "retrieve_context", fake_search(searched, lambda q: True))
    out = pipeline.process_question(message, HISTORY)
    assert searched == []  # no search, so OpenAI is not called either
    assert out != pipeline.FALLBACK_MESSAGE
    assert "Sources:" not in out


def test_acknowledgement_offers_more_only_when_there_is_a_topic():
    assert "tell me more" in pipeline.small_talk_reply("oh ok", HISTORY)
    assert "tell me more" not in pipeline.small_talk_reply("oh ok", None)


def test_question_starting_with_ok_is_not_small_talk():
    assert pipeline.small_talk_reply("ok what is ijarah?", HISTORY) == ""


def test_tell_me_more_after_small_talk_keeps_the_topic(monkeypatch):
    searched = []
    monkeypatch.setattr(pipeline, "retrieve_context",
                        fake_search(searched, lambda q: "murabahah" in q))
    monkeypatch.setattr(model, "generate_answer", lambda q, c: "Fake answer.", raising=False)
    history = HISTORY + [
        {"role": "user", "content": "oh ok"},
        {"role": "assistant", "content": pipeline.small_talk_reply("oh ok", HISTORY)},
    ]
    pipeline.process_question("Tell me more", history)
    assert searched[-1] == "What is murabahah? Tell me more"

@pytest.mark.parametrize("message", ["hmm", "Hmmmm...", "umm", "erm", "hmm umm"])
def test_thinking_sounds_get_a_friendly_reply(message):
    assert "take your time" in pipeline.small_talk_reply(message, HISTORY)


def test_thinking_sound_offers_more_only_when_there_is_a_topic():
    assert "tell me more" in pipeline.small_talk_reply("hmm", HISTORY)
    assert "What is murabahah?" in pipeline.small_talk_reply("hmm", None)


def test_explain_it_more_simply_is_a_follow_up():
    assert pipeline.is_follow_up("explain it more simply")

@pytest.mark.parametrize("message", ["hm ok", "hmm okay", "umm thanks", "hmm faham"])
def test_thinking_sound_with_small_talk_is_still_small_talk(message):
    reply = pipeline.small_talk_reply(message, HISTORY)
    assert reply and "take your time" not in reply


def test_thinking_sound_before_a_question_is_still_a_question():
    assert pipeline.small_talk_reply("hmm what is ijarah?", HISTORY) == ""


MALAY_HISTORY = [
    {"role": "user", "content": "Apa itu murabahah?"},
    {"role": "assistant", "content": "Jualan kos tambah untung.\n\nSources:\n- BNM Murabahah PD"},
]


@pytest.mark.parametrize("message, expected", [
    ("hmm", "Tak apa"), ("ok", "Baik!"), ("tq", "Sama-sama"), ("bye", "Selamat tinggal"),
])
def test_small_talk_follows_a_malay_conversation(message, expected):
    assert pipeline.small_talk_reply(message, MALAY_HISTORY).startswith(expected)


def test_small_talk_stays_english_in_an_english_conversation():
    assert pipeline.small_talk_reply("hmm", HISTORY).startswith("No worries")
    assert pipeline.small_talk_reply("ok", HISTORY).startswith("Glad")


def test_malay_hmm_still_keeps_the_topic(monkeypatch):
    searched = []
    monkeypatch.setattr(pipeline, "retrieve_context",
                        fake_search(searched, lambda q: "murabahah" in q))
    monkeypatch.setattr(model, "generate_answer", lambda q, c: "Jawapan.", raising=False)
    history = MALAY_HISTORY + [
        {"role": "user", "content": "hmm"},
        {"role": "assistant", "content": pipeline.small_talk_reply("hmm", MALAY_HISTORY)},
    ]
    pipeline.process_question("terangkan lagi", history)
    assert searched[-1] == "Apa itu murabahah? terangkan lagi"

def test_malay_off_topic_question_returns_malay_fallback(monkeypatch):
    monkeypatch.setattr(pipeline, "retrieve_context", lambda q: [])
    assert pipeline.process_question("mcm mana nak simpan duit", None) == pipeline.FALLBACK_MESSAGE_MS


def test_english_off_topic_question_returns_english_fallback(monkeypatch):
    monkeypatch.setattr(pipeline, "retrieve_context", lambda q: [])
    assert pipeline.process_question("How do I cook nasi lemak?", None) == pipeline.FALLBACK_MESSAGE


# --- UX peer review fixes (29 Nov): follow-up memory and unrelated sources ---

MUDARABAH_ROW = {"question": "What is Mudarabah?", "answer": "A profit-sharing contract.",
                 "source": "BNM Policy Document: Mudarabah", "source_section": "para 2.1"}


@pytest.mark.parametrize("message", ["How is the profit calculated?",
                                     "What are the conditions for it?",
                                     "Apa syarat dia?"])
def test_detail_question_uses_the_previous_topic(monkeypatch, message):
    searched = []
    monkeypatch.setattr(pipeline, "retrieve_context",
                        fake_search(searched, lambda q: "murabahah" in q))
    monkeypatch.setattr(model, "generate_answer", lambda q, c: "Fake answer.", raising=False)
    out = pipeline.process_question(message, HISTORY)
    assert searched == [message, f"What is murabahah? {message}"]
    assert out.startswith("Fake answer.")


def test_question_naming_a_new_contract_is_not_combined(monkeypatch):
    searched = []
    monkeypatch.setattr(pipeline, "retrieve_context", fake_search(searched, lambda q: True))
    monkeypatch.setattr(model, "generate_answer", lambda q, c: "Fake answer.", raising=False)
    pipeline.process_question("What are the conditions of ijarah?", HISTORY)
    assert searched == ["What are the conditions of ijarah?"]


def test_sources_about_a_lookalike_contract_are_dropped(monkeypatch):
    monkeypatch.setattr(pipeline, "retrieve_context", lambda q: [ROW, MUDARABAH_ROW])
    seen = {}

    def fake_generate(question, context):
        seen["context"] = context
        return "Fake answer."

    monkeypatch.setattr(model, "generate_answer", fake_generate, raising=False)
    out = pipeline.process_question("Apa itu murabahah?")
    assert "Mudarabah" not in out
    assert "Mudarabah" not in seen["context"]
    assert "BNM Murabahah PD" in out


def test_sources_are_kept_when_none_name_the_term():
    assert pipeline.keep_matching_sources("What is sukuk?", [ROW]) == [ROW]


def test_named_terms_accepts_other_spellings():
    assert pipeline.named_terms("what is musharakah and murabaha") == {"musyarakah", "murabahah"}


# --- Empathy (UX peer review: empathy 3/5; failed cases SE3 and SE6) ---

def _no_search(monkeypatch):
    searched = []
    monkeypatch.setattr(pipeline, "retrieve_context", fake_search(searched, lambda q: False))
    return searched


@pytest.mark.parametrize("message", ["This bot is useless", "this is not helpful"])
def test_frustration_gets_an_apology_without_search(monkeypatch, message):
    searched = _no_search(monkeypatch)
    out = pipeline.process_question(message)
    assert searched == []
    assert out.startswith("I'm sorry I haven't been helpful")


def test_praise_gets_a_warm_reply(monkeypatch):
    searched = _no_search(monkeypatch)
    out = pipeline.process_question("Wow this is really helpful!!", HISTORY)
    assert searched == []
    assert out.startswith("I'm really glad that helped!")


def test_malay_frustration_gets_a_malay_reply():
    assert pipeline.emotion_reply("bot ni teruk la").startswith("Maaf")


def test_worry_with_nothing_found_gets_support_not_fallback(monkeypatch):
    _no_search(monkeypatch)
    out = pipeline.process_question("I'm so confused right now")
    assert out != pipeline.FALLBACK_MESSAGE
    assert "step by step" in out


def test_worry_with_a_finance_question_is_still_answered(monkeypatch):
    monkeypatch.setattr(pipeline, "retrieve_context", lambda q: [ROW])
    monkeypatch.setattr(model, "generate_answer", lambda q, c: "Fake answer.", raising=False)
    out = pipeline.process_question("I'm worried, is murabahah halal?")
    assert out.startswith("Fake answer.")


def test_praise_with_a_question_is_not_small_talk():
    assert pipeline.emotion_reply("This is helpful, but what is ijarah?") == ""


@pytest.mark.parametrize("message", ["then?", "and then?", "go on", "next", "pastu?", "lepas tu?"])
def test_keep_going_words_are_follow_ups(message):
    assert pipeline.is_follow_up(message)


@pytest.mark.parametrize("message", ["oh really", "Really?", "is it?", "wow really!!"])
def test_surprise_gets_a_friendly_reply(message):
    assert pipeline.small_talk_reply(message, HISTORY).startswith("Yes, really!")


def test_malay_surprise_gets_a_malay_reply():
    assert pipeline.small_talk_reply("oh ye ke", HISTORY).startswith("Ya, betul!")


def test_small_talk_follows_a_malay_answer():
    history = [{"role": "user", "content": "What is murabahah in Malay?"},
               {"role": "assistant", "content": "Murabahah ialah jual beli dan bayaran "
                "biasanya dibuat secara ansuran.\n\nSources:\n- x"}]
    assert pipeline.small_talk_reply("oo", history).startswith("Baik!")


def test_malay_question_naming_a_term_searches_again_with_the_term(monkeypatch):
    searched = []
    monkeypatch.setattr(pipeline, "retrieve_context",
                        fake_search(searched, lambda q: q == "What is riba?"))
    monkeypatch.setattr(model, "generate_answer", lambda q, c: "Jawapan.", raising=False)
    out = pipeline.process_question("kalau camtu, pasal riba")
    assert searched == ["kalau camtu, pasal riba", "What is riba?"]
    assert out.startswith("Jawapan.")


def test_terang_pasal_off_topic_gets_malay_fallback(monkeypatch):
    monkeypatch.setattr(pipeline, "retrieve_context", lambda q: [])
    assert pipeline.process_question("terang pasal zakat") == pipeline.FALLBACK_MESSAGE_MS


def test_then_after_a_detail_follow_up_keeps_the_first_topic(monkeypatch):
    searched = []
    monkeypatch.setattr(pipeline, "retrieve_context",
                        fake_search(searched, lambda q: "murabahah" in q))
    monkeypatch.setattr(model, "generate_answer", lambda q, c: "Fake answer.", raising=False)
    history = HISTORY + [
        {"role": "user", "content": "How is the profit calculated?"},
        {"role": "assistant", "content": "Cost plus profit.\n\nSources:\n- BNM Murabahah PD"},
    ]
    out = pipeline.process_question("then?", history)
    assert searched[-1] == "What is murabahah? How is the profit calculated? then?"
    assert out.startswith("Fake answer.")
