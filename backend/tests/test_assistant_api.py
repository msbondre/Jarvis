"""Phase 7 end to end: chat + memory + tasks + history through the real FastAPI app (Ollama mocked)."""

import httpx
import pytest
from fastapi.testclient import TestClient

from jarvis.main import create_app
from test_chat import fake_ollama, make_settings, parse_sse, user

CONV = "conv-test-0001"


class FakeToaster:
    enabled = True
    last = {"ok": None, "at": None, "error": None}

    def __init__(self, ok=True):
        self.ok, self.sent = ok, []

    @staticmethod
    def supported():
        return True

    @property
    def active(self):
        return True

    def send(self, title, body):
        self.sent.append((title, body))
        self.last = {"ok": self.ok, "at": 1.0, "error": None if self.ok else "boom"}
        return self.ok

    def notify(self, title, body):
        self.sent.append((title, body))


def make_client(tmp_path, calls=None, reply="Hello, sir.", toaster=None, **settings):
    app = create_app(make_settings(tmp_path, reminder_poll_seconds=0.2, **settings), httpx.MockTransport(fake_ollama(calls, reply=reply)), notifier=toaster or FakeToaster())
    return TestClient(app)


@pytest.fixture
def client(tmp_path):
    with make_client(tmp_path) as c:
        yield c


def say(client, text, conv=CONV, **extra):
    r = client.post("/api/chat", json={"messages": [user(text)], "conversation_id": conv, **extra})
    assert r.status_code == 200, r.text
    return r.json()


# ======================================================================== commands over chat
def test_a_command_is_answered_by_code_without_calling_the_model(tmp_path):
    calls = []
    with make_client(tmp_path, calls) as c:
        body = say(c, "remember that my name is Tony")
        assert body["source"] == "command" and "Your name is Tony" in body["message"]["content"] and body["actions"][0]["type"] == "memory_saved"
        assert calls == []  # the model was never asked
        assert c.get("/api/memories").json()["items"][0]["text"] == "Your name is Tony"


def test_streaming_a_command_gives_delta_actions_done(client):
    r = client.post("/api/chat/stream", json={"messages": [user("add a task to buy milk")], "conversation_id": CONV})
    ev = parse_sse(r.text)
    assert [e["type"] for e in ev] == ["delta", "actions", "done"]
    assert "Buy milk" in ev[0]["content"] and ev[1]["actions"][0]["type"] == "task_created" and ev[2]["source"] == "command"
    assert client.get("/api/tasks").json()["items"][0]["title"] == "Buy milk"


def test_multi_turn_reminder_flow_over_the_api(client):
    assert "When should I remind you" in say(client, "remind me to water the plants")["message"]["content"]
    assert client.get("/api/tasks").json()["counts"]["reminders_open"] == 0
    assert "saved a reminder" in say(client, "in 2 hours")["message"]["content"]
    assert client.get("/api/tasks?kind=reminder").json()["items"][0]["title"] == "Water the plants"


def test_forgetting_over_chat_requires_a_yes(client):
    say(client, "remember that I like tea")
    assert "Forget" in say(client, "forget that I like tea")["message"]["content"]
    assert client.get("/api/memories").json()["count"] == 1
    say(client, "yes")
    assert client.get("/api/memories").json()["count"] == 0


# ======================================================================== memory in the prompt
def test_relevant_memories_reach_the_model_and_irrelevant_ones_do_not(tmp_path):
    calls = []
    with make_client(tmp_path, calls) as c:
        c.post("/api/memories", json={"text": "My sister's name is Priya"})
        c.post("/api/memories", json={"text": "I like green tea"})
        c.post("/api/memories", json={"text": "I work at a bakery on Elm Street"})
        body = say(c, "Describe my sister")
    system = calls[0]["messages"][0]["content"]
    assert "Priya" in system and "green tea" not in system and "bakery" not in system  # only what is relevant
    assert [m["text"] for m in body["memories_used"]] == ["Your sister's name is Priya"]


def test_without_matching_memories_the_prompt_has_no_memory_section(tmp_path):
    calls = []
    with make_client(tmp_path, calls) as c:
        c.post("/api/memories", json={"text": "I like green tea"})
        body = say(c, "What is the capital of France?")
    assert "green tea" not in calls[0]["messages"][0]["content"] and body["memories_used"] == []


def test_the_whole_memory_database_is_never_sent(tmp_path):
    calls = []
    with make_client(tmp_path, calls) as c:
        for i in range(60):
            c.post("/api/memories", json={"text": f"I own a bicycle named Bike{i}"})
        say(c, "Tell me about my bicycle")
    system = calls[0]["messages"][0]["content"]
    assert system.count("Bike") <= 5 and len(system) < 2500  # capped by memory_context_limit and memory_context_chars


def test_the_user_can_turn_memory_context_off_per_request(tmp_path):
    calls = []
    with make_client(tmp_path, calls) as c:
        c.post("/api/memories", json={"text": "My sister's name is Priya"})
        say(c, "Describe my sister", memory=False)
    assert "Priya" not in calls[0]["messages"][0]["content"]


def test_extra_prompt_blocks_are_only_added_when_the_message_needs_them(tmp_path):
    calls = []
    with make_client(tmp_path, calls) as c:
        say(c, "Write a short story about a dragon")
        say(c, "Please set an alarm for my dentist appointment next week", conv="conv-test-0002")
        say(c, "Roughly how many days are in a leap year?", conv="conv-test-0003")
    story, alarm, today = (calls[i]["messages"][0]["content"] for i in range(3))
    # an ordinary request gets the plain prompt: measured, any extra block made the small model refuse more often
    assert story == make_settings(tmp_path).system_prompt
    assert "Current date and time:" in alarm and "cannot do that yourself and must not say you did" in alarm
    assert "Current date and time:" in today and "must not say you did" not in today


def test_with_memory_disabled_nothing_is_used_or_saved(tmp_path):
    calls = []
    with make_client(tmp_path, calls, memory_enabled=False) as c:
        assert "Memory is turned off" in say(c, "remember that I like tea")["message"]["content"]
        assert c.get("/api/memories").status_code == 422
        say(c, "I like tea and my name is Tony")
        assert "Tony" not in calls[0]["messages"][0]["content"]


# ======================================================================== honesty
def test_a_false_claim_from_the_model_gets_a_correction(tmp_path):
    with make_client(tmp_path, reply="Sure! I've set a reminder for 5 PM tomorrow.") as c:
        text = say(c, "I should probably call mom tomorrow")["message"]["content"]
        assert "haven't actually saved or scheduled anything" in text
        assert c.get("/api/tasks").json()["counts"]["reminders_open"] == 0  # and it really didn't


def test_the_correction_also_arrives_when_streaming(tmp_path):
    with make_client(tmp_path, reply="Done, I've created a task for you.") as c:
        ev = parse_sse(c.post("/api/chat/stream", json={"messages": [user("blah blah blah")]}).text)
    assert "haven't actually saved" in "".join(e.get("content", "") for e in ev if e["type"] == "delta")


def test_honest_replies_are_left_alone(tmp_path):
    with make_client(tmp_path, reply="Paris is the capital of France.") as c:
        assert say(c, "Capital of France?")["message"]["content"] == "Paris is the capital of France."


# ======================================================================== learning from conversation
def test_ask_mode_suggests_and_saves_nothing(tmp_path):
    with make_client(tmp_path) as c:
        body = say(c, "By the way, my name is Tony and I love hiking")
        texts = [s["text"] for s in body["suggestions"]]
        assert "Your name is Tony" in texts and all(s["status"] == "new" for s in body["suggestions"])
        assert c.get("/api/memories").json()["count"] == 0  # nothing stored without the user's yes


def test_accepting_a_suggestion_stores_it(client):
    s = say(client, "my name is Tony")["suggestions"][0]
    r = client.post("/api/memories", json={"text": s["text"], "category": s["category"], "source": "suggested"})
    assert r.status_code == 201 and r.json()["memory"]["source"] == "suggested" and r.json()["status"] == "created"
    assert say(client, "my name is Tony")["suggestions"] == []  # already known: not suggested again


def test_a_changed_fact_is_suggested_as_an_update(client):
    client.post("/api/memories", json={"text": "My name is Tony"})
    s = say(client, "actually my name is Anthony")["suggestions"][0]
    assert s["status"] == "update" and s["previous"] == "Your name is Tony"


def test_auto_mode_saves_safe_facts_and_reports_them(tmp_path):
    with make_client(tmp_path, memory_learning="auto") as c:
        body = say(c, "my name is Tony")
        assert body["actions"][0]["type"] == "memory_saved" and body["actions"][0]["auto"] is True and body["suggestions"] == []
        assert c.get("/api/memories").json()["items"][0]["source"] == "auto"


def test_auto_mode_still_only_suggests_sensitive_facts_and_never_secrets(tmp_path):
    with make_client(tmp_path, memory_learning="auto") as c:
        body = say(c, "I'm allergic to penicillin")
        assert body["suggestions"][0]["sensitive"] is True and c.get("/api/memories").json()["count"] == 0
        say(c, "My password is hunter2. My name is Tony.")
        texts = [m["text"] for m in c.get("/api/memories").json()["items"]]
        assert texts == ["Your name is Tony"]  # the password never made it


def test_learning_off_and_per_request_override(tmp_path):
    with make_client(tmp_path, memory_learning="off") as c:
        assert say(c, "my name is Tony")["suggestions"] == []
        assert say(c, "my name is Tony", learning="ask")["suggestions"] != []  # the UI setting wins over the default


def test_questions_and_hypotheticals_are_not_learned(client):
    for t in ("What if my name is Tony?", "Do you like tea?", "If I like tea, what should I drink?"):
        assert say(client, t)["suggestions"] == []


# ======================================================================== history
def test_conversations_are_saved_and_retrievable(client):
    say(client, "What is the capital of France?")
    say(client, "And Italy?")
    items = client.get("/api/conversations").json()["items"]
    assert [(c["id"], c["message_count"]) for c in items] == [(CONV, 4)]
    msgs = client.get(f"/api/conversations/{CONV}").json()["messages"]
    assert [m["role"] for m in msgs] == ["user", "assistant", "user", "assistant"] and msgs[0]["content"] == "What is the capital of France?"


def test_commands_are_part_of_the_history_too(client):
    say(client, "remember that I like tea")
    assert len(client.get(f"/api/conversations/{CONV}").json()["messages"]) == 2


def test_save_false_leaves_no_trace(client):
    say(client, "hello there friend", save=False)
    assert client.get("/api/conversations").json()["items"] == []


def test_a_failed_model_call_does_not_save_half_a_conversation(tmp_path):
    def down(request):
        if request.url.path == "/api/tags":
            return httpx.Response(200, json={"models": []})
        raise httpx.ConnectError("refused")

    app = create_app(make_settings(tmp_path), httpx.MockTransport(down), notifier=FakeToaster())
    with TestClient(app) as c:
        r = c.post("/api/chat", json={"messages": [user("hello there friend")], "conversation_id": CONV})
        assert r.status_code >= 500 or r.status_code == 503
        assert c.get("/api/conversations").json()["items"] == []


def test_history_can_be_switched_off(tmp_path):
    with make_client(tmp_path, history_enabled=False) as c:
        say(c, "hello there friend")
        assert c.get("/api/conversations").json() == {"enabled": False, "items": []}
        assert c.get(f"/api/conversations/{CONV}").status_code == 422


def test_rename_delete_and_delete_all(client):
    say(client, "one")
    say(client, "two", conv="conv-test-0002")
    assert client.patch(f"/api/conversations/{CONV}", json={"title": "Trip"}).json()["title"] == "Trip"
    assert client.delete("/api/conversations").status_code == 400  # needs confirm
    assert client.delete(f"/api/conversations/{CONV}").json() == {"deleted": CONV}
    assert client.delete(f"/api/conversations/{CONV}").status_code == 404
    assert client.delete("/api/conversations?confirm=true").json() == {"deleted": 1}


def test_invalid_conversation_ids_are_rejected(client):
    r = client.post("/api/chat", json={"messages": [user("hi")], "conversation_id": "../../x"})
    assert r.status_code == 422


# ======================================================================== memory API
def test_memory_crud(client):
    m = client.post("/api/memories", json={"text": "my favorite color is blue"}).json()["memory"]
    assert m["text"] == "Your favorite color is blue" and m["category"] == "preference"
    e = client.patch(f"/api/memories/{m['id']}", json={"text": "Your favorite color is green"}).json()
    assert e["text"] == "Your favorite color is green" and e["previous_text"] == "Your favorite color is blue"
    assert client.get("/api/memories?q=green").json()["items"][0]["id"] == m["id"]
    assert client.get("/api/memories?category=work").json()["items"] == []
    assert client.delete(f"/api/memories/{m['id']}").json()["deleted"]["id"] == m["id"]
    assert client.delete(f"/api/memories/{m['id']}").status_code == 404
    assert client.patch(f"/api/memories/{m['id']}", json={"text": "x"}).status_code == 404


def test_memory_api_validation_and_secrets(client):
    assert client.post("/api/memories", json={"text": "   "}).status_code == 422
    assert client.post("/api/memories", json={"text": "x" * 2500}).status_code == 422
    assert client.get("/api/memories?category=bogus").status_code == 422
    r = client.post("/api/memories", json={"text": "my password is hunter2"})
    assert r.status_code == 422 and r.json()["error"]["code"] == "sensitive_content"
    assert client.post("/api/memories", json={"text": "my password is hunter2", "allow_sensitive": True}).status_code == 201  # the user explicitly insisted


def test_memory_duplicates_and_contradictions(client):
    assert client.post("/api/memories", json={"text": "My name is Tony"}).json()["status"] == "created"
    assert client.post("/api/memories", json={"text": "my name is tony"}).json()["status"] == "duplicate"
    r = client.post("/api/memories", json={"text": "My name is Anthony"}).json()
    assert r["status"] == "updated" and r["previous"] == "Your name is Tony"
    assert client.get("/api/memories").json()["count"] == 1  # one name, never two


def test_editing_into_a_conflict_is_refused(client):
    a = client.post("/api/memories", json={"text": "My name is Tony"}).json()["memory"]
    b = client.post("/api/memories", json={"text": "I like tea"}).json()["memory"]
    r = client.patch(f"/api/memories/{b['id']}", json={"text": "My name is Bob"})
    assert r.status_code == 409 and r.json()["error"]["code"] == "memory_conflict"
    assert client.get("/api/memories").json()["count"] == 2 and a["id"] != b["id"]


def test_delete_all_memories_requires_confirmation(client):
    client.post("/api/memories", json={"text": "I like tea"})
    r = client.delete("/api/memories")
    assert r.status_code == 400 and r.json()["error"]["code"] == "confirmation_required" and client.get("/api/memories").json()["count"] == 1
    assert client.delete("/api/memories?confirm=true").json() == {"deleted": 1}


def test_memory_export(client):
    client.post("/api/memories", json={"text": "I like tea"})
    assert [m["text"] for m in client.get("/api/memories/export").json()["memories"]] == ["You like tea"]


# ======================================================================== tasks API
def test_task_crud(client):
    t = client.post("/api/tasks", json={"title": "Buy milk", "notes": "2 litres"}).json()
    assert t["status"] == "open" and t["kind"] == "task" and t["overdue"] is False
    assert client.patch(f"/api/tasks/{t['id']}", json={"title": "Buy oat milk", "due": "2030-01-02T09:00"}).json()["title"] == "Buy oat milk"
    assert client.patch(f"/api/tasks/{t['id']}", json={"status": "done"}).json()["status"] == "done"
    assert client.patch(f"/api/tasks/{t['id']}", json={"status": "open"}).json()["completed_at"] is None
    assert client.patch(f"/api/tasks/{t['id']}", json={"due": None}).json()["due_at"] is None  # explicit null clears it
    assert client.patch(f"/api/tasks/{t['id']}", json={"notes": "x"}).json()["title"] == "Buy oat milk"  # omitted fields stay
    assert client.get("/api/tasks?q=oat").json()["items"][0]["id"] == t["id"]
    assert client.delete(f"/api/tasks/{t['id']}").json()["deleted"]["id"] == t["id"]
    assert client.delete(f"/api/tasks/{t['id']}").status_code == 404


def test_reminder_validation_over_the_api(client):
    assert client.post("/api/tasks", json={"kind": "reminder", "title": "x"}).status_code == 422  # needs a time
    assert client.post("/api/tasks", json={"title": ""}).status_code == 422
    assert client.post("/api/tasks", json={"kind": "bogus", "title": "x"}).status_code == 422
    r = client.post("/api/tasks", json={"kind": "reminder", "title": "x", "due": "2030-05-05T10:00:00Z"})
    assert r.status_code == 201 and r.json()["due_at"] == "2030-05-05T10:00:00Z" and r.json()["notify"] is True


def test_overdue_is_flagged_and_filterable(client):
    client.post("/api/tasks", json={"title": "old", "due": "2020-01-01T10:00:00Z"})
    client.post("/api/tasks", json={"title": "future", "due": "2099-01-01T10:00:00Z"})
    body = client.get("/api/tasks").json()
    assert {t["title"]: t["overdue"] for t in body["items"]} == {"old": True, "future": False} and body["counts"]["overdue"] == 1
    assert [t["title"] for t in client.get("/api/tasks?overdue=true").json()["items"]] == ["old"]


def test_snooze_over_the_api(client):
    t = client.post("/api/tasks", json={"kind": "reminder", "title": "x", "due": "2020-01-01T10:00:00Z"}).json()
    s = client.post(f"/api/tasks/{t['id']}/snooze", json={"minutes": 30}).json()
    assert s["overdue"] is False and s["notified_at"] is None
    assert client.post(f"/api/tasks/{t['id']}/snooze").status_code == 200  # default 10 minutes
    plain = client.post("/api/tasks", json={"title": "plain"}).json()
    assert client.post(f"/api/tasks/{plain['id']}/snooze").status_code == 422


def test_clearing_completed_requires_confirmation_and_never_touches_open_items(client):
    a = client.post("/api/tasks", json={"title": "a"}).json()
    client.post("/api/tasks", json={"title": "b"})
    client.patch(f"/api/tasks/{a['id']}", json={"status": "done"})
    assert client.delete("/api/tasks").status_code == 400
    assert client.delete("/api/tasks?confirm=true").json() == {"deleted": 1}
    assert [t["title"] for t in client.get("/api/tasks").json()["items"]] == ["b"]


def test_tasks_can_be_switched_off(tmp_path):
    with make_client(tmp_path, reminders_enabled=False) as c:
        assert c.get("/api/tasks").status_code == 422
        assert c.get("/api/assistant").json()["scheduler"]["running"] is False


# ======================================================================== scheduler + notifications, for real
def test_a_due_reminder_fires_in_the_running_app_and_notifies(tmp_path):
    toaster = FakeToaster()
    with make_client(tmp_path, toaster=toaster) as c:
        t = c.post("/api/tasks", json={"kind": "reminder", "title": "Stand up", "due": "2020-01-01T10:00:00Z"}).json()  # already due
        import time

        for _ in range(40):
            if c.get(f"/api/tasks?q=Stand").json()["items"][0]["notified_at"]:
                break
            time.sleep(0.1)
        got = c.get("/api/tasks?q=Stand").json()["items"][0]
        assert got["notified_at"] is not None and got["status"] == "open"
        assert ("JARVIS reminder (overdue)", "Stand up") in toaster.sent
        assert c.get("/api/assistant").json()["scheduler"]["fired_total"] == 1 and t["id"] == got["id"]


def test_assistant_status_reports_the_truth(tmp_path):
    with make_client(tmp_path) as c:
        c.post("/api/memories", json={"text": "I like tea"})
        s = c.get("/api/assistant").json()
        assert s["memory"] == {"enabled": True, "count": 1, "learning": "ask"} and s["scheduler"]["running"] is True
        assert s["notifications"]["windows"]["supported"] is True and s["notifications"]["windows"]["last_result"]["ok"] is None  # never tried: not claimed


def test_the_notification_test_reports_success_and_failure_honestly(tmp_path):
    ok = FakeToaster(ok=True)
    with make_client(tmp_path, toaster=ok) as c:
        r = c.post("/api/assistant/test-notification").json()
        assert r["windows"]["attempted"] is True and r["windows"]["ok"] is True and ok.sent == [("JARVIS test", "If you can read this, notifications work.")]
    bad = FakeToaster(ok=False)
    other = tmp_path / "b"
    other.mkdir()
    with make_client(other, toaster=bad) as c:
        r = c.post("/api/assistant/test-notification").json()
        assert r["windows"]["ok"] is False and r["windows"]["error"] == "boom"
        assert c.get("/api/assistant").json()["notifications"]["windows"]["last_result"]["ok"] is False


# ======================================================================== persistence across restarts
def test_everything_survives_a_restart(tmp_path):
    with make_client(tmp_path) as c:
        say(c, "remember that my name is Tony")
        say(c, "add a task to buy milk")
        say(c, "remind me to stretch in 3 days")
        c.post("/api/memories", json={"text": "I like tea"})
    with make_client(tmp_path) as c:  # a brand new app on the same data folder
        assert {m["text"] for m in c.get("/api/memories").json()["items"]} == {"Your name is Tony", "You like tea"}
        titles = sorted(t["title"] for t in c.get("/api/tasks").json()["items"])
        assert titles == ["Buy milk", "Stretch"]
        assert c.get("/api/conversations").json()["items"][0]["message_count"] == 6
        assert "Tony" in say(c, "what do you remember about me", conv="conv-test-0009")["message"]["content"]


def test_phase_two_chat_still_works_with_no_extras(client):
    r = client.post("/api/chat", json={"messages": [user("Hi")]})
    assert r.status_code == 200 and r.json()["message"]["content"] == "Hello, sir." and r.json()["source"] == "model"
    ev = parse_sse(client.post("/api/chat/stream", json={"messages": [user("Hi there")]}).text)
    assert ev[0]["type"] == "delta" and ev[-1]["type"] == "done" and ev[-1]["model"]
