"""Turning what the user says into memories - transparently, with plain patterns (no model guesswork).

A small language model asked to "extract facts" will confidently invent things about the user, so JARVIS only
recognises explicit first-person statements ("my name is Tony", "I live in London", "my dog is called Rex") and
the user's own "remember that ..." sentences. Each fact gets a *slot* (what it is about, e.g. `location`), which is
how JARVIS notices that "I live in Paris" replaces "I live in London" instead of keeping both.

Passwords, card numbers and similar secrets are never suggested or stored automatically.
"""

import re
from dataclasses import dataclass

CATEGORIES = ("personal", "preference", "work", "relationship", "health", "note")

# ------------------------------------------------------------------------------ helpers
_STOP = frozenset(
    """a an the of to in on at for about with and or but so if then than that this those these it its is are was were be been
    am do does did done have has had having i me my mine myself you your yours we us our they them their he she his her
    what whats who whom whose where when why how which can could would should will shall may might must please tell know
    remember told say said let just really very also too not no yes ok okay hey jarvis there here now any some all
    from by as into over under up down out off again more most much many such own same other another get got""".split()
)
_SYNONYMS = {
    "colour": "color", "colours": "colors", "favourite": "favorite", "favourites": "favorites", "mom": "mother",
    "mum": "mother", "mommy": "mother", "dad": "father", "daddy": "father", "grey": "gray", "behaviour": "behavior",
    "centre": "center", "neighbour": "neighbor", "organisation": "organization",
}
_SYNONYM_GROUPS = [{"mother", "mom", "mum"}, {"father", "dad"}, {"color", "colour"}, {"favorite", "favourite"}, {"job", "work", "occupation"}]


def canon_word(w: str) -> str:
    return _SYNONYMS.get(w, w)


def words(text: str) -> list[str]:
    """Lower-case content words (apostrophe-s removed), for matching and search."""
    out = []
    for w in re.findall(r"[A-Za-z0-9][A-Za-z0-9'’-]*", text.lower()):
        w = re.sub(r"['’]s$", "", w).strip("'’-")
        if len(w) >= 2 and w not in _STOP:
            out.append(canon_word(w))
    return out


def fts_query(text: str, max_terms: int = 12) -> str | None:
    """A safe FTS5 query ("a" OR "b" ...) from free text; None if there is nothing worth searching for."""
    seen: list[str] = []
    for w in words(text):
        if w not in seen:
            seen.append(w)
    terms: list[str] = []
    for w in seen[:max_terms]:
        terms.append(w)
        for group in _SYNONYM_GROUPS:
            if w in group:
                terms.extend(sorted(g for g in group if g != w))
    terms = list(dict.fromkeys(terms))
    return " OR ".join('"' + t.replace('"', "") + '"' for t in terms) if terms else None


def normalize(text: str) -> str:
    """For duplicate detection: lower-case, no punctuation, no leading 'you/your'."""
    t = re.sub(r"[^a-z0-9 ]+", " ", text.lower())
    t = " ".join(canon_word(w) for w in t.split())
    return re.sub(r"^(you|your)\s+", "", t).strip()


def similar(a: str, b: str, threshold: float = 0.85) -> bool:
    na, nb = normalize(a), normalize(b)
    if na == nb:
        return True
    ta, tb = set(na.split()), set(nb.split())
    return bool(ta and tb) and len(ta & tb) / len(ta | tb) >= threshold


# ---------------------------------------------------------------------------- secrets
_SECRET_WORDS = re.compile(
    r"\b(password|passwords|passcode|passphrase|pin(?: code| number)?|cvv|cvc|security code|secret key|api[ _-]?key|"
    r"access token|auth(?:entication)? token|private key|ssn|social security(?: number)?|credit card|debit card|"
    r"card number|iban|account number|routing number|seed phrase|recovery phrase)\b",
    re.I,
)
_LONG_NUMBER = re.compile(r"(?:\d[ -]?){12,}")
_TOKENISH = re.compile(r"\b(?:sk|pk|ghp|gho|xox[bap]|AKIA|hf)[-_][A-Za-z0-9_-]{16,}\b|\b[A-Za-z0-9+/=_-]{32,}\b")


def secret_reason(text: str) -> str | None:
    """Why `text` looks like a credential / financial secret (None if it doesn't)."""
    m = _SECRET_WORDS.search(text)
    if m:
        return f"it mentions a {m.group(1).lower()}"
    if _LONG_NUMBER.search(text):
        return "it contains a long number (like a card or account number)"
    if _TOKENISH.search(text):
        return "it looks like an access key or token"
    return None


# --------------------------------------------------------------------------- the model
@dataclass
class Fact:
    text: str  # how it is stored and shown: "Your name is Tony"
    slot: str | None  # what it is about; one memory per slot
    value: str | None
    category: str = "note"
    sensitive: bool = False  # health etc.: may be saved when the user asks, but never automatically


_CUT = re.compile(r"\s+(?:and|but|because|so|since|when|while|although|though|which|who|that|right now|these days|at the moment|for)\b.*$", re.I)
_BAD_VALUES = frozenset(
    "it that this them him her there here later back now soon tomorrow today tonight maybe not what who how when why "
    "the a an to be you your me my so very just also still going trying".split()
)


def _clean_value(v: str, max_words: int = 5) -> str | None:
    v = _CUT.sub("", v.strip())
    v = re.split(r"[,.;!?\n]", v)[0].strip(" '\"“”‘’-")
    parts = v.split()
    if not parts or len(parts) > max_words or len(v) > 60:
        return None
    if parts[0].lower() in _BAD_VALUES:
        return None
    return v


def _title(v: str) -> str:
    return " ".join(p[:1].upper() + p[1:] if p.islower() else p for p in v.split())


_REL = {"mom": "mother", "mum": "mother", "dad": "father", "mommy": "mother", "daddy": "father", "bf": "boyfriend", "gf": "girlfriend"}
_RELATIONS = (
    "dog|cat|wife|husband|partner|girlfriend|boyfriend|brother|sister|mother|mom|mum|father|dad|son|daughter|boss|"
    "friend|best friend|pet|parrot|horse|rabbit|fish|hamster|manager|colleague|roommate|neighbour|neighbor|teacher|doctor"
)

_NAME = re.compile(r"\b(?:my name(?:'s|’s| is)|(?:you can |please )?call me|i(?:'m| am) called|i go by)\s+(?P<v>[A-Za-z][A-Za-z'’-]*(?:\s+[A-Za-z][A-Za-z'’-]*){0,2})", re.I)
_LIVE = re.compile(r"\bi (?:currently |now |still )?(?:live|stay|reside)(?: in| at)\s+(?P<v>.+)", re.I)
_FROM = re.compile(r"\bi(?:'m| am) from\s+(?P<v>.+)", re.I)
_WORK_AS = re.compile(r"\b(?:i work as|my (?:job|occupation|profession) is)\s+(?:an? |the )?(?P<v>.+)", re.I)
_WORK_AT = re.compile(r"\bi work (?:at|for)\s+(?P<v>.+)", re.I)
_BIRTHDAY = re.compile(r"\bmy birthday (?:is|falls on)\s+(?:on )?(?P<v>.+)", re.I)
_FAVORITE = re.compile(r"\bmy fav(?:ou?rite)\s+(?P<what>[a-z][a-z ]{1,24}?)\s+(?:is|are)\s+(?P<v>.+)", re.I)
_PREF = re.compile(r"\bi (?:really |absolutely |truly )?(?P<verb>like|love|enjoy|prefer|hate|dislike|can't stand|can’t stand|am a fan of)\s+(?P<v>.+)", re.I)
_RELATION = re.compile(
    rf"\bmy (?P<rel>{_RELATIONS})(?:'s|’s)?\s+(?:name\s+)?(?:is|are)\s+(?:called |named )?(?P<v>[A-Za-z][A-Za-z'’-]*(?:\s+[A-Za-z][A-Za-z'’-]*){{0,2}})",
    re.I,
)
_HAVE_PET = re.compile(rf"\bi have (?:an? |two |three )?(?P<rel>{_RELATIONS})\s+(?:called|named)\s+(?P<v>[A-Za-z][A-Za-z'’-]*)", re.I)
_ALLERGY = re.compile(r"\bi(?:'m| am) allergic to\s+(?P<v>.+)", re.I)
_NOT_STATEMENT = re.compile(r"^\s*(?:if|when|what|who|where|why|how|do you|can you|could you|would you|did you|are you|is it|should i|maybe|suppose|imagine)\b", re.I)
_PREF_SKIP = re.compile(r"^(?:it|that|this|you|how|when|what|the idea|being|doing|to be|them|him|her)\b", re.I)


def _slotkey(s: str) -> str:
    return " ".join(canon_word(w) for w in re.sub(r"[^a-z0-9 ]+", " ", s.lower()).split())


def extract_facts(message: str, limit: int = 3) -> list[Fact]:
    """Facts the user states about themselves in `message` (explicit first-person patterns only)."""
    facts: list[Fact] = []
    for sentence in re.split(r"(?<=[.!?])\s+|\n+", message.strip()):
        s = sentence.strip()
        if not s or s.endswith("?") or _NOT_STATEMENT.match(s):
            continue
        f = _fact_from_sentence(s)
        if f and not any(x.slot == f.slot for x in facts):
            facts.append(f)
        if len(facts) >= limit:
            break
    return facts


def _fact_from_sentence(s: str) -> Fact | None:
    if secret_reason(s):
        return None
    m = _NAME.search(s)
    if m:
        v = _clean_value(m["v"], 3)
        if v and not any(w.lower() in _BAD_VALUES for w in v.split()):
            return Fact(f"Your name is {_title(v)}", "name", _title(v), "personal")
    m = _RELATION.search(s) or _HAVE_PET.search(s)
    if m:
        rel = _REL.get(m["rel"].lower(), m["rel"].lower())
        v = _clean_value(m["v"], 3)
        if v and v.lower() not in _BAD_VALUES:
            return Fact(f"Your {rel}'s name is {_title(v)}", f"rel:{rel}", _title(v), "relationship")
    m = _LIVE.search(s)
    if m and (v := _clean_value(m["v"], 5)):
        return Fact(f"You live in {_title(v)}", "location", _title(v), "personal")
    m = _FROM.search(s)
    if m and (v := _clean_value(m["v"], 5)):
        return Fact(f"You are from {_title(v)}", "hometown", _title(v), "personal")
    m = _WORK_AS.search(s)
    if m and (v := _clean_value(m["v"], 5)):
        return Fact(f"You work as {_article(v)}{v}", "job:role", v.lower(), "work")
    m = _WORK_AT.search(s)
    if m and (v := _clean_value(m["v"], 5)):
        return Fact(f"You work at {_title(v)}", "job:employer", _title(v), "work")
    m = _BIRTHDAY.search(s)
    if m and (v := _clean_value(m["v"], 5)):
        return Fact(f"Your birthday is {v}", "birthday", v, "personal")
    m = _FAVORITE.search(s)
    if m:
        what, v = m["what"].strip().lower(), _clean_value(m["v"], 6)
        if v and what and what not in ("is",):
            return Fact(f"Your favorite {canon_word(what)} is {v}", f"favorite:{_slotkey(what)}", v.lower(), "preference")
    m = _ALLERGY.search(s)
    if m and (v := _clean_value(m["v"], 5)):
        return Fact(f"You are allergic to {v}", f"allergy:{_slotkey(v)}", "allergic", "health", sensitive=True)
    m = _PREF.search(s)
    if m and not _PREF_SKIP.match(m["v"].strip()):
        v = _clean_value(m["v"], 6)
        if v and len(v) > 2:
            verb = m["verb"].lower().replace("’", "'")
            negative = verb in ("hate", "dislike", "can't stand")
            word = {"like": "like", "love": "love", "enjoy": "enjoy", "prefer": "prefer", "hate": "hate", "dislike": "dislike",
                    "can't stand": "can't stand", "am a fan of": "are a fan of"}[verb]
            return Fact(f"You {word} {v}", f"pref:{_slotkey(v)}", "dislike" if negative else "like", "preference")
    return None


def _article(v: str) -> str:
    return "" if v.lower().startswith(("a ", "an ", "the ")) else ("an " if v[:1].lower() in "aeiou" else "a ")


# --------------------------------------------------------- explicit "remember ..." text
_PRONOUNS = [
    (r"\bi'm\b", "you're"), (r"\bi’m\b", "you're"), (r"\bi am\b", "you are"), (r"\bi was\b", "you were"),
    (r"\bi've\b", "you've"), (r"\bi’ve\b", "you've"), (r"\bi'll\b", "you'll"), (r"\bi'd\b", "you'd"),
    (r"\bmyself\b", "yourself"), (r"\bmine\b", "yours"), (r"\bmy\b", "your"), (r"\bme\b", "you"), (r"\bi\b", "you"),
]
_HEALTH = re.compile(r"\b(allerg\w*|medicat\w*|diagnos\w*|doctor|blood (?:pressure|type|sugar)|prescri\w*|diabet\w*|asthma|surgery|therapy)\b", re.I)
_WORKISH = re.compile(r"\b(work|job|office|company|boss|meeting|salary|career|project|client|deadline)\b", re.I)
_PREFISH = re.compile(r"\b(like|love|hate|prefer|enjoy|favou?rite|dislike)\b", re.I)
_RELISH = re.compile(rf"\b(?:{_RELATIONS}|family|wife|husband)\b", re.I)


def to_second_person(text: str) -> str:
    out = text.strip()
    for pat, rep in _PRONOUNS:
        out = re.sub(pat, rep, out, flags=re.I)
    out = " ".join(out.split()).rstrip(" .!;")
    return out[:1].upper() + out[1:]


_FIRST = [
    (r"\byou're\b", "I'm"), (r"\byou’re\b", "I'm"), (r"\byou are\b", "I am"), (r"\byou were\b", "I was"),
    (r"\byou've\b", "I've"), (r"\byou'll\b", "I'll"), (r"\byourself\b", "myself"), (r"\byours\b", "mine"),
    (r"\byour\b", "my"), (r"\byou\b", "I"),
]
_STORED_FORM = re.compile(r"^\s*(?:you|your|you're|you’re|yours|yourself)\b", re.I)


def to_first_person(text: str) -> str:
    """The inverse of to_second_person, so a stored memory ("Your name is Tony") can be re-read as a fact."""
    out = text.strip()
    for pat, rep in _FIRST:
        out = re.sub(pat, rep, out, flags=re.I)
    return out


def guess_category(text: str) -> str:
    if _HEALTH.search(text):
        return "health"
    if _RELISH.search(text):
        return "relationship"
    if _WORKISH.search(text):
        return "work"
    if _PREFISH.search(text):
        return "preference"
    return "note"


def fact_from_statement(text: str) -> Fact:
    """What the user explicitly asked to be remembered: a recognised fact (with a slot) if it is one, else a note."""
    raw = text.strip().rstrip(" .!")
    # a suggestion or an edited memory arrives in its stored second-person form ("Your name is Tony")
    found = extract_facts(to_first_person(raw) if _STORED_FORM.match(raw) else raw, 1)
    if found:
        return found[0]
    converted = to_second_person(raw)
    return Fact(converted, None, None, guess_category(converted), sensitive=guess_category(converted) == "health")
