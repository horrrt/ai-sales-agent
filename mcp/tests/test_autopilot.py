"""Earned autonomy (tools/autopilot.py): a draft is approved without asking only when the record of human
approvals in its segment has earned it, every check passes, and it isn't a spot check. Booking is automatic only
after a positive reply. Everything else still asks a person."""
import json

import pytest

from sales_tools import decide as decide_mod
from sales_tools import store
from sales_tools.tools import autopilot, handoff, onboarding, outreach, positioning, research

IN_HOURS = "2026-11-24T10:00:00+01:00"
SOURCE_AT_START = json.loads(json.dumps(store.SOURCE))
ON = {"emails": {"enabled": True, "spot_check_rate": 0.0}, "booking": {"enabled": True}}


@pytest.fixture(autouse=True)
def fresh():
    for obj in (store.LEADS, store.APPROVALS, store.CALENDARS, store.WEBSITES):
        obj.clear()
    for obj in (store.INTERACTIONS, store.QUEUE, store.OUTBOX, store.INBOX, store.PROPOSALS):
        obj.clear()
    store.SOURCE.clear()
    store.SOURCE.update(json.loads(json.dumps(SOURCE_AT_START)))
    store.CLOCK.clear()
    store.CLOCK["now"] = IN_HOURS
    store.REPS.clear()
    store.REPS.update(json.loads((store.DATA / "reps.demo.json").read_text()))
    store.BRIEF.clear()
    store.BRIEF.update(json.loads((store.DATA / "customer_brief.demo.json").read_text()))
    decide_mod.BACKEND = lambda q, e, o: {"answer": "brief does not support" in q and False or True, "confidence": 0.9,
                                          "reason": "stub", "backend": "stub"}
    yield
    decide_mod.BACKEND = None


def no_unsupported_claims():
    """Every gate says yes, except the claims check, which finds nothing unsupported."""
    decide_mod.BACKEND = lambda q, e, o: {"answer": False if "does not support" in q else True, "confidence": 0.9,
                                          "reason": "stub", "backend": "stub"}


def history(decisions: list[str], country="SE", industry="B2B SaaS", by="rep-2"):
    """Past email decisions by people in one segment, as record_approval logs them."""
    for i, d in enumerate(decisions):
        lid = f"H-{country}-{industry[:3]}-{len(store.LEADS)}-{i}"
        store.LEADS[lid] = {"lead_id": lid, "company": {"name": "Old Co", "country": country, "industry": industry},
                            "person": {"email": f"{lid}@x.sandbox.test"}, "stage": "sent"}
        msg = {"approve": "approved", "edit": "approved with edits", "reject": "rejected: tone"}[d]
        store.log_event(lid, "approval", "failure" if d == "reject" else "success", msg, by=by)


def drafted(lead_id="L-001", body="Body of the email, about security questionnaires"):
    no_unsupported_claims()
    assert research.add_lead(lead_id)["status"] == "added"
    research.research_target(lead_id)
    assert research.check_ready_to_write(lead_id)["ready"] is True
    fact = store.LEADS[lead_id]["research"]["facts"][0]["fact"]
    assert positioning.save_positioning(lead_id, "A real angle for this lead", [fact], 0.7)["ok"]
    assert outreach.save_draft(lead_id, "Security reviews", body)["ok"]


def turn_on(**emails):
    store.BRIEF["autopilot"] = {"emails": {**ON["emails"], **emails}, "booking": dict(ON["booking"])}


def test_off_by_default_nothing_changes():
    drafted()
    r = autopilot.auto_approve_email("L-001")
    assert r["approved"] is False and r["reason"] == "autopilot for emails is off"
    assert store.LEADS["L-001"]["stage"] == "drafted"
    assert outreach.send_email("L-001")["error"] == "not_approved"


def test_a_segment_with_enough_unedited_human_approvals_is_auto_approved_and_sent():
    history(["approve"] * 29 + ["edit"])  # SE · B2B SaaS, where L-001 is: 29 of 30 unedited
    turn_on()
    drafted()
    r = autopilot.auto_approve_email("L-001")
    assert r["approved"] is True and r["next"] == "send_email"
    assert r["evidence"]["decided_by_people"] == 30 and r["evidence"]["unedited_rate"] == 0.97
    sent = outreach.send_email("L-001")
    assert sent["ok"] and sent["status"] == "sent"
    assert store.OUTBOX[-1]["approved_by"] == "autopilot"
    row = [e for e in store.INTERACTIONS if e["by"] == "autopilot" and e["stage"] == "approval"][-1]
    assert row["message"].startswith("auto-approved")  # not "approved": LangSmith gets no human-approval feedback for it


def test_too_little_history_or_too_many_edits_goes_to_a_person():
    turn_on()
    history(["approve"] * 12)
    drafted()
    r = autopilot.auto_approve_email("L-001")
    assert r["approved"] is False and r["reason"] == "12 of 30 emails decided by people so far"
    history(["edit"] * 18)  # now 30, but only 40% unedited
    assert autopilot.auto_approve_email("L-001")["reason"] == "40% approved without edits, needs 90%"


def test_history_in_another_segment_does_not_count():
    turn_on()
    history(["approve"] * 40, country="FI")
    drafted()
    assert "0 of 30" in autopilot.auto_approve_email("L-001")["reason"]


def test_autopilot_approvals_never_count_towards_the_track_record():
    turn_on()
    history(["approve"] * 25)
    history(["approve"] * 10, by="autopilot")
    drafted()
    assert autopilot.auto_approve_email("L-001")["reason"] == "25 of 30 emails decided by people so far"


def test_rejections_logged_by_the_agent_from_fleets_approval_box_count():
    history(["approve"] * 29)
    history(["reject"], by="agent")
    assert autopilot.segment_status("SE · B2B SaaS")["decided_by_people"] == 30


def test_money_a_reply_in_the_thread_or_extra_recipients_always_go_to_a_person():
    history(["approve"] * 30)
    turn_on()
    drafted(body="Kvitto costs EUR 650 a month")
    assert "mentions money" in autopilot.auto_approve_email("L-001")["reason"]
    assert outreach.save_draft("L-001", "Security reviews", "A plain email", cc=["boss@acme.sandbox.test"])["ok"]
    assert autopilot.auto_approve_email("L-001")["reason"] == "it goes to someone other than the lead alone"
    assert outreach.save_draft("L-001", "Security reviews", "A plain email")["ok"]
    store.LEADS["L-001"]["outreach"]["reply_label"] = "positive"
    assert "has written to us" in autopilot.auto_approve_email("L-001")["reason"]


def test_an_unsupported_claim_or_no_answer_goes_to_a_person():
    history(["approve"] * 30)
    turn_on()
    drafted()
    decide_mod.BACKEND = lambda q, e, o: {"answer": True, "confidence": 0.9, "reason": "names a customer", "backend": "stub"}
    assert "may claim" in autopilot.auto_approve_email("L-001")["reason"]
    decide_mod.BACKEND = lambda q, e, o: {"answer": None, "confidence": None, "reason": "down", "backend": "error"}
    assert autopilot.auto_approve_email("L-001")["reason"] == "the claims check had no answer"


def test_spot_checks_send_a_share_of_qualifying_drafts_to_a_person():
    history(["approve"] * 30)
    turn_on(spot_check_rate=1.0)
    drafted()
    r = autopilot.auto_approve_email("L-001")
    assert r["approved"] is False and r["reason"].startswith("spot check")
    assert store.LEADS["L-001"]["stage"] == "drafted"  # record_approval still works as usual afterwards


def test_the_daily_cap_holds():
    history(["approve"] * 30)
    turn_on(max_per_day=1)
    drafted()
    store.log_event("X", "approval", "success", "auto-approved: earlier today", by="autopilot")
    assert "already approved 1" in autopilot.auto_approve_email("L-001")["reason"]


def sent_first_email(lid, by, label, seg=("SE", "B2B SaaS")):
    store.LEADS[lid] = {"lead_id": lid, "company": {"name": lid, "country": seg[0], "industry": seg[1]},
                        "person": {"email": f"{lid}@x.sandbox.test"}, "outreach": {"reply_label": label}}
    store.OUTBOX.append({"lead_id": lid, "direction": "out", "status": "sent", "approved_by": by})


def test_autopilot_pauses_when_its_emails_do_worse_than_peoples():
    history(["approve"] * 30)
    for i in range(10):
        sent_first_email(f"P{i}", "rep-2", "positive" if i < 4 else None)       # people: 40% positive
        sent_first_email(f"A{i}", "autopilot", "positive" if i < 2 else None)   # autopilot: 20%
    s = autopilot.segment_status("SE · B2B SaaS")
    assert s["earned"] and s["paused"].startswith("autopilot emails got positive replies 20%")
    turn_on()
    drafted()
    assert autopilot.auto_approve_email("L-001")["reason"] == s["paused"]


def test_two_unsubscribes_pause_autopilot():
    history(["approve"] * 30)
    sent_first_email("A1", "autopilot", "unsubscribe")
    sent_first_email("A2", "autopilot", "unsubscribe")
    assert "unsubscribe" in autopilot.segment_status("SE · B2B SaaS")["paused"]


def positive_reply_assigned(lead_id="L-001"):
    drafted(lead_id)
    store.LEADS[lead_id]["outreach"]["reply_label"] = "positive"
    assert handoff.assign_rep(lead_id)["ok"]


def test_auto_booking_takes_the_first_free_slot_after_a_positive_reply():
    turn_on()
    positive_reply_assigned()
    rep = store.LEADS["L-001"]["handoff"]["rep_id"]
    first = handoff.find_free_slots(rep, lead_id="L-001")[0]
    r = autopilot.auto_book_meeting("L-001")
    assert r["booked"] is True and r["start"] == first
    assert store.LEADS["L-001"]["handoff"]["meeting_status"] == "booked"
    assert any(e["by"] == "autopilot" and e["stage"] == "handoff" for e in store.INTERACTIONS)


def test_auto_booking_needs_the_switch_a_positive_reply_and_a_rep():
    positive_reply_assigned()
    assert autopilot.auto_book_meeting("L-001")["reason"] == "autopilot booking is off"
    turn_on()
    store.LEADS["L-001"]["outreach"]["reply_label"] = "not_now"
    assert autopilot.auto_book_meeting("L-001")["reason"] == "only after a positive reply"


def test_only_an_admin_turns_it_on_and_not_with_too_little_history():
    r = onboarding.update_brief("autopilot", {"emails": {"enabled": True}}, by="rep-2")
    assert r["error"] == "not_allowed"
    r = onboarding.update_brief("autopilot", {"emails": {"enabled": True, "min_history": 3}}, by="rep-1")
    assert r["error"] == "autopilot_problems" and "at least 10" in r["problems"][0]
    r = onboarding.update_brief("autopilot", {"emails": {"enabled": True}}, by="rep-1")
    assert r["ok"] and store.BRIEF["autopilot"]["emails"] == {**autopilot.DEFAULTS["emails"], "enabled": True}
    assert store.BRIEF["autopilot"]["booking"]["enabled"] is False  # merged, not replaced


def test_the_report_lists_each_segment():
    history(["approve"] * 5)
    history(["reject"] * 2, country="NO", industry="IT services")
    rep = autopilot.get_autopilot_report()
    by_seg = {s["segment"]: s for s in rep["segments"]}
    assert by_seg["SE · B2B SaaS"]["decided_by_people"] == 5 and by_seg["NO · IT services"]["rejected"] == 2
    assert rep["policy"]["emails"]["enabled"] is False
