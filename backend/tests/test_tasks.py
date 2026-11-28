"""Tasks and reminders: CRUD, overdue, scheduling rules - against a controllable clock."""

from datetime import datetime, timedelta, timezone

import pytest

from jarvis.core.errors import InvalidInputError, NotFoundError
from jarvis.core.timeutil import from_db
from jarvis.db.database import Database, init_db
from jarvis.services.tasks import TaskService

UTC = timezone.utc


class Clock:
    def __init__(self):
        self.t = datetime(2026, 11, 28, 10, 0, 0, tzinfo=UTC)

    def __call__(self):
        return self.t

    def advance(self, **kw):
        self.t += timedelta(**kw)


def make(tmp_path):
    path = tmp_path / "j.db"
    init_db(path)
    clock = Clock()
    return TaskService(Database(path), clock), clock


def at(clock, **kw):
    return clock.t + timedelta(**kw)


# ----------------------------------------------------------------------- create
def test_create_a_task_without_a_date(tmp_path):
    svc, _ = make(tmp_path)
    t = svc.add("task", "  Buy   milk ")
    assert (t.kind, t.title, t.status, t.due_at, t.notify, t.notified_at) == ("task", "Buy milk", "open", None, False, None)


def test_create_a_reminder(tmp_path):
    svc, clock = make(tmp_path)
    r = svc.add("reminder", "Call mom", due=at(clock, hours=2))
    assert (r.kind, r.notify, r.due_at, r.remind_at) == ("reminder", True, "2026-11-28T12:00:00Z", "2026-11-28T12:00:00Z")


def test_a_reminder_needs_a_time(tmp_path):
    svc, _ = make(tmp_path)
    with pytest.raises(InvalidInputError):
        svc.add("reminder", "Call mom")
    assert svc.counts()["reminders_open"] == 0


def test_a_task_can_opt_in_to_notifying_but_needs_a_time_for_it(tmp_path):
    svc, clock = make(tmp_path)
    with pytest.raises(InvalidInputError):
        svc.add("task", "x", notify=True)
    t = svc.add("task", "x", due=at(clock, hours=1), notify=True)
    assert t.notify and t.remind_at == t.due_at
    assert svc.add("task", "y", due=at(clock, hours=1)).remind_at is None  # a dated task does not notify by default


@pytest.mark.parametrize("title", ["", "   ", "x" * 201])
def test_title_is_validated(tmp_path, title):
    svc, _ = make(tmp_path)
    with pytest.raises(InvalidInputError):
        svc.add("task", title)


def test_invalid_kind_and_overlong_notes(tmp_path):
    svc, _ = make(tmp_path)
    with pytest.raises(InvalidInputError):
        svc.add("event", "x")
    with pytest.raises(InvalidInputError):
        svc.add("task", "x", notes="n" * 2001)


def test_times_are_stored_in_utc_from_local_input(tmp_path):
    svc, _ = make(tmp_path)
    local_naive = datetime(2026, 12, 3, 17, 30)  # the user's wall clock
    t = svc.add("reminder", "Meeting", due=local_naive)
    assert t.due_at == local_naive.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")  # whatever the OS timezone is


# ------------------------------------------------------------------------ overdue
def test_overdue_is_computed_from_the_clock(tmp_path):
    svc, clock = make(tmp_path)
    t = svc.add("task", "Pay rent", due=at(clock, hours=1))
    assert svc.get(t.id).to_dict(clock())["overdue"] is False
    clock.advance(hours=2)
    assert svc.get(t.id).to_dict(clock())["overdue"] is True
    svc.complete(t.id)
    assert svc.get(t.id).to_dict(clock())["overdue"] is False  # done items are never overdue
    undated = svc.add("task", "Someday")
    clock.advance(days=400)
    assert undated.overdue(clock()) is False


def test_overdue_filter_and_counts(tmp_path):
    svc, clock = make(tmp_path)
    late = svc.add("task", "late", due=at(clock, minutes=5))
    svc.add("task", "later", due=at(clock, days=2))
    svc.add("reminder", "soon", due=at(clock, minutes=10))
    svc.add("task", "undated")
    clock.advance(minutes=30)
    assert [t.title for t in svc.find(overdue=True)] == ["late", "soon"]
    assert [t.title for t in svc.find(overdue=False)] == ["later", "undated"]
    assert svc.counts() == {"tasks_open": 3, "tasks_done": 0, "reminders_open": 1, "reminders_done": 0, "overdue": 2}
    svc.complete(late.id)
    assert svc.counts()["tasks_done"] == 1 and svc.counts()["overdue"] == 1


# ---------------------------------------------------------------------- listing
def test_listing_order_filters_and_search(tmp_path):
    svc, clock = make(tmp_path)
    svc.add("task", "undated task")
    svc.add("task", "far", due=at(clock, days=3))
    svc.add("task", "near", due=at(clock, hours=1))
    done = svc.add("task", "finished one")
    svc.complete(done.id)
    svc.add("reminder", "a reminder", due=at(clock, hours=2))
    assert [t.title for t in svc.find(kind="task")] == ["near", "far", "undated task", "finished one"]  # open by due date, undated, then done
    assert [t.title for t in svc.find(kind="task", status="open")] == ["near", "far", "undated task"]
    assert [t.title for t in svc.find(status="done")] == ["finished one"]
    assert [t.title for t in svc.find(q="REMIND")] == ["a reminder"]
    svc.add("task", "100% done_ish")
    assert [t.title for t in svc.find(q="100%")] == ["100% done_ish"] and [t.title for t in svc.find(q="_")] == ["100% done_ish"]


def test_search_looks_at_notes_too(tmp_path):
    svc, _ = make(tmp_path)
    svc.add("task", "Taxes", notes="ask the accountant about receipts")
    assert [t.title for t in svc.find(q="accountant")] == ["Taxes"]


# ------------------------------------------------------------------------- edit
def test_edit_title_notes_and_due(tmp_path):
    svc, clock = make(tmp_path)
    t = svc.add("task", "Old", due=at(clock, hours=1))
    e = svc.update(t.id, title="New", notes="n", due=at(clock, hours=5))
    assert (e.title, e.notes, e.due_at) == ("New", "n", "2026-11-28T15:00:00Z")
    assert svc.update(t.id, due=None).due_at is None  # a task's date can be cleared
    assert svc.update(t.id, title="Kept").due_at is None  # leaving `due` out leaves it alone


def test_a_reminder_cannot_lose_its_time(tmp_path):
    svc, clock = make(tmp_path)
    r = svc.add("reminder", "x", due=at(clock, hours=1))
    with pytest.raises(InvalidInputError):
        svc.update(r.id, due=None)
    assert svc.get(r.id).due_at is not None


def test_changing_the_time_rearms_the_notification(tmp_path):
    svc, clock = make(tmp_path)
    r = svc.add("reminder", "x", due=at(clock, minutes=1))
    clock.advance(minutes=2)
    assert svc.mark_notified(r.id) and svc.due_for_notification() == []
    moved = svc.update(r.id, due=at(clock, minutes=10))
    assert moved.notified_at is None and moved.remind_at == moved.due_at
    clock.advance(minutes=11)
    assert [t.id for t in svc.due_for_notification()] == [r.id]


def test_switching_notify_on_and_off_for_a_task(tmp_path):
    svc, clock = make(tmp_path)
    t = svc.add("task", "x", due=at(clock, hours=1))
    assert svc.update(t.id, notify=True).remind_at == t.due_at
    assert svc.update(t.id, notify=False).remind_at is None
    undated = svc.add("task", "y")
    with pytest.raises(InvalidInputError):
        svc.update(undated.id, notify=True)


def test_edit_validation(tmp_path):
    svc, _ = make(tmp_path)
    t = svc.add("task", "x")
    with pytest.raises(InvalidInputError):
        svc.update(t.id, title="  ")
    with pytest.raises(NotFoundError):
        svc.update(9999, title="x")


# ------------------------------------------------------------ complete / reopen / delete
def test_complete_reopen(tmp_path):
    svc, clock = make(tmp_path)
    t = svc.add("task", "x")
    clock.advance(minutes=3)
    done = svc.complete(t.id)
    assert done.status == "done" and done.completed_at == "2026-11-28T10:03:00Z"
    clock.advance(minutes=3)
    assert svc.complete(t.id).completed_at == "2026-11-28T10:03:00Z"  # completing twice changes nothing
    back = svc.reopen(t.id)
    assert back.status == "open" and back.completed_at is None


def test_delete_variants(tmp_path):
    svc, clock = make(tmp_path)
    a, b, c = (svc.add("task", n) for n in "abc")
    r = svc.add("reminder", "r", due=at(clock, hours=1))
    for x in (a, r):
        svc.complete(x.id)
    assert svc.delete(b.id).title == "b"
    with pytest.raises(NotFoundError):
        svc.delete(b.id)
    assert svc.delete_completed(kind="reminder") == 1 and svc.get(a.id)  # only the finished reminder went
    assert svc.delete_completed() == 1  # then the finished task
    assert svc.delete_many([c.id, 12345]) == 1 and svc.counts()["tasks_open"] == 0


# ------------------------------------------------------------------- notifications
def test_only_open_notifying_unfired_due_items_are_picked(tmp_path):
    svc, clock = make(tmp_path)
    due = svc.add("reminder", "due", due=at(clock, minutes=1))
    svc.add("reminder", "future", due=at(clock, hours=1))
    svc.add("task", "no notify", due=at(clock, minutes=1))
    done = svc.add("reminder", "done", due=at(clock, minutes=1))
    svc.complete(done.id)
    assert svc.due_for_notification() == []
    clock.advance(minutes=5)
    assert [t.title for t in svc.due_for_notification()] == ["due"]
    assert svc.mark_notified(due.id) is True
    assert svc.mark_notified(due.id) is False  # a second claim loses: it can never fire twice
    assert svc.due_for_notification() == []


def test_snooze_moves_the_time_and_rearms(tmp_path):
    svc, clock = make(tmp_path)
    r = svc.add("reminder", "x", due=at(clock, minutes=1))
    clock.advance(minutes=2)
    svc.mark_notified(r.id)
    s = svc.snooze(r.id, minutes=10)  # the clock reads 10:02, so it moves to 10:12
    assert s.due_at == "2026-11-28T10:12:00Z" and s.notified_at is None and not s.overdue(clock())
    clock.advance(minutes=5)  # 10:07: not yet
    assert svc.due_for_notification() == []
    clock.advance(minutes=6)  # 10:13: due again, and it fires a second time
    assert [t.id for t in svc.due_for_notification()] == [r.id]


def test_snooze_rules(tmp_path):
    svc, clock = make(tmp_path)
    task = svc.add("task", "plain")
    with pytest.raises(InvalidInputError):
        svc.snooze(task.id)  # doesn't notify
    r = svc.add("reminder", "x", due=at(clock, minutes=1))
    svc.complete(r.id)
    with pytest.raises(InvalidInputError):
        svc.snooze(r.id)  # finished
    r2 = svc.add("reminder", "y", due=at(clock, minutes=1))
    assert svc.snooze(r2.id, until=at(clock, days=1)).due_at == "2026-11-29T10:00:00Z"


# ------------------------------------------------------------------- persistence
def test_everything_survives_a_restart(tmp_path):
    svc, clock = make(tmp_path)
    t = svc.add("task", "Buy milk", due=at(clock, hours=3), notes="2 litres")
    r = svc.add("reminder", "Call mom", due=at(clock, hours=1))
    svc.complete(t.id)
    again = TaskService(Database(tmp_path / "j.db"), clock)  # a new process, same file
    assert again.get(t.id).status == "done" and again.get(t.id).notes == "2 litres"
    assert again.get(r.id).title == "Call mom" and again.counts()["reminders_open"] == 1
    clock.advance(hours=2)
    assert [x.id for x in again.due_for_notification()] == [r.id]  # and a reminder missed while "off" is still due


def test_stored_times_are_comparable_strings(tmp_path):
    svc, clock = make(tmp_path)
    t = svc.add("reminder", "x", due=at(clock, hours=1))
    assert from_db(t.due_at) == at(clock, hours=1)
