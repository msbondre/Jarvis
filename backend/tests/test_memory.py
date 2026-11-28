"""The memory service: create / retrieve / edit / delete, duplicates, contradictions, secrets, persistence."""

import pytest

from jarvis.brain.facts import extract_facts, fact_from_statement
from jarvis.core.config import Settings
from jarvis.core.errors import InvalidInputError, LimitReachedError, NotFoundError, SensitiveContentError
from jarvis.db.database import Database, init_db
from jarvis.services.memory import MemoryConflictError, MemoryService


def make(tmp_path, **settings):
    path = tmp_path / "j.db"
    init_db(path)
    s = Settings(data_dir=tmp_path, frontend_dist=tmp_path / "x", **settings)
    return MemoryService(Database(path), s)


def fact(text):
    return extract_facts(text)[0]


# -------------------------------------------------------------------------------- create
def test_add_and_read_back(tmp_path):
    svc = make(tmp_path)
    r = svc.add(fact("My name is Tony"), source="explicit", conversation_id="c1")
    assert r.status == "created"
    m = svc.get(r.memory.id)
    assert (m.text, m.slot, m.source, m.category, m.conversation_id, m.use_count) == ("Your name is Tony", "name", "explicit", "personal", "c1", 0)
    assert svc.count() == 1


def test_a_plain_string_is_treated_as_the_user_s_own_words(tmp_path):
    svc = make(tmp_path)
    m = svc.add("my wifi network is Home5G", source="manual").memory
    assert m.text == "Your wifi network is Home5G" and m.slot is None


def test_exact_duplicates_are_ignored(tmp_path):
    svc = make(tmp_path)
    a = svc.add(fact("My name is Tony")).memory
    r = svc.add(fact("my name is tony"))
    assert r.status == "duplicate" and r.memory.id == a.id
    assert svc.count() == 1


def test_near_duplicate_notes_are_ignored(tmp_path):
    svc = make(tmp_path)
    svc.add("the meeting room code is 42")
    assert svc.add("The meeting room code is 42.").status == "duplicate"
    assert svc.add("the meeting room code is 43").status == "created"  # a different note: kept (no slot to compare)
    assert svc.count() == 2


def test_a_newer_answer_replaces_the_old_one_instead_of_contradicting_it(tmp_path):
    svc = make(tmp_path)
    old = svc.add(fact("I live in London")).memory
    r = svc.add(fact("I live in Paris"), source="explicit")
    assert r.status == "updated" and r.previous == "You live in London" and r.memory.id == old.id
    m = svc.get(old.id)
    assert (m.text, m.previous_text, m.source) == ("You live in Paris", "You live in London", "explicit")
    assert svc.count() == 1  # never two answers to "where do I live?"


def test_like_then_dislike_is_a_contradiction_not_two_memories(tmp_path):
    svc = make(tmp_path)
    svc.add(fact("I love mushrooms"))
    r = svc.add(fact("I hate mushrooms"))
    assert r.status == "updated" and r.memory.text == "You hate mushrooms" and svc.count() == 1


def test_preview_reports_what_adding_would_do(tmp_path):
    svc = make(tmp_path)
    assert svc.preview(fact("My name is Tony")) is None
    svc.add(fact("My name is Tony"))
    assert svc.preview(fact("My name is Tony")).status == "duplicate"
    p = svc.preview(fact("My name is Tom"))
    assert p.status == "updated" and p.previous == "Your name is Tony"
    assert svc.get(p.memory.id).text == "Your name is Tony"  # previewing changed nothing


# ------------------------------------------------------------------------- safety limits
def test_secrets_are_refused_unless_explicitly_allowed(tmp_path):
    svc = make(tmp_path)
    with pytest.raises(SensitiveContentError) as e:
        svc.add("my password is hunter2")
    assert "password" in e.value.message and svc.count() == 0
    assert svc.add("my password is hunter2", allow_sensitive=True).status == "created"


def test_empty_and_overlong_text(tmp_path):
    svc = make(tmp_path, memory_max_text_chars=40)
    with pytest.raises(InvalidInputError):
        svc.add("   ")
    with pytest.raises(InvalidInputError) as e:
        svc.add("x" * 41)
    assert "40" in e.value.message


def test_capacity_limit(tmp_path):
    svc = make(tmp_path, memory_max_items=2)
    svc.add("note one")
    svc.add("a completely different note two")
    with pytest.raises(LimitReachedError):
        svc.add("note three")
    assert svc.count() == 2


# ---------------------------------------------------------------------- list and search
def test_listing_filters_and_text_search(tmp_path):
    svc = make(tmp_path)
    svc.add(fact("My name is Tony"))
    svc.add(fact("My dog is called Rex"))
    svc.add("100% sure the code is a_b")
    assert [m.slot for m in svc.find(category="relationship")] == ["rel:dog"]
    assert len(svc.find(q="DOG")) == 1  # case-insensitive substring
    assert len(svc.find(q="100%")) == 1 and len(svc.find(q="a_b")) == 1  # % and _ are literal, not wildcards
    assert svc.find(q="%") != svc.find() or len(svc.find(q="%")) == 1
    assert len(svc.find(limit=2)) == 2 and len(svc.find(limit=2, offset=2)) == 1


def test_search_finds_relevant_memories_and_ignores_the_rest(tmp_path):
    svc = make(tmp_path)
    for t in ("My name is Tony", "My dog is called Rex", "I live in London", "My favourite colour is blue", "I love jazz"):
        svc.add(fact(t))
    assert svc.search("What's my dog's name?")[0].slot == "rel:dog"
    assert svc.search("Where do I live?")[0].slot == "location"
    assert svc.search("what is my favorite color")[0].slot == "favorite:color"  # US spelling finds UK spelling
    assert svc.search("what is the capital of France?") == []  # nothing relevant => nothing injected
    assert svc.search("what do you know?") == []  # only filler words
    assert len(svc.search("name", limit=1)) == 1


def test_search_handles_hostile_input(tmp_path):
    svc = make(tmp_path)
    svc.add(fact("My name is Tony"))
    for q in ['name" OR 1=1 --', "name*", "(((", "NEAR(", "name AND", "'; DROP TABLE memories;--", ""]:
        svc.search(q)  # must not raise
    assert svc.count() == 1


def test_using_a_memory_is_recorded(tmp_path):
    svc = make(tmp_path)
    m = svc.add(fact("My name is Tony")).memory
    svc.touch([m.id])
    svc.touch([m.id])
    got = svc.get(m.id)
    assert got.use_count == 2 and got.last_used_at is not None


def test_core_profile_is_the_name(tmp_path):
    svc = make(tmp_path)
    assert svc.core() == []
    svc.add(fact("I live in London"))
    assert svc.core() == []
    svc.add(fact("My name is Tony"))
    assert [m.slot for m in svc.core()] == ["name"]


# ---------------------------------------------------------------------------- edit
def test_editing_text_records_the_previous_wording(tmp_path):
    svc = make(tmp_path)
    m = svc.add("the gate code is 42").memory
    e = svc.update(m.id, text="the gate code is 4242")
    assert (e.text, e.previous_text, e.source) == ("The gate code is 4242", "The gate code is 42", "manual")


def test_editing_category_only(tmp_path):
    svc = make(tmp_path)
    m = svc.add("the gate code is 42").memory
    assert svc.update(m.id, category="work").category == "work"
    with pytest.raises(InvalidInputError):
        svc.update(m.id, category="gossip")


def test_editing_a_note_into_a_known_fact_gives_it_a_slot_and_reconciles(tmp_path):
    svc = make(tmp_path)
    svc.add(fact("My name is Tony"))
    note = svc.add("something about names").memory
    with pytest.raises(MemoryConflictError) as e:  # would become a SECOND 'name' memory
        svc.update(note.id, text="my name is Bob")
    assert "Your name is Tony" in e.value.message and e.value.status_code == 409
    assert svc.get(note.id).text == "Something about names"  # the failed edit changed nothing


def test_editing_cannot_smuggle_in_a_secret_or_blank(tmp_path):
    svc = make(tmp_path)
    m = svc.add("the gate code is 42").memory
    with pytest.raises(SensitiveContentError):
        svc.update(m.id, text="my password is hunter2")
    with pytest.raises(InvalidInputError):
        svc.update(m.id, text="  ")


def test_edit_keeps_search_in_sync(tmp_path):
    svc = make(tmp_path)
    m = svc.add("the gate code is 42").memory
    assert svc.search("gate code")
    svc.update(m.id, text="the garage number is 7")
    assert svc.search("gate code") == [] and svc.search("garage")[0].id == m.id


# --------------------------------------------------------------------------- delete
def test_delete_one_many_and_all(tmp_path):
    svc = make(tmp_path)
    ids = [svc.add(f"note number {w}").memory.id for w in ("alpha", "bravo", "charlie", "delta")]
    assert svc.delete(ids[0]).text == "Note number alpha"
    with pytest.raises(NotFoundError):
        svc.get(ids[0])
    with pytest.raises(NotFoundError):
        svc.delete(ids[0])
    assert svc.delete_many(ids[1:3]) == 2 and svc.count() == 1
    assert svc.delete_all() == 1 and svc.count() == 0
    assert svc.search("delta") == []  # gone from the search index too


def test_deleting_frees_the_slot(tmp_path):
    svc = make(tmp_path)
    m = svc.add(fact("My name is Tony")).memory
    svc.delete(m.id)
    assert svc.add(fact("My name is Tom")).status == "created"


# -------------------------------------------------------------------------- persistence
def test_memories_survive_a_restart(tmp_path):
    first = make(tmp_path)
    first.add(fact("My name is Tony"), source="explicit")
    first.add(fact("My dog is called Rex"))
    second = make(tmp_path)  # new service + init_db again, as at program start
    assert second.count() == 2
    assert second.search("dog's name")[0].text == "Your dog's name is Rex"
    assert second.add(fact("My name is Tony")).status == "duplicate"  # duplicate detection works across restarts too


def test_export_is_plain_data(tmp_path):
    svc = make(tmp_path)
    svc.add(fact("My name is Tony"))
    (row,) = svc.export()
    assert row["text"] == "Your name is Tony" and "slot" in row and "value" not in row


def test_fact_from_statement_round_trips_through_the_service(tmp_path):
    svc = make(tmp_path)
    r = svc.add(fact_from_statement("I'm allergic to peanuts"), source="explicit")
    assert r.memory.category == "health" and r.memory.slot == "allergy:peanuts"
