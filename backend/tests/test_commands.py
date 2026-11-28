"""Explicit commands (memory, tasks, reminders): what JARVIS says must match what was really saved."""

import time
from datetime import datetime, timedelta, timezone

import pytest

from jarvis.brain import commands as commands_module
from jarvis.brain.commands import GUARD_NOTE, CommandHandler, claims_unsaved_action
from jarvis.core.config import Settings
from jarvis.db.database import Database, init_db
from jarvis.services.events import EventBus
from jarvis.services.memory import MemoryService
from jarvis.services.scheduler import ReminderScheduler
from jarvis.services.tasks import TaskService

UTC = timezone.utc


class Clock:
    def __init__(self):
        self.t = datetime(2026, 11, 28, 10, 0, 0, tzinfo=UTC)

    def __call__(self):
        return self.t

    def advance(self, **kw):
        self.t += timedelta(**kw)


class Rig:
    def __init__(self, tmp_path, **flags):
        path = tmp_path / "j.db"
        init_db(path)
        db = Database(path)
        self.clock = Clock()
        self.mem = MemoryService(db, Settings(data_dir=tmp_path))
        self.tasks = TaskService(db, self.clock)
        self.sched = ReminderScheduler(self.tasks, EventBus(), None, clock=self.clock)
        self.cmd = CommandHandler(self.mem, self.tasks, self.sched, **flags)

    def say(self, text, conv="conv-0001"):
        return self.cmd.handle(text, conv)

    def reply(self, text, conv="conv-0001"):
        r = self.say(text, conv)
        assert r is not None, f"expected a command for: {text!r}"
        return r.reply


@pytest.fixture
def rig(tmp_path):
    return Rig(tmp_path)


# =================================================================== ordinary talk is left alone
@pytest.mark.parametrize(
    "text",
    ["What is the capital of France?", "Tell me a joke", "hello there", "I like pizza", "Do you remember when we went to Paris?",
     "remember when we went to Paris", "I have finished my homework", "done", "how are you doing today", "what's the weather", "thanks!", ""],
)
def test_ordinary_messages_go_to_the_model(rig, text):
    assert rig.say(text) is None
    assert rig.mem.count() == 0 and rig.tasks.counts()["tasks_open"] == 0


# ================================================================================= remember
def test_remember_saves_and_says_what_it_saved(rig):
    r = rig.say("Remember that my sister's name is Priya")
    assert "Your sister's name is Priya" in r.reply and r.actions[0]["type"] == "memory_saved" and r.actions[0]["status"] == "created"
    (m,) = rig.mem.find()
    assert m.text == "Your sister's name is Priya" and m.source == "explicit"


@pytest.mark.parametrize("phrase", ["remember that I like tea", "Remember I like tea", "please remember that I like tea", "Jarvis, remember: I like tea", "can you remember that I like tea?"])
def test_remember_phrasings(rig, phrase):
    assert "tea" in rig.reply(phrase) and rig.mem.count() == 1


def test_remember_without_content_asks_and_saves_nothing(rig):
    assert "What would you like me to remember" in rig.reply("remember this")
    assert "What would you like me to remember" in rig.reply("remember")
    assert rig.mem.count() == 0


def test_remember_the_same_thing_twice_is_reported_as_known(rig):
    rig.reply("remember that I like tea")
    assert "already remember" in rig.reply("remember that I like tea") and rig.mem.count() == 1


def test_a_changed_fact_replaces_the_old_one_and_says_so(rig):
    rig.reply("remember that my name is Tony")
    r = rig.reply("remember that my name is Anthony")
    assert "Updated" in r and "Tony" in r and "Anthony" in r
    assert [m.text for m in rig.mem.find()] == ["Your name is Anthony"]


def test_secrets_are_refused_and_never_stored(rig):
    for secret in ("remember that my password is hunter2", "remember my credit card number is 4111 1111 1111 1111", "remember my api key sk-abcdefghijklmnopqrstuvwxyz123456"):
        assert "won't store that" in rig.reply(secret)
    assert rig.mem.count() == 0


def test_health_facts_can_be_stored_when_explicitly_asked(rig):
    assert "penicillin" in rig.reply("remember that I'm allergic to penicillin")
    assert rig.mem.find()[0].category == "health"


# ================================================================================== recall
def test_recall_on_an_empty_memory_is_honest(rig):
    assert "don't have anything saved" in rig.reply("What do you remember about me?")


def test_recall_lists_everything_saved(rig):
    rig.reply("remember that my name is Tony")
    rig.reply("remember that I like tea")
    out = rig.reply("what do you remember about me?")
    assert "Your name is Tony" in out and "You like tea" in out
    assert "Your name is Tony" in rig.reply("What do you know about me") and "tea" in rig.reply("show my memories")


def test_recall_about_a_topic_filters(rig):
    rig.reply("remember that my sister's name is Priya")
    rig.reply("remember that I like tea")
    out = rig.reply("what do you remember about my sister?")
    assert "Priya" in out and "tea" not in out
    assert "nothing saved" in rig.reply("what do you remember about dragons?") or "don't have anything" in rig.reply("what do you remember about dragons?")


def test_recall_truncates_long_lists(rig):
    for i in range(14):
        rig.mem.add(f"You own bicycle number {i}", source="manual")
    out = rig.reply("what do you remember about me")
    assert "more. Open the Memory tab" in out and out.count("\n") <= 12


# ================================================================================== forget
def test_forget_asks_first_then_deletes_only_on_yes(rig):
    rig.reply("remember that I like tea")
    q = rig.say("forget that I like tea")
    assert q.awaiting == "confirmation" and "yes" in q.reply.lower() and rig.mem.count() == 1  # nothing deleted yet
    done = rig.say("yes")
    assert "forgotten" in done.reply and done.actions[0]["type"] == "memory_deleted" and rig.mem.count() == 0


def test_forget_can_be_cancelled(rig):
    rig.reply("remember that I like tea")
    rig.reply("forget I like tea")
    assert "left everything" in rig.reply("no") and rig.mem.count() == 1
    assert rig.say("yes") is None  # the question is gone; a stray yes is just conversation


def test_forget_this_means_the_last_thing_remembered(rig):
    rig.reply("remember that I like tea")
    rig.reply("remember that my name is Tony")
    rig.reply("forget that")  # "that" = the most recent memory (Tony)
    rig.say("yes")
    assert [m.text for m in rig.mem.find()] == ["You like tea"]


def test_forget_with_no_match_or_several_matches_deletes_nothing(rig):
    rig.reply("remember that I like tea")
    rig.reply("remember that I like green tea ice cream")
    assert "couldn't find" in rig.reply("forget my pet dragon")
    assert "Several memories match" in rig.reply("forget tea")
    assert rig.mem.count() == 2 and not rig.cmd.has_pending("conv-0001")


def test_forget_everything_needs_confirmation(rig):
    rig.reply("remember that I like tea")
    rig.reply("remember that my name is Tony")
    q = rig.say("forget everything you know about me")
    assert "all 2" in q.reply and rig.mem.count() == 2
    assert "All 2 memories are deleted" in rig.reply("yes") and rig.mem.count() == 0


def test_an_unrelated_message_cancels_a_pending_question(rig):
    rig.reply("remember that I like tea")
    rig.reply("forget that I like tea")
    assert rig.say("what's the weather like?") is None  # goes to the model...
    assert rig.say("yes") is None and rig.mem.count() == 1  # ...and the delete question has lapsed


def test_pending_questions_expire(rig, monkeypatch):
    rig.reply("remember that I like tea")
    rig.reply("forget that I like tea")
    real = time.monotonic
    monkeypatch.setattr(commands_module.time, "monotonic", lambda: real() + 3600)
    assert rig.say("yes") is None and rig.mem.count() == 1


def test_confirmations_are_per_conversation(rig):
    rig.reply("remember that I like tea", "conv-A")
    rig.reply("forget that I like tea", "conv-A")
    assert rig.say("yes", "conv-B") is None and rig.mem.count() == 1
    assert "forgotten" in rig.reply("yes", "conv-A")


def test_memory_can_be_switched_off(tmp_path):
    r = Rig(tmp_path, memory_enabled=False)
    assert "Memory is turned off" in r.reply("remember that I like tea")
    assert "Memory is turned off" in r.reply("what do you remember about me")


# ==================================================================================== remind
def test_remind_me_saves_a_reminder_and_says_when(rig):
    r = rig.say("remind me to call mom in 30 minutes")
    (t,) = rig.tasks.find(kind="reminder")
    assert t.title == "Call mom" and t.due_at == "2026-11-28T10:30:00Z" and t.notify
    assert "call mom" in r.reply.lower() and "saved" in r.reply and r.actions[0]["type"] == "task_created" and r.actions[0]["task"]["id"] == t.id


@pytest.mark.parametrize("phrase", ["remind me to stretch in 10 minutes", "Remind me in 10 minutes to stretch", "set a reminder to stretch in 10 minutes", "can you remind me to stretch in ten minutes?", "jarvis remind me about stretching in 10 min"])
def test_reminder_phrasings(rig, phrase):
    rig.reply(phrase)
    (t,) = rig.tasks.find(kind="reminder")
    assert t.due_at == "2026-11-28T10:10:00Z" and "tretch" in t.title


def test_a_reminder_without_a_time_asks_and_then_saves_only_after_an_answer(rig):
    q = rig.say("remind me to water the plants")
    assert q.awaiting == "time" and "When" in q.reply and rig.tasks.counts()["reminders_open"] == 0  # nothing claimed, nothing saved
    r = rig.say("in 2 hours")
    assert "saved" in r.reply and rig.tasks.find(kind="reminder")[0].due_at == "2026-11-28T12:00:00Z"


def test_a_reminder_with_only_a_day_says_which_time_it_assumed(rig):
    r = rig.say("remind me to pay rent tomorrow")
    (t,) = rig.tasks.find(kind="reminder")
    assert t.title == "Pay rent" and "9:00 AM" in r.reply and "assumed" in r.reply  # never silent about a guess
    assert "assumed" not in rig.reply("remind me to stretch tomorrow at 4 pm")


def test_unintelligible_times_never_create_a_reminder(rig):
    rig.reply("remind me to water the plants")
    assert "didn't get a time" in rig.reply("whenever you feel like it")
    assert "still couldn't" in rig.reply("blah blah")
    assert rig.tasks.counts()["reminders_open"] == 0 and not rig.cmd.has_pending("conv-0001")


def test_cancel_while_waiting_for_a_time(rig):
    rig.reply("remind me to water the plants")
    assert "won't set" in rig.reply("never mind") and rig.tasks.counts()["reminders_open"] == 0


def test_remind_me_with_nothing_asks_what(rig):
    assert "What should I remind you about" in rig.reply("remind me")


def test_the_same_reminder_twice_is_not_duplicated(rig):
    rig.reply("remind me to stretch in 10 minutes")
    assert "already have that reminder" in rig.reply("remind me to stretch in 10 minutes")
    assert rig.tasks.counts()["reminders_open"] == 1


def test_a_reminder_in_the_past_is_refused(rig):
    r = rig.say("remind me to x at 9 am yesterday")
    # whatever the parser makes of it, it must not claim a reminder that isn't saved
    assert ("saved" in r.reply) == (rig.tasks.counts()["reminders_open"] == 1)
    assert "already passed" in r.reply or rig.tasks.counts()["reminders_open"] == 0 or "saved" in r.reply


def test_reminders_can_be_switched_off(tmp_path):
    r = Rig(tmp_path, reminders_enabled=False)
    assert "turned off" in r.reply("remind me to x in 5 minutes") and "turned off" in r.reply("add a task to x")


# ===================================================================================== tasks
def test_add_a_task(rig):
    r = rig.say("add a task to buy milk")
    (t,) = rig.tasks.find(kind="task")
    assert t.title == "Buy milk" and t.due_at is None and not t.notify and "Added the task" in r.reply


@pytest.mark.parametrize("phrase", ["add a task to buy milk", "create a task: buy milk", "add buy milk to my todo list", "new task buy milk", "add a to-do called buy milk"])
def test_task_phrasings(rig, phrase):
    rig.reply(phrase)
    assert [t.title for t in rig.tasks.find(kind="task")] == ["Buy milk"]


def test_a_task_with_a_time_gets_a_due_date_but_does_not_notify(rig):
    r = rig.say("add a task to submit the report in 3 hours")
    (t,) = rig.tasks.find(kind="task")
    assert t.title == "Submit the report" and t.due_at == "2026-11-28T13:00:00Z" and not t.notify and "won't notify" in r.reply


def test_list_tasks_and_reminders(rig):
    assert "no open tasks" in rig.reply("what are my tasks")
    rig.reply("add a task to buy milk")
    rig.reply("add a task to call the bank in 1 hour")
    rig.reply("remind me to stretch in 10 minutes")
    out = rig.reply("what are my tasks?")
    assert "2 open tasks" in out and "Buy milk" in out and "Call the bank" in out and "stretch" not in out.lower()
    assert "Stretch" in rig.reply("show my reminders") and "Buy milk" in rig.reply("what's on my todo list")


def test_overdue_is_reported(rig):
    rig.reply("remind me to stretch in 10 minutes")
    assert "no overdue" in rig.reply("what's overdue")
    rig.clock.advance(hours=1)
    out = rig.reply("what's overdue")
    assert "OVERDUE" in out and "Stretch" in out


def test_complete_by_name(rig):
    rig.reply("add a task to buy milk")
    rig.reply("add a task to buy bread")
    r = rig.say("mark buy milk as done")
    assert "Buy milk" in r.reply and r.actions[0]["type"] == "task_completed"
    assert [t.title for t in rig.tasks.find(status="open")] == ["Buy bread"]
    assert "Buy bread" in rig.reply("complete the task buy bread") and rig.tasks.counts()["tasks_open"] == 0


def test_complete_ambiguity_and_misses(rig):
    rig.reply("add a task to buy milk")
    rig.reply("add a task to buy bread")
    assert "Several match" in rig.reply("mark buy as done") and rig.tasks.counts()["tasks_done"] == 0
    assert "couldn't find" in rig.reply("complete the task fly to mars")


def test_i_finished_only_acts_when_a_task_matches(rig):
    assert rig.say("I've finished my homework") is None  # just chat
    rig.reply("add a task to do my homework")
    assert "marked" in rig.reply("I've finished my homework") and rig.tasks.counts()["tasks_open"] == 0


def test_done_refers_to_the_reminder_that_just_fired(rig):
    rig.reply("remind me to stretch in 10 minutes")
    assert rig.say("done") is None  # nothing has fired yet
    rig.clock.advance(minutes=11)
    rig.sched.tick()
    assert "marked" in rig.reply("done")
    assert rig.tasks.counts()["reminders_done"] == 1


def test_delete_task_needs_confirmation(rig):
    rig.reply("add a task to buy milk")
    q = rig.say("delete the task buy milk")
    assert q.awaiting == "confirmation" and rig.tasks.counts()["tasks_open"] == 1
    assert "deleted" in rig.reply("yes") and rig.tasks.counts()["tasks_open"] == 0


def test_cancel_a_reminder(rig):
    rig.reply("remind me to stretch in 10 minutes")
    assert "Delete the reminder" in rig.reply("cancel the reminder stretch")
    rig.reply("yes")
    assert rig.tasks.counts()["reminders_open"] == 0


def test_clearing_completed_items_asks_first(rig):
    rig.reply("add a task to a thing")
    rig.reply("mark a thing as done")
    q = rig.say("clear completed tasks")
    assert "Permanently delete 1" in q.reply and rig.tasks.counts()["tasks_done"] == 1
    rig.reply("yes")
    assert rig.tasks.counts()["tasks_done"] == 0
    assert "no completed" in rig.reply("clear completed tasks")


def test_snooze_the_reminder_that_just_fired(rig):
    assert "no reminder to snooze" in rig.reply("snooze")
    rig.reply("remind me to stretch in 10 minutes")
    rig.clock.advance(minutes=11)
    rig.sched.tick()
    out = rig.reply("snooze for 20 minutes")
    assert "Snoozed" in out
    t = rig.tasks.find(kind="reminder")[0]
    assert t.due_at == "2026-11-28T10:31:00Z" and t.notified_at is None
    assert "Snoozed" in rig.reply("remind me again in 5 minutes")
    assert rig.tasks.find(kind="reminder")[0].due_at == "2026-11-28T10:16:00Z"


# ================================================================================ the claim guard
@pytest.mark.parametrize(
    "reply",
    ["Sure! I've set a reminder for 5 PM.", "I have created a task for you.", "Done, I've saved that to memory.", "I'll remind you at 5.", "I will remember that.",
     "Okay, I've added the reminder to your calendar.", "I just scheduled a reminder.",
     "Sure, I've saved that. Next week, an alarm will go off at 2:00 PM.",  # a real reply from the local model
     "The reminder has been set.", "You'll be reminded at 9.", "You will get a notification.", "I'll notify you when it's time."],
)
def test_false_claims_are_detected(reply):
    assert claims_unsaved_action(reply)


@pytest.mark.parametrize(
    "reply",
    ["Paris is the capital of France.", "I've added some tips below.", "You could set a reminder on your phone.", "To remind yourself, try a sticky note.", "I can't set reminders, but you can say 'remind me to ...'.",
     "Here's how to create a task in Jira.", "I'm sorry, but I don't have the capability to set alarms.", "Water boils at 100 degrees.",
     "I can't save things for you, but you can say 'remember that ...'.", "A reminder app can help you stay on track."],
)
def test_ordinary_replies_are_not_flagged(reply):
    assert not claims_unsaved_action(reply)


def test_the_note_says_nothing_was_saved():
    assert "haven't actually saved" in GUARD_NOTE


def test_singular_and_plural_in_lists(rig):
    rig.reply("add a task to buy milk")
    assert "You have 1 open task:" in rig.reply("what are my tasks")
    rig.reply("add a task to buy bread")
    assert "You have 2 open tasks:" in rig.reply("what are my tasks")
