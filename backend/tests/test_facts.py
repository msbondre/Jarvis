"""What JARVIS will (and will not) consider a fact about the user."""

import pytest

from jarvis.brain.facts import extract_facts, fact_from_statement, fts_query, normalize, secret_reason, similar, words


def one(text):
    facts = extract_facts(text)
    assert len(facts) == 1, f"{text!r} -> {facts}"
    return facts[0]


@pytest.mark.parametrize(
    "text,stored,slot,value",
    [
        ("My name is Tony", "Your name is Tony", "name", "Tony"),
        ("my name is tony stark", "Your name is Tony Stark", "name", "Tony Stark"),
        ("Call me Tony.", "Your name is Tony", "name", "Tony"),
        ("I live in London", "You live in London", "location", "London"),
        ("I live in New York because of my job", "You live in New York", "location", "New York"),
        ("I'm from Mumbai", "You are from Mumbai", "hometown", "Mumbai"),
        ("I work as a nurse", "You work as a nurse", "job:role", "nurse"),
        ("I work as an engineer", "You work as an engineer", "job:role", "engineer"),
        ("I work at Google", "You work at Google", "job:employer", "Google"),
        ("My birthday is March 5th", "Your birthday is March 5th", "birthday", "March 5th"),
        ("My favourite colour is blue", "Your favorite color is blue", "favorite:color", "blue"),
        ("My favorite food is pizza", "Your favorite food is pizza", "favorite:food", "pizza"),
        ("My dog is called Rex", "Your dog's name is Rex", "rel:dog", "Rex"),
        ("My wife's name is Sara", "Your wife's name is Sara", "rel:wife", "Sara"),
        ("my boss is Sarah", "Your boss's name is Sarah", "rel:boss", "Sarah"),
        ("My mom is Linda", "Your mother's name is Linda", "rel:mother", "Linda"),
        ("I have a cat named Luna", "Your cat's name is Luna", "rel:cat", "Luna"),
        ("I love pizza", "You love pizza", "pref:pizza", "like"),
        ("I really hate mushrooms", "You hate mushrooms", "pref:mushrooms", "dislike"),
        ("I'm allergic to peanuts", "You are allergic to peanuts", "allergy:peanuts", "allergic"),
    ],
)
def test_recognised_statements(text, stored, slot, value):
    f = one(text)
    assert (f.text, f.slot, f.value) == (stored, slot, value)


def test_spelling_variants_share_one_slot():
    """'favourite colour' and 'favorite color' must be the SAME fact, or the two would never be reconciled."""
    assert one("My favourite colour is blue").slot == one("My favorite color is red").slot == "favorite:color"
    assert one("my mom is Linda").slot == one("My mother is Linda").slot


def test_health_facts_are_marked_sensitive():
    assert one("I'm allergic to peanuts").sensitive is True
    assert one("My name is Tony").sensitive is False


@pytest.mark.parametrize(
    "text",
    [
        "What is my name?", "What's my name", "Do you know my name is Tony", "If I live in Paris what should I visit?",
        "Can you tell me where I live", "How do I like my coffee?", "I like it", "I love how you explain things",
        "I hate that", "Call me later", "Call me back tomorrow", "I live in", "I work at", "Hello there",
        "What's the weather like?", "I think my name is not important", "Maybe my name is Tony",
        "My password is hunter2", "I work at the company whose password is abc",
    ],
)
def test_things_that_are_not_facts(text):
    assert extract_facts(text) == []


def test_several_facts_in_one_message_and_a_cap():
    facts = extract_facts("My name is Tony. I live in London. I work as a pilot. I love jazz.")
    assert [f.slot for f in facts] == ["name", "location", "job:role"]  # capped at 3
    assert [f.slot for f in extract_facts("I live in Paris. I live in Rome.")] == ["location"]  # one per slot


# ----------------------------------------------------------------------- explicit "remember ..."
@pytest.mark.parametrize(
    "text,stored",
    [
        ("my wifi network is Home5G", "Your wifi network is Home5G"),
        ("I'm meeting Sam on Friday", "You're meeting Sam on Friday"),
        ("I was born in 1990", "You were born in 1990"),
        ("the meeting room code for me is 42", "The meeting room code for you is 42"),
        ("I prefer window seats on flights.", "You prefer window seats on flights"),
    ],
)
def test_explicit_statements_become_second_person_notes(text, stored):
    f = fact_from_statement(text)
    assert f.text == stored


def test_explicit_statement_that_is_a_known_fact_gets_its_slot():
    f = fact_from_statement("my name is Tony")
    assert (f.text, f.slot, f.value) == ("Your name is Tony", "name", "Tony")


def test_categories_are_guessed():
    assert fact_from_statement("I take medication every morning").category == "health"
    assert fact_from_statement("my dog needs a walk at six").category == "relationship"
    assert fact_from_statement("the project deadline is Friday").category == "work"
    assert fact_from_statement("I prefer window seats").category == "preference"
    assert fact_from_statement("the code is 42").category == "note"


# --------------------------------------------------------------------------------- secrets
@pytest.mark.parametrize(
    "text",
    [
        "my password is hunter2", "the PIN code is 4321", "my credit card number is 4111 1111 1111 1111",
        "api key sk-abcdefghijklmnopqrstuvwxyz123456", "my ssn is 123-45-6789", "4111-1111-1111-1111",
        "token ghp_abcdefghijklmnopqrstuvwxyz0123456789", "my recovery phrase is apple pear",
    ],
)
def test_secrets_are_detected(text):
    assert secret_reason(text)


@pytest.mark.parametrize("text", ["my name is Tony", "call mom at 5", "my favourite number is 42", "the year is 2026", "I live at 12 Baker Street"])
def test_ordinary_text_is_not_a_secret(text):
    assert secret_reason(text) is None


# ------------------------------------------------------------------------ search helpers
def test_words_drop_filler_and_normalise():
    assert words("What's my dog's name?") == ["dog", "name"]
    assert words("My favourite colour") == ["favorite", "color"]


def test_fts_query_is_safe_and_expands_synonyms():
    q = fts_query("what's my favourite colour?")
    assert q == '"favorite" OR "favourite" OR "color" OR "colour"'
    assert fts_query("what is my dog's name") == '"dog" OR "name"'
    assert fts_query("what do you know?") is None  # nothing but filler
    # user text can never smuggle FTS syntax in: every term is a quoted literal with no inner quotes
    terms = fts_query('say "hi" there OR NOT near(x)').split(" OR ")
    assert all(t.startswith('"') and t.endswith('"') and t.count('"') == 2 for t in terms)


def test_fts_query_never_passes_raw_operators():
    q = fts_query("dog* OR (cat) NEAR/3 rex -thing")
    for tok in q.split(" OR "):
        assert tok.startswith('"') and tok.endswith('"') and "*" not in tok and "(" not in tok


def test_similarity_for_duplicates():
    assert similar("Your name is Tony", "you name is tony.")
    assert similar("You live in London", "You live in london")
    assert not similar("Your name is Tony", "Your name is Tom")
    assert normalize("Your favourite Colour is Blue!") == "favorite color is blue"


# ------------------------------------------- stored (second-person) text is understood too
@pytest.mark.parametrize(
    "stored, slot",
    [("Your name is Tony", "name"), ("You live in Pune", "location"), ("Your favorite color is blue", "favorite:color"),
     ("Your birthday is March 3", "birthday"), ("You work as a nurse", "job:role")],
)
def test_a_stored_memory_is_re_read_as_the_same_fact(stored, slot):
    from jarvis.brain.facts import fact_from_statement

    f = fact_from_statement(stored)
    assert f.slot == slot and f.text.lower() == stored.lower()  # same slot, so edits and accepted suggestions can never duplicate or contradict


def test_unrecognised_second_person_text_stays_a_note():
    from jarvis.brain.facts import fact_from_statement

    f = fact_from_statement("You once met a famous astronaut")
    assert f.slot is None and f.text == "You once met a famous astronaut"


def test_first_person_round_trip():
    from jarvis.brain.facts import to_first_person, to_second_person

    assert to_first_person(to_second_person("I'm allergic to nuts and my dog barks")) == "I'm allergic to nuts and my dog barks"
