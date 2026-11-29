"""FinWiseIQ pipeline: question -> retrieval -> OpenAI answer (KAN-34).

process_question() is the single entry point the Gradio app calls.
It never raises: it always returns text for the user.
"""
import logging
import re
from src import model
from src.retrieval import retrieve_context

logger = logging.getLogger(__name__)

EMPTY_MESSAGE = "Please enter a question."
FALLBACK_MESSAGE = (
    "Sorry, I can only answer questions about Islamic finance and Malaysian "
    "financial compliance (AML/CFT, KYC/CDD and regulation), and I could not "
    "find relevant information for that question. Please try rephrasing it."
)
FALLBACK_MESSAGE_MS = (
    "Maaf, saya hanya boleh menjawab soalan tentang kewangan Islam dan pematuhan "
    "kewangan Malaysia (AML/CFT, KYC/CDD dan peraturan), dan saya tidak menjumpai "
    "maklumat yang berkaitan untuk soalan itu. Sila cuba tanya dengan cara lain, "
    "atau tanya dalam Bahasa Inggeris untuk hasil yang lebih tepat."
)
ERROR_MESSAGE = (
    "Sorry, the answer service is unavailable right now. Please try again later."
)


def format_context(results: list[dict]) -> str:
    """Turn retrieved matches into the numbered text block sent to OpenAI."""
    blocks = []
    for n, r in enumerate(results, start=1):
        # this is the code that formats the retrieved results into a numbered list for OpenAI
        blocks.append(
            f"[{n}] Q: {r['question']}\n"
            f"    A: {r['answer']}\n"
            f"    Source: {r['source']}, {r['source_section']}"
        )
    return "\n".join(blocks)


def format_sources(results: list[dict]) -> str:
    """List each source once, so the user can check where the answer came from."""
    sources = []
    for r in results:
        s = f"{r['source']} ({r['source_section']})"
        if s not in sources:
            sources.append(s)
    return "\n".join(f"- {s}" for s in sources)

MAX_HISTORY_MESSAGES = 6  # the last 3 questions and 3 answers
MAX_MESSAGE_CHARS = 500   # keep each earlier message short

# Words that point back to something said earlier ("is IT halal?", "apa TU?").
REFERENCE_WORDS = {"it", "its", "this", "that", "these", "those", "they", "them", "tu", "ni",
                   "tersebut", "dia"}

# Words that ask about a detail of a contract without naming it
# ("How is the PROFIT calculated?", "Apa SYARAT dia?"), so they need the earlier topic.
DETAIL_WORDS = {
    "profit", "profits", "price", "pricing", "cost", "costs", "rate", "rates",
    "condition", "conditions", "rule", "rules", "requirement", "requirements",
    "risk", "risks", "asset", "assets", "difference", "different", "differ",
    "compare", "comparison", "versus", "vs", "benefit", "benefits", "advantage",
    "advantages", "disadvantage", "disadvantages", "step", "steps", "process",
    "calculate", "calculated", "calculation", "type", "types", "pros", "cons",
    "halal", "haram", "permissible", "allowed", "penalty", "ownership", "payment",
    "syarat", "untung", "keuntungan", "harga", "kos", "risiko", "beza", "perbezaan",
    "kelebihan", "kebaikan", "keburukan", "langkah", "proses", "jenis", "kira",
    "dikira", "aset", "pemilikan", "bayaran",
}

# Islamic finance terms that look alike to the search model (murabahah vs
# mudarabah), with their common spellings. Used to drop sources about a
# different contract from the one the user asked about.
TERMS = {
    "murabahah": {"murabahah", "murabaha"},
    "mudarabah": {"mudarabah", "mudaraba", "mudharabah"},
    "musyarakah": {"musyarakah", "musharakah", "musharaka", "musyarakah"},
    "ijarah": {"ijarah", "ijara"},
    "tawarruq": {"tawarruq"},
    "wakalah": {"wakalah", "wakala"},
    "wadiah": {"wadiah", "wadi"},
    "takaful": {"takaful"},
    "istisna": {"istisna", "istisnaa"},
    "qard": {"qard"},
    "hibah": {"hibah"},
    "sukuk": {"sukuk"},
    "riba": {"riba"},
    "gharar": {"gharar"},
    "maysir": {"maysir"},
}

# A pure follow-up uses ONLY these words: it asks for more about the earlier
# topic and brings no new topic of its own (English and Malay).
FOLLOW_UP_WORDS = REFERENCE_WORDS | {
    "tell", "me", "more", "again", "give", "an", "a", "another", "example", "examples",
    "can", "could", "you", "please", "explain", "elaborate", "detail", "details",
    "why", "how", "what", "does", "do", "is", "mean", "means", "and", "so", "ok",
    "okay", "also", "else", "further", "simpler", "simply", "in", "words", "other",
    "about", "i", "don", "t", "understand",
    "lagi", "contoh", "terangkan", "jelaskan", "boleh", "bagi", "apa", "maksud",
    "kenapa", "macam", "mana", "sikit", "lebih", "lanjut", "tak", "faham",
    # "keep going" words: "then?", "and then?", "go on", "next", "pastu?", "lepas tu?"
    "then", "next", "continue", "go", "on", "after", "afterwards", "keep", "going",
    "pastu", "lepastu", "lepas", "seterusnya", "kemudian", "sambung", "teruskan",
    "pula", "pulak", "lg", "camne", "mcm",
}


def _message_text(content) -> str:
    """Gradio may store a message as plain text or as a list of text parts."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return " ".join(
            part.get("text", "") for part in content if isinstance(part, dict)
        )
    return ""


def _words(text: str) -> list[str]:
    """Lower-case words only, e.g. "Tell me more!" -> ["tell", "me", "more"]."""
    return re.findall(r"[a-z]+", text.lower())


def is_follow_up(question: str) -> bool:
    """True if the message only asks for more about the earlier topic.

    "Tell me more" or "terangkan lagi" -> True.
    "How do I cook nasi lemak?" -> False ("cook", "nasi", "lemak" are a new topic).
    """
    words = _words(question)
    return bool(words) and all(w in FOLLOW_UP_WORDS for w in words)


def refers_back(question: str) -> bool:
    """True if the message points back with a word such as "it" or "that"."""
    return bool(set(_words(question)) & REFERENCE_WORDS)


def named_terms(text: str) -> set[str]:
    """Islamic finance terms named in the text, e.g. "Apa itu murabaha?" -> {"murabahah"}."""
    words = set(_words(text))
    return {term for term, spellings in TERMS.items() if words & spellings}


def needs_earlier_topic(question: str) -> bool:
    """True if the question only makes sense with the earlier topic.

    "Tell me more", "Is it halal?" and "How is the profit calculated?" -> True.
    "What is ijarah?" -> False (it names its own topic).
    "How do I cook nasi lemak?" -> False (a new, off-topic subject).
    """
    if is_follow_up(question) or refers_back(question):
        return True
    if named_terms(question):
        return False
    return bool(set(_words(question)) & DETAIL_WORDS)


def keep_matching_sources(searched: str, results: list[dict]) -> list[dict]:
    """Drop matches about a different contract from the one asked about.

    "What is murabahah?" can also match the Mudarabah row, because the two
    words look alike to the search model. If the question names a term, keep
    only the rows about that term. If no row names it, keep the results as they are.
    """
    asked = named_terms(searched)
    if not asked:
        return results
    kept = [r for r in results
            if named_terms(f"{r.get('question', '')} {r.get('source', '')}") & asked]
    return kept or results


def last_topic_question(history: list[dict] | None) -> str:
    """The user's last question that got a real answer (one with sources).

    Skips follow-ups ("tell me more") and chit-chat that only got the
    fallback or a greeting ("oh ok", "hi"), so they never replace the topic.
    """
    messages = [m for m in (history or []) if isinstance(m, dict)]
    for i in range(len(messages) - 1, -1, -1):
        if messages[i].get("role") != "user":
            continue
        text = _message_text(messages[i].get("content")).strip()
        reply = messages[i + 1] if i + 1 < len(messages) else {}
        answered = "\n\nSources:" in _message_text(reply.get("content"))
        if text and answered and not is_follow_up(text):
            if needs_earlier_topic(text):
                # "How is the profit calculated?" has no topic of its own, so
                # keep the question before it: "What is murabahah? How is ...?"
                earlier = last_topic_question(messages[:i])
                return f"{earlier} {text}" if earlier else text
            return text
    return ""

# Short replies like "oh ok" or "thanks" are small talk, not questions.
ACKNOWLEDGEMENTS = {
    "ok", "okay", "okey", "okie", "k", "kk", "oh", "ohh", "ohhh", "oo", "ooo", "oooo",
    "oh ok", "oh okay", "oo ok", "ooo ok", "ok ok", "okay okay", "ah ok", "ahh ok",
    "i see", "oh i see", "ah i see", "got it", "noted", "alright", "all right",
    "cool", "nice", "great", "good", "wow", "interesting", "makes sense",
    "that makes sense", "understood", "i understand", "oh i understand", "fair enough",
    "ok noted", "ok got it",
}
ACKNOWLEDGEMENTS_MS = {
    "baik", "baiklah", "faham", "oh faham", "ok faham", "oh baru faham", "baru faham",
    "oo faham", "ooo faham", "oh macam tu", "oo macam tu", "ooo macam tu",
    "macam tu", "macam tu ke", "camtu", "oh camtu", "oo camtu", "ooo camtu",
    "oh gitu", "oo gitu", "gitu", "oh begitu", "begitu", "ok faham dah", "dah faham",
    "faham dah", "saya faham", "aku faham", "ok baik", "ok la", "okla", "ok lah",
    "okay lah", "betul", "patutlah", "oh patutlah", "menarik", "bagus", "mantap",
    "terbaik",
}
THANKS = {
    "thanks", "thank you", "thank you so much", "thanks a lot", "thx", "tq", "tqvm",
    "ty", "thank u", "thanks so much", "many thanks", "thanks again", "ok thanks",
    "ok thank you", "okay thanks", "oh thanks", "great thanks", "nice thanks",
    "thanks for the help", "thank you for the help", "thanks for explaining",
}
THANKS_MS = {
    "terima kasih", "terima kasih banyak", "ribuan terima kasih", "terima kasih ya",
    "ok terima kasih", "baik terima kasih", "terima kasih banyak banyak", "trima kasih",
    "makasih", "tq ya", "tq banyak", "terima kasih atas bantuan",
}
GOODBYES = {
    "bye", "bye bye", "goodbye", "good bye", "see you", "see ya", "see you later",
    "ok bye", "okay bye", "thanks bye", "thank you bye", "bye thanks", "take care",
}
GOODBYES_MS = {
    "selamat tinggal", "jumpa lagi", "jumpa lagi nanti", "ok jumpa lagi", "babai",
    "bai", "chow", "gerak dulu", "saya pergi dulu", "pergi dulu", "terima kasih bye",
}
# Surprised reactions: "oh really", "is it?", "ye ke?".
SURPRISE = {
    "really", "oh really", "ohh really", "wow really", "really ah", "really meh",
    "seriously", "oh seriously", "is it", "oh is it", "is that so", "oh is that so",
    "is that true", "no way", "for real", "wow", "whoa",
}
SURPRISE_MS = {
    "betul ke", "betul ka", "ye ke", "yeke", "oh ye ke", "iye ke", "ya ke", "oh ya ke",
    "serius", "serius ke", "biar betul", "ye ka", "yeka", "eh ye ke", "oh betul ke",
}
# Thinking sounds of any length: "hmm", "hmmmm", "umm", "erm", "uh".
HESITATION = re.compile(r"h+m+|u+m+|e+r+m*|u+h+")


# Common Malay words, used to tell if the user has been writing in Malay.
MALAY_WORDS = {
    "apa", "itu", "tu", "ini", "ni", "adalah", "ialah", "boleh", "saya", "aku", "aq",
    "macam", "mana", "bagaimana", "kenapa", "mengapa", "nape", "maksud", "dalam", "dlm",
    "untuk", "utk", "dengan", "yang", "yg", "tak", "tidak", "x", "nak", "ada", "dan",
    "atau", "bagi", "bg", "kah", "terangkan", "jelaskan", "lagi", "lg", "contoh", "cth",
    "faham", "fhm", "baik", "kewangan", "kwgn", "mcm", "camne", "camana", "duit", "wang",
    "simpan", "hai", "salam", "aslm", "assalamualaikum", "terima", "kasih", "selamat",
    "jumpa", "maceh", "macey",
    "terang", "pasal", "psl", "tentang", "mengenai", "kalau", "kalo", "klu",
    "camtu", "cmtu", "macamtu", "sikit", "skit",
}


def conversation_is_malay(history: list[dict] | None) -> bool:
    """True if the user's last real message (not just "hmm") was in Malay."""
    for msg in reversed(history or []):
        if isinstance(msg, dict) and msg.get("role") == "user":
            words = [w for w in _words(_message_text(msg.get("content")))
                     if not HESITATION.fullmatch(w)]
            if words:
                return bool(set(words) & MALAY_WORDS)
    return False

def last_answer_is_malay(history: list[dict] | None) -> bool:
    """True if the chatbot's last answer was written in Malay."""
    for msg in reversed(history or []):
        if isinstance(msg, dict) and msg.get("role") == "assistant":
            answer = _message_text(msg.get("content")).split("\n\nSources:")[0]
            malay_words = {"ialah", "adalah", "dan", "yang", "untuk", "kepada",
                           "dengan", "dalam", "tidak", "boleh", "secara", "biasanya"}
            return len(set(_words(answer)) & malay_words) >= 2
    return False


def small_talk_reply(question: str, history: list[dict] | None = None) -> str:
    """A friendly reply to "oh ok", "thanks" or "bye"; "" if it is not small talk.

    The reply has no sources, so last_topic_question() skips it and a later
    "tell me more" still refers to the last real question.
    """
    words = _words(question)
    # Drop thinking sounds, so "hmm ok" is treated like "ok".
    text = " ".join(w for w in words if not HESITATION.fullmatch(w))
    has_topic = bool(last_topic_question(history))
        # "ok", "hmm", "tq" and "bye" are used in both languages, so they get
    # a Malay reply if the user has been writing in Malay.
    malay = conversation_is_malay(history) or last_answer_is_malay(history)
    if words and not text:  # only thinking sounds, e.g. "hmm" or "umm"
        if malay:
            if has_topic:
                return ("Tak apa, ambil masa anda! 😊 Kalau ada yang kurang jelas, "
                        'taip "terangkan lagi" atau "contoh".')
            return ("Tak apa, ambil masa anda! 😊 Anda boleh tanya soalan seperti "
                    '"Apa itu murabahah?"')
        if has_topic:
            return ("No worries, take your time! 😊 If something wasn't clear, "
                    'say "tell me more" or "explain it more simply".')
        return ("No worries, take your time! 😊 You can ask me things like "
                '"What is murabahah?" or "What is customer due diligence?"')
    if text in SURPRISE_MS or (text in SURPRISE and malay):
        if has_topic:
            return ('Ya, betul! 😊 Nak saya terangkan dengan lebih lanjut? Taip '
                    '"terangkan lagi" atau "contoh".')
        return 'Ya! 😊 Ada soalan tentang kewangan Islam yang boleh saya bantu?'
    if text in SURPRISE:
        if has_topic:
            return ("Yes, really! 😊 Would you like me to explain it further? "
                    'Just say "tell me more" or "give me an example".')
        return "Yes! 😊 Is there an Islamic finance question I can help you with?"
    if text in ACKNOWLEDGEMENTS_MS or (text in ACKNOWLEDGEMENTS and malay):
        more = ' Atau taip "terangkan lagi" untuk penjelasan lanjut.' if has_topic else ""
        return "Baik! 😊 Ada apa-apa lagi yang boleh saya bantu?" + more
    if text in ACKNOWLEDGEMENTS:
        more = ' Or say "tell me more" and I\'ll explain further.' if has_topic else ""
        return "Glad that helps! 😊 Is there anything else I can help you with?" + more
    if text in THANKS_MS or (text in THANKS and malay):
        return "Sama-sama! 😊 Tanya sahaja jika ada soalan lain."
    if text in THANKS:
        return "You're welcome! 😊 Feel free to ask if you have any other questions."
    if text in GOODBYES_MS or (text in GOODBYES and malay):
        return "Selamat tinggal! 👋 Terima kasih kerana menggunakan FinWiseIQ."
    if text in GOODBYES:
        return "Goodbye! 👋 Thanks for using FinWiseIQ. Come back anytime."
    return ""


# Feelings shown in a message with no finance question (SE3, SE6).
PRAISE_WORDS = {
    "helpful", "useful", "amazing", "awesome", "perfect", "excellent",
    "brilliant", "fantastic", "membantu", "berguna", "hebat",
}
FRUSTRATION_WORDS = {
    "useless", "stupid", "annoying", "frustrating", "frustrated", "terrible",
    "unhelpful", "wrong", "rubbish", "hate", "bodoh", "teruk", "geram", "menyampah",
    "lembap", "bengang", "hampa",
}
WORRY_WORDS = {
    "worried", "worry", "scared", "afraid", "stressed", "stress", "anxious", "nervous",
    "confused", "confusing", "risau", "takut", "bimbang", "keliru", "pening",
}


def emotion_reply(question: str, history: list[dict] | None = None,
                  nothing_found: bool = False) -> str:
    """A caring reply to a message that shows a feeling but asks nothing; "" otherwise.

    Praise and frustration ("This bot is useless", "Wow this is really
    helpful!!") are answered before any search. Worry or confusion with no
    match in the knowledge base gets support instead of the cold fallback.
    """
    words = set(_words(question))
    if named_terms(question) or words & DETAIL_WORDS:
        return ""  # it has a finance topic, so answer it normally
    malay = conversation_is_malay(history) or conversation_is_malay(
        [{"role": "user", "content": question}])
    has_question = "?" in question
    if words & {"not", "tak", "x", "tidak"} and words & PRAISE_WORDS:
        words = (words - PRAISE_WORDS) | {"unhelpful"}  # "not helpful" is a complaint
    if words & FRUSTRATION_WORDS and not has_question:
        if malay:
            return ("Maaf kerana jawapan saya tidak membantu. 🙏 Boleh beritahu topik "
                    "kewangan Islam atau pematuhan yang anda cari? Saya akan cuba "
                    'jelaskan dengan lebih baik, contohnya "Apa itu murabahah?"')
        return ("I'm sorry I haven't been helpful so far. 🙏 Could you tell me which "
                "Islamic finance or compliance topic you're looking for? I'll do my best "
                'to explain it more clearly, for example "What is murabahah?"')
    if words & PRAISE_WORDS and not has_question:
        if malay:
            return "Gembira dapat membantu! 😊 Ada apa-apa lagi yang anda ingin tahu?"
        return "I'm really glad that helped! 😊 Is there anything else you'd like to know?"
    if words & WORRY_WORDS and nothing_found:
        if malay:
            return ("Tak apa, ramai yang rasa begitu bila mula belajar tentang kewangan "
                    "Islam. 😊 Beritahu saya bahagian yang mengelirukan, dan kita "
                    'terangkan satu per satu, contohnya "Apa itu riba?"')
        return ("That's completely understandable, as many people find this topic "
                "confusing at first. 😊 Tell me which part worries you and we can go "
                'through it step by step, for example "What is riba?"')
    return ""


def format_history(history: list[dict] | None) -> str:
    """Turn the last few chat messages into short text for OpenAI (sources removed)."""
    lines = []
    for msg in (history or [])[-MAX_HISTORY_MESSAGES:]:
        if not isinstance(msg, dict) or msg.get("role") not in ("user", "assistant"):
            continue
        text = _message_text(msg.get("content")).split("\n\nSources:")[0].strip()
        if text:
            speaker = "User" if msg["role"] == "user" else "FinWiseIQ"
            lines.append(f"{speaker}: {text[:MAX_MESSAGE_CHARS]}")
    return "\n".join(lines)


def process_question(question: str, history: list[dict] | None = None) -> str:
    """Answer a user question, using earlier messages for follow-ups. Never raises."""
    if not question or not question.strip():
        return EMPTY_MESSAGE
    question = question.strip()

    reply = small_talk_reply(question, history) or emotion_reply(question, history)
    if reply:
        return reply  # small talk or a feeling: no search and no OpenAI call

    results = retrieve_context(question)
    searched = question
    topic = last_topic_question(history)
    uses_history = False
    if topic and needs_earlier_topic(question):
        # "Tell me more" and "How is the profit calculated?" have no topic of
        # their own, and "How is it different from ijarah?" needs the earlier
        # topic too, so search with both.
        searched = f"{topic} {question}"
        combined = retrieve_context(searched)
        if combined:
            results, uses_history = combined, True
        else:
            searched = question
    if not results and named_terms(question):
        # "kalau camtu, pasal riba" scores too low because of the extra Malay
        # words, so search again with just the term: "What is riba?"
        searched = " ".join(f"What is {t}?" for t in sorted(named_terms(question)))
        results = retrieve_context(searched)
    results = keep_matching_sources(searched, results)
    if not results:  # off-topic: OpenAI is NOT called
        # Worry or confusion with nothing to look up gets support, not the fallback.
        reply = emotion_reply(question, history, nothing_found=True)
        if reply:
            return reply
        if conversation_is_malay([{"role": "user", "content": question}]):
            return FALLBACK_MESSAGE_MS
        return FALLBACK_MESSAGE

    context = format_context(results)
    if uses_history:
        # Only follow-ups get the earlier conversation; new questions are sent alone.
        question_for_model = (
            f"CONVERSATION SO FAR:\n{format_history(history)}\n\n"
            f"CURRENT QUESTION:\n{question}"
        )
    else:
        question_for_model = question

    try:
        answer = model.generate_answer(question_for_model, context)
    except Exception as exc:  # API failure, timeout, missing key, etc.
        logger.warning("Answer generation failed: %s", type(exc).__name__)
        return ERROR_MESSAGE

    return f"{answer}\n\nSources:\n{format_sources(results)}"