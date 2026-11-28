"""Phase 8 end to end: natural requests -> tools -> honest replies, through the real app (Ollama, web and Google mocked)."""

import json
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from fastapi.testclient import TestClient

from jarvis.main import create_app
from test_assistant_api import FakeToaster
from test_chat import fake_ollama, make_settings, parse_sse, user
from test_tools import CLIENT, DDG_HTML, TOKEN_HANDLER_CALLS, fake_google

CONV = "conv-agent-0001"


class Net:
    """Records every request that would have left the computer."""

    def __init__(self, html=DDG_HTML):
        self.requests, self.html = [], html

    def __call__(self, req: httpx.Request) -> httpx.Response:
        self.requests.append(req)
        return httpx.Response(200, text=self.html)


def make_client(tmp_path, calls=None, reply="Hello, sir.", net=None, google=None, **settings):
    net = net if net is not None else Net()
    app = create_app(
        make_settings(tmp_path, reminder_poll_seconds=0.2, **settings), httpx.MockTransport(fake_ollama(calls, reply=reply)), notifier=FakeToaster(),
        web_transport=httpx.MockTransport(net), google_transport=httpx.MockTransport(google) if google else None,
    )
    c = TestClient(app)
    c.net = net
    return c


def say(c, text, conv=CONV, history=None, **extra):
    msgs = [*(history or []), user(text)]
    r = c.post("/api/chat", json={"messages": msgs, "conversation_id": conv, **extra})
    assert r.status_code == 200, r.text
    return r.json()


# ===================================================================== tools answer instead of the model
def test_a_tool_request_is_answered_from_the_tool_without_the_model(tmp_path):
    calls = []
    with make_client(tmp_path, calls) as c:
        body = say(c, "What time is it?")
    assert calls == [] and body["source"] == "tool" and body["tools"][0]["tool"] == "datetime.now" and body["tools"][0]["status"] == "ok"
    assert (" AM" in body["message"]["content"]) or (" PM" in body["message"]["content"])


def test_streaming_a_tool_turn_gives_delta_tools_done(tmp_path):
    with make_client(tmp_path) as c:
        ev = parse_sse(c.post("/api/chat/stream", json={"messages": [user("how much ram do i have")], "conversation_id": CONV}).text)
    assert [e["type"] for e in ev] == ["delta", "tools", "done"] and ev[2]["source"] == "tool"
    assert ev[1]["tools"][0]["tool"] == "system.info"


def test_system_info_and_file_search_through_chat(tmp_path):
    root = tmp_path / "docs"
    root.mkdir()
    (root / "my resume 2025.pdf").write_text("x")
    with make_client(tmp_path, files_roots=[root]) as c:
        sysinfo = say(c, "what processor does my computer have")["message"]["content"]
        found = say(c, "find my resume pdf")
        none = say(c, "find the budget spreadsheet")["message"]["content"]
    assert "Processor:" in sysinfo
    assert "my resume 2025.pdf" in found["message"]["content"] and found["tools"][0]["summary"] == "1 file(s) found"
    assert "didn't find any files" in none


def test_natural_task_questions_and_follow_ups_use_the_conversation(tmp_path):
    with make_client(tmp_path) as c:
        c.post("/api/tasks", json={"title": "Call the bank", "due": "2099-01-01T10:00"})
        c.post("/api/tasks", json={"kind": "reminder", "title": "Stretch", "due": "2099-01-01T11:00"})
        c.post("/api/tasks", json={"title": "Buy milk"})
        first = say(c, "what do I have to do?")["message"]["content"]
        assert "3 open items" in first and "Buy milk" in first and "[reminder]" in first
        only_tasks = say(c, "and just the tasks?")["message"]["content"]
        assert "2 open tasks" in only_tasks and "Stretch" not in only_tasks  # follow-up reused the previous request
        none_today = say(c, "what about today?")["message"]["content"]
        assert "no" in none_today.lower() and "today" in none_today


def test_clarifying_questions_are_asked_and_answered(tmp_path):
    with make_client(tmp_path) as c:
        ask = say(c, "search the web")
        assert ask["message"]["content"] == "What should I search for?" and ask["tools"] == []
        ran = say(c, "python tutorials")
        assert ran["source"] == "web" and c.net.requests  # the answer to the question became the search
        again = say(c, "find my files")
        assert "file called" in again["message"]["content"]
        assert "never mind" in say(c, "never mind")["message"]["content"].lower()


# ===================================================================== grounded in memory, then in the conversation
def test_personal_questions_are_answered_from_memory_or_admit_nothing_is_saved(tmp_path):
    calls = []
    with make_client(tmp_path, calls) as c:
        assert "don't have that saved" in say(c, "What is my sister called?")["message"]["content"]  # nothing anywhere: no invention
        c.post("/api/memories", json={"text": "My sister's name is Priya"})
        body = say(c, "What is my sister called?")
        assert body["message"]["content"] == "Your sister's name is Priya." and body["tools"][0]["tool"] == "memory.search"
    assert calls == []  # answered by code from the saved memory


def test_when_nothing_is_saved_but_the_chat_has_the_answer_the_model_uses_the_chat(tmp_path):
    calls = []
    history = [user("My name is Tony."), {"role": "assistant", "content": "Nice to meet you, Tony."}]
    with make_client(tmp_path, calls, reply="Your name is Tony.") as c:
        body = say(c, "What is my name?", history=history)
    assert body["message"]["content"] == "Your name is Tony." and body["source"] == "model"
    assert [m["content"] for m in calls[0]["messages"][1:]] == ["My name is Tony.", "Nice to meet you, Tony.", "What is my name?"]


# ===================================================================== the internet
def test_an_explicit_web_search_answers_from_the_results_with_sources(tmp_path):
    calls = []
    with make_client(tmp_path, calls, reply="Python is a programming language [1].") as c:
        body = say(c, "search the web for python language")
        net = c.net
    assert body["source"] == "web" and body["message"]["content"] == "Python is a programming language [1]."
    assert [s["url"] for s in body["sources"]] == ["https://example.com/python", "https://other.org/doc"]
    assert body["tools"][0]["tool"] == "web.search" and len(net.requests) == 1
    system = calls[0]["messages"][0]["content"]
    assert "ONLY the numbered web search results" in system and "Python is a programming language" not in calls[0]["messages"][1]["content"]
    assert "[1] Python Language" in system and "Official docs." in system


def test_nothing_private_goes_to_the_search_engine_or_the_web_prompt(tmp_path):
    calls = []
    history = [user("my secret project is codenamed BLUEBIRD"), {"role": "assistant", "content": "Noted."}]
    with make_client(tmp_path, calls) as c:
        c.post("/api/memories", json={"text": "My sister's name is Priya"})
        say(c, "search the web for python language", history=history)
        sent = c.net.requests
    wire = " ".join(str(r.url) + r.content.decode() + str(dict(r.headers)) for r in sent)
    assert sent and "BLUEBIRD" not in wire and "Priya" not in wire and "q=python+language" in wire  # only the phrase left the machine
    prompt = json.dumps(calls[0]["messages"])
    assert [m["role"] for m in calls[0]["messages"]] == ["system", "user"]  # no history in the web prompt
    assert "BLUEBIRD" not in prompt and "Priya" not in prompt  # and no memories


def test_the_web_answer_streams_tools_and_sources_before_the_text(tmp_path):
    with make_client(tmp_path, reply="It is a language [1].") as c:
        ev = parse_sse(c.post("/api/chat/stream", json={"messages": [user("google python language")], "conversation_id": CONV}).text)
    kinds = [e["type"] for e in ev]
    assert kinds.index("tools") < kinds.index("delta") and kinds.index("sources") < kinds.index("delta") and kinds[-1] == "done"
    assert next(e for e in ev if e["type"] == "sources")["online"] is True and ev[-1]["source"] == "web"


def test_inferred_current_info_needs_consent_and_a_no_means_no_request_at_all(tmp_path):
    calls = []
    with make_client(tmp_path, calls, reply="Rain, probably [1].") as c:
        ask = say(c, "what's the weather today", history=None)
        assert ask["tools"][0]["status"] == "needs_confirmation" and "Search the web for" in ask["message"]["content"] and c.net.requests == [] and calls == []
        assert "won't do that" in say(c, "no")["message"]["content"] and c.net.requests == []  # declined: nothing was sent
        say(c, "what's the weather today")
        yes = say(c, "yes")
        assert yes["source"] == "web" and len(c.net.requests) == 1 and yes["sources"]


def test_the_question_to_confirm_lapses_if_you_say_something_else(tmp_path):
    with make_client(tmp_path) as c:
        say(c, "who won the match yesterday")
        other = say(c, "hello there friend")  # ordinary chat: handled normally
        assert other["source"] == "model" and c.net.requests == []
        assert say(c, "yes")["source"] == "model"  # a stray yes later does not trigger the old search
    assert c.net.requests == []


def test_automatic_mode_searches_by_itself_for_current_questions(tmp_path):
    with make_client(tmp_path, reply="Sunny [1].") as c:
        body = say(c, "what's the weather today", web="on")
    assert body["source"] == "web" and len(c.net.requests) == 1


def test_off_never_connects_and_the_model_says_its_knowledge_may_be_stale(tmp_path):
    calls = []
    with make_client(tmp_path, calls, reply="It is probably sunny.") as c:
        body = say(c, "what's the weather today", web="off")
        explicit = say(c, "search the web for python", web="off")
        net = c.net
    assert net.requests == [] and body["source"] == "model" and "may be out of date" in body["message"]["content"] and "Internet search is turned off" in body["message"]["content"]
    assert explicit["source"] == "tool" and "turned off" in explicit["message"]["content"]


def test_a_client_cannot_loosen_a_server_side_off(tmp_path):
    with make_client(tmp_path, web_search="off") as c:
        body = say(c, "search the web for python", web="on")
        assert c.net.requests == [] and "turned off" in body["message"]["content"]


def test_a_search_that_fails_is_reported_not_faked(tmp_path):
    def down(req):
        return httpx.Response(500)

    with make_client(tmp_path, net=down) as c:
        body = say(c, "search the web for python")
    assert body["source"] == "tool" and "couldn't reach" in body["message"]["content"] and body["tools"][0]["status"] == "error" and body["sources"] == []


def test_a_secret_in_a_search_phrase_is_not_sent(tmp_path):
    with make_client(tmp_path) as c:
        body = say(c, "search the web for my password is hunter2")
        assert c.net.requests == [] and "won't send that" in body["message"]["content"]


# ===================================================================== honesty guards on model replies
def test_model_claims_about_the_internet_or_email_get_corrections(tmp_path):
    with make_client(tmp_path, reply="I searched the web and the answer is 42.") as c:
        assert "didn't search the internet" in say(c, "tell me a number")["message"]["content"]
    with make_client(tmp_path, reply="Done, I've sent the email to Bob.") as c:
        assert "haven't contacted any account" in say(c, "tell me something")["message"]["content"]
    with make_client(tmp_path, reply="Paris is the capital of France.") as c:
        assert say(c, "capital of France?")["message"]["content"] == "Paris is the capital of France."


def test_stale_note_only_on_time_sensitive_questions(tmp_path):
    with make_client(tmp_path, reply="Probably.", web_search="off") as c:
        assert "may be out of date" in say(c, "who is the current president of France")["message"]["content"]
        assert say(c, "what is the capital of France")["message"]["content"] == "Probably."


# ===================================================================== Google through the chat
def test_unconfigured_google_is_reported_honestly_and_mail_cannot_be_sent(tmp_path):
    calls = []
    with make_client(tmp_path, calls) as c:
        cal = say(c, "what's on my calendar tomorrow")
        mail = say(c, "send an email to Bob saying hi")
        unread = say(c, "do I have any new emails")
    assert "isn't set up" in cal["message"]["content"] and cal["tools"][0]["status"] == "unavailable"
    assert "can't send email" in mail["message"]["content"] and "isn't set up" in unread["message"]["content"]
    assert calls == []


def connect_google(c):
    url = c.post("/api/integrations/google/connect").json()["auth_url"]
    state = parse_qs(urlparse(url).query)["state"][0]
    page = c.get("/api/integrations/google/callback", params={"code": "auth-code", "state": state})
    assert page.status_code == 200 and "connected" in page.text.lower()


def test_google_connect_confirm_create_and_disconnect(tmp_path):
    TOKEN_HANDLER_CALLS.clear()
    with make_client(tmp_path, google=fake_google, **CLIENT) as c:
        before = c.get("/api/integrations").json()["google"]
        assert before["configured"] and not before["authorized"]
        assert "isn't connected yet" in say(c, "what's on my calendar today")["message"]["content"]
        connect_google(c)
        status = c.get("/api/integrations").json()
        assert status["google"]["authorized"] and "REFRESH-1" not in json.dumps(status) and "s3cret" not in json.dumps(status)

        cal = say(c, "what's on my calendar today")
        assert "Standup" in cal["message"]["content"] and cal["tools"][0]["tool"] == "calendar.list"
        assert "Ann Lee: Lunch?" in say(c, "check my inbox")["message"]["content"]

        posts = lambda: sum(1 for m, u in TOKEN_HANDLER_CALLS if m == "POST" and "calendar" in u)  # noqa: E731
        ask = say(c, "add lunch with Sam to my calendar tomorrow at 1pm for 45 minutes")
        assert ask["tools"][0]["status"] == "needs_confirmation" and "Lunch with Sam" in ask["message"]["content"] and posts() == 0
        done = say(c, "yes")
        assert "on your calendar" in done["message"]["content"] and posts() == 1 and done["sources"][0]["url"].startswith("https://calendar.google.com")

        say(c, "add dentist to my calendar friday at 9am")
        assert "won't do that" in say(c, "no")["message"]["content"] and posts() == 1  # declined: never sent

        assert say(c, "add standup to my calendar")["tools"] == []  # missing time: asks first
        assert c.delete("/api/integrations/google").json() == {"disconnected": True}
        assert c.get("/api/integrations").json()["google"]["authorized"] is False


def test_google_callback_rejects_forged_requests(tmp_path):
    with make_client(tmp_path, google=fake_google, **CLIENT) as c:
        assert c.get("/api/integrations/google/callback", params={"code": "x", "state": "forged"}).status_code == 400
        assert c.get("/api/integrations/google/callback", params={"error": "access_denied"}).status_code == 400
        assert c.get("/api/integrations").json()["google"]["authorized"] is False
    other = tmp_path / "x"
    other.mkdir()
    with make_client(other) as c2:
        assert c2.post("/api/integrations/google/connect").status_code == 422  # not configured: no sign-in link at all


# ===================================================================== discovery and switches
def test_tools_and_integrations_endpoints(tmp_path):
    with make_client(tmp_path) as c:
        tools = c.get("/api/tools").json()
        assert tools["enabled"] and {t["name"] for t in tools["tools"]} >= {"web.search", "files.search", "calendar.create"}
        web = next(t for t in tools["tools"] if t["name"] == "web.search")
        assert web["permission"] == "network" and web["available"] is True
        integ = c.get("/api/integrations").json()
        assert integ["web"]["mode"] == "ask" and integ["google"]["configured"] is False and integ["files"]["roots"] is not None


def test_tools_can_be_disabled_individually_or_completely(tmp_path):
    with make_client(tmp_path, tools_disabled=["datetime.now"]) as c:
        assert "turned off" in say(c, "what time is it")["message"]["content"]
        assert "Processor:" in say(c, "what processor does my computer have")["message"]["content"]
    off = tmp_path / "off"
    off.mkdir()
    with make_client(off, reply="model answer", tools_enabled=False) as c:
        body = say(c, "what time is it")
        assert body["source"] == "model" and c.get("/api/tools").json() == {"enabled": False, "tools": []}


def test_tool_turns_are_saved_in_history_with_their_sources(tmp_path):
    with make_client(tmp_path, reply="It is a language [1].") as c:
        say(c, "search the web for python language")
        msgs = c.get(f"/api/conversations/{CONV}").json()["messages"]
    assert [m["role"] for m in msgs] == ["user", "assistant"] and "Sources:" in msgs[1]["content"] and "https://example.com/python" in msgs[1]["content"]


def test_phase_seven_commands_still_come_first(tmp_path):
    with make_client(tmp_path) as c:
        saved = say(c, "remember that I like tea")
        assert saved["source"] == "command" and c.get("/api/memories").json()["count"] == 1
        rem = say(c, "remind me to stretch in 30 minutes")
        assert rem["source"] == "command" and "saved a reminder" in rem["message"]["content"]
        assert say(c, "forget that I like tea")["source"] == "command"
        assert "forgotten" in say(c, "yes")["message"]["content"]


def test_a_follow_up_only_refers_to_the_turn_right_before_it(tmp_path):
    """Found by the real-browser run: 'And Italy?' after a France question was searched in memory because of an OLDER lookup."""
    calls = []
    with make_client(tmp_path, calls, reply="Rome.") as c:
        say(c, "What is my name?")  # a memory lookup (nothing saved) ...
        say(c, "What's the capital of France?")  # ... then ordinary chat ...
        body = say(c, "And Italy?", history=[user("What's the capital of France?"), {"role": "assistant", "content": "Paris."}])
    assert body["source"] == "model" and body["message"]["content"] == "Rome." and body["tools"] == []
    assert calls[-1]["messages"][-1]["content"] == "And Italy?"  # the model got it, with the conversation


def test_a_command_in_between_also_breaks_the_follow_up_chain(tmp_path):
    with make_client(tmp_path, reply="ok") as c:
        c.post("/api/tasks", json={"title": "Buy milk"})
        say(c, "what do I have to do?")
        say(c, "remember that I like tea")
        assert say(c, "and tomorrow?")["source"] == "model"  # nothing to follow any more


def test_memory_lookups_honour_the_use_memories_switch_and_a_server_with_memory_off(tmp_path):
    calls = []
    with make_client(tmp_path, calls, reply="I don't know.") as c:
        c.post("/api/memories", json={"text": "My sister's name is Priya"})
        assert say(c, "What is my sister called?")["message"]["content"] == "Your sister's name is Priya."
        off = say(c, "What is my sister called?", memory=False)  # the user switched memories off
        assert off["source"] == "model" and "Priya" not in json.dumps(calls[-1]["messages"])
    off_dir = tmp_path / "nomem"
    off_dir.mkdir()
    with make_client(off_dir, calls, reply="I don't know.", memory_enabled=False) as c:
        assert say(c, "What is my sister called?")["source"] == "model"
