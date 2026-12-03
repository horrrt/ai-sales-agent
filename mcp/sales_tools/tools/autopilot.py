"""Earned autonomy: steps a person approves today that the agent may take alone once the record shows it can.

Off until an admin turns it on in the customer brief (update_brief section "autopilot"):

    {"emails":  {"enabled": false, "min_history": 30, "min_unedited_rate": 0.9, "spot_check_rate": 0.2,
                 "max_per_day": 10},
     "booking": {"enabled": false}}

Emails (auto_approve_email). A draft is approved without asking only when every check passes, cheapest first:
1. autopilot for emails is on, and fewer than max_per_day emails were auto-approved today;
2. it is a first email or a follow-up to the lead alone: no reply in the thread yet, nobody in cc, sent to the
   lead's own address (answers to questions, handovers and new recipients always go to a person);
3. no price, discount or money in it;
4. the track record of its segment (the lead's country and industry): at least min_history emails decided by
   people, at least min_unedited_rate of them approved without an edit;
5. autopilot isn't paused in that segment: after 10 autopilot emails, they must get positive replies about as
   often as the emails people approved (no more than 10 points less), and at most 1 unsubscribe;
6. it isn't drawn as a spot check (spot_check_rate of qualifying drafts still go to a person, so the track
   record keeps growing and stays honest);
7. a yes/no check finds no claim the customer brief doesn't support (no answer: a person decides).
Otherwise the result says why and the agent asks a person with record_approval, exactly as without autopilot.
Only decisions made by people count towards the track record; autopilot never grades itself.

Booking (auto_book_meeting): after a positive reply and assign_rep, book the first free slot in the assigned
rep's calendar without asking. The prospect asked to talk and the rep can move it, so it is easy to undo.
Quotes, discounts, contracts, outcomes, payments, rule changes, the team and the brief always ask a person.
"""
import hashlib
from collections import defaultdict

from ..app import mcp
from ..decide import decide
from ..store import BRIEF, INBOX, INTERACTIONS, LEADS, OUTBOX, REPS, clock, log_event, now, set_stage
from . import handoff, outreach

AUTOPILOT = "autopilot"  # the `by` of everything autopilot decides
DEFAULTS = {"emails": {"enabled": False, "min_history": 30, "min_unedited_rate": 0.9, "spot_check_rate": 0.2,
                       "max_per_day": 10},
            "booking": {"enabled": False}}
MIN_HISTORY_FLOOR = 10      # an admin can't turn autopilot on with less history than this
PAUSE_AFTER = 10            # autopilot emails in a segment before its replies are compared with people's
PAUSE_GAP = 0.10            # paused when its positive-reply rate is this much below people's
MAX_UNSUBSCRIBES = 1
MONEY_WORDS = ("€", "$", " eur", "euro", " sek", " nok", " dkk", " kr ", "price", "pricing", "discount", "% off",
               "per month", "/month", "a month", "per year", "free trial", "cost")


def policy() -> dict:
    saved = BRIEF.get("autopilot") or {}
    return {k: {**v, **(saved.get(k) or {})} for k, v in DEFAULTS.items()}


def check_policy(value: dict) -> list[str]:
    """Problems with an autopilot section for update_brief (merged with what's saved). Empty list: fine."""
    problems = []
    for key in value:
        if key not in DEFAULTS:
            problems.append(f"autopilot has no {key!r}; it has {sorted(DEFAULTS)}")
    merged = {k: {**policy()[k], **(value.get(k) or {})} for k in DEFAULTS}
    e = merged["emails"]
    for k in e:
        if k not in DEFAULTS["emails"]:
            problems.append(f"autopilot.emails has no {k!r}; it has {sorted(DEFAULTS['emails'])}")
    for k in merged["booking"]:
        if k not in DEFAULTS["booking"]:
            problems.append(f"autopilot.booking has no {k!r}")
    if not isinstance(e.get("min_history"), int) or e["min_history"] < MIN_HISTORY_FLOOR:
        problems.append(f"min_history must be a whole number of at least {MIN_HISTORY_FLOOR}")
    for k in ("min_unedited_rate", "spot_check_rate"):
        if not isinstance(e.get(k), (int, float)) or not 0 <= e[k] <= 1:
            problems.append(f"{k} must be between 0 and 1")
    if isinstance(e.get("min_unedited_rate"), (int, float)) and e["min_unedited_rate"] < 0.7:
        problems.append("min_unedited_rate below 0.7 would let autopilot send emails people often change")
    if not isinstance(e.get("max_per_day"), int) or not 1 <= e["max_per_day"] <= 50:
        problems.append("max_per_day must be between 1 and 50")
    return problems


def segment(lead: dict) -> str:
    c = lead.get("company") or {}
    return f"{c.get('country') or '?'} · {c.get('industry') or '?'}"


def _human_decisions() -> dict[str, list[str]]:
    """Per segment, the email decisions people made: approve, edit or reject (oldest first)."""
    out: dict[str, list[str]] = defaultdict(list)
    for e in INTERACTIONS:
        if e.get("stage") != "approval" or e.get("by") in (AUTOPILOT, "tool"):
            continue
        if e.get("by") == "agent" and e.get("outcome") != "failure":
            continue  # the agent logs a rejection made in Fleet's approval box (the tool never ran); nothing else
        msg = e.get("message") or ""
        if msg.startswith("quote") or e.get("lead_id") not in LEADS:
            continue
        kind = "reject" if e.get("outcome") == "failure" else "edit" if msg.startswith("approved with edits") else \
            "approve" if msg.startswith("approved") else None
        if kind:
            out[segment(LEADS[e["lead_id"]])].append(kind)
    return out


def _first_emails() -> dict[str, list[tuple[str, str | None]]]:
    """Per segment, each lead's first email: (who approved it, the reply label it got or None)."""
    out: dict[str, list[tuple[str, str | None]]] = defaultdict(list)
    seen = set()
    for m in OUTBOX:
        lid = m.get("lead_id")
        if m.get("direction") != "out" or m.get("kind") or lid in seen or lid not in LEADS or m.get("status") != "sent":
            continue
        seen.add(lid)
        lead = LEADS[lid]
        out[segment(lead)].append((m.get("approved_by") or "person", (lead.get("outreach") or {}).get("reply_label")))
    return out


def _outcomes(emails: list[tuple[str, str | None]], autopilot: bool) -> dict:
    mine = [label for by, label in emails if (by == AUTOPILOT) == autopilot]
    return {"sent": len(mine), "positive": sum(1 for x in mine if x == "positive"),
            "unsubscribe": sum(1 for x in mine if x == "unsubscribe"),
            "positive_rate": round(sum(1 for x in mine if x == "positive") / len(mine), 2) if mine else None}


def segment_status(seg: str) -> dict:
    """Track record, autopilot results and whether autopilot may approve emails in this segment."""
    p = policy()["emails"]
    decisions = _human_decisions().get(seg, [])
    unedited = round(decisions.count("approve") / len(decisions), 2) if decisions else None
    emails = _first_emails().get(seg, [])
    human, auto = _outcomes(emails, False), _outcomes(emails, True)
    paused = None
    if auto["unsubscribe"] > MAX_UNSUBSCRIBES:
        paused = f"{auto['unsubscribe']} autopilot emails got an unsubscribe"
    elif auto["sent"] >= PAUSE_AFTER and human["positive_rate"] is not None and \
            auto["positive_rate"] < human["positive_rate"] - PAUSE_GAP:
        paused = (f"autopilot emails got positive replies {auto['positive_rate']:.0%} of the time, "
                  f"against {human['positive_rate']:.0%} for emails people approved")
    earned = len(decisions) >= p["min_history"] and unedited is not None and unedited >= p["min_unedited_rate"]
    if not earned:
        why = (f"{len(decisions)} of {p['min_history']} emails decided by people so far" if len(decisions) < p["min_history"]
               else f"{unedited:.0%} approved without edits, needs {p['min_unedited_rate']:.0%}")
    else:
        why = paused
    return {"segment": seg, "decided_by_people": len(decisions), "approved_unedited": decisions.count("approve"),
            "edited": decisions.count("edit"), "rejected": decisions.count("reject"), "unedited_rate": unedited,
            "earned": earned, "paused": paused, "may_auto_approve": bool(p["enabled"] and earned and not paused),
            "why_not": None if (p["enabled"] and earned and not paused) else ("autopilot for emails is off" if not p["enabled"] else why),
            "people_approved_emails": human, "autopilot_emails": auto}


def _spot_check(lead_id: str, draft_hash: str, rate: float) -> bool:
    """Deterministic draw, so the same draft always gets the same answer (reproducible, testable)."""
    n = int(hashlib.sha256(f"{lead_id}:{draft_hash}".encode()).hexdigest()[:8], 16) / 0xFFFFFFFF
    return n < rate


def _auto_approved_today() -> int:
    today = clock().date().isoformat()
    return sum(1 for e in INTERACTIONS if e.get("stage") == "approval" and e.get("by") == AUTOPILOT
               and (e.get("timestamp") or "")[:10] == today and (e.get("message") or "").startswith("auto-approved"))


def _to_person(lead_id: str, reason: str, **extra) -> dict:
    log_event(lead_id, "approval", "skipped", f"autopilot: a person decides ({reason})", by=AUTOPILOT, **extra)
    return {"ok": True, "approved": False, "reason": reason, **extra,
            "next": "record_approval with the subject, body, to and cc from save_draft: a person decides"}


@mcp.tool()
def auto_approve_email(lead_id: str) -> dict:
    """Try to approve the saved draft without asking, from the approval track record. Never asks anyone.

    Call it after save_draft. approved true: call send_email. approved false: the reason says why (autopilot
    off, a reply in the thread, a price in the email, too little track record, paused, a spot check, or a claim
    the brief doesn't support), so call record_approval and a person decides, as usual."""
    lead = LEADS.get(lead_id)
    if lead is None:
        return {"ok": False, "error": "unknown_lead"}
    out = lead.get("outreach") or {}
    if lead.get("stage") != "drafted" or not out.get("draft_body"):
        return {"ok": False, "error": "no_draft_to_approve"}
    p = policy()["emails"]
    if not p["enabled"]:
        return {"ok": True, "approved": False, "reason": "autopilot for emails is off",
                "next": "record_approval with the subject, body, to and cc from save_draft: a person decides"}
    if _auto_approved_today() >= p["max_per_day"]:
        return _to_person(lead_id, f"autopilot already approved {p['max_per_day']} emails today")
    if any(m.get("lead_id") == lead_id for m in INBOX) or out.get("reply_label"):
        return _to_person(lead_id, "the prospect has written to us, so the answer needs a person")
    to, cc = out.get("draft_to") or [], out.get("draft_cc") or []
    if cc or [outreach._addr(a) for a in to] != [outreach._addr(lead["person"]["email"])]:
        return _to_person(lead_id, "it goes to someone other than the lead alone")
    text = f" {out['draft_subject']} {out['draft_body']} ".lower()
    money = [w.strip() for w in MONEY_WORDS if w in text]
    if money:
        return _to_person(lead_id, f"it mentions money ({', '.join(money[:3])})")
    seg = segment(lead)
    status = segment_status(seg)
    if not status["earned"] or status["paused"]:
        return _to_person(lead_id, status["why_not"], segment=seg)
    draft_hash = outreach._hash_of(out)
    if _spot_check(lead_id, draft_hash, p["spot_check_rate"]):
        return _to_person(lead_id, "spot check: a share of qualifying emails still goes to a person", segment=seg)
    claims = decide("Does this email claim anything about the product, the offer, customers or results that the "
                    "customer brief does not support?",
                    {"email": {"subject": out["draft_subject"], "body": out["draft_body"]},
                     "brief": {k: BRIEF.get(k) for k in ("offer", "product_info", "won_deals", "pricing", "exclusions")}})
    if claims["answer"] is not False:
        return _to_person(lead_id, "it may claim something the brief doesn't support" if claims["answer"]
                          else "the claims check had no answer", segment=seg, check=claims.get("reason"))
    evidence = {"segment": seg, "decided_by_people": status["decided_by_people"], "unedited_rate": status["unedited_rate"],
                "min_history": p["min_history"], "min_unedited_rate": p["min_unedited_rate"]}
    out["approval"] = {"decision": "approve", "by": AUTOPILOT, "at": now(), "note": "", "draft_hash": draft_hash,
                       "evidence": evidence}
    set_stage(lead, "approved")
    log_event(lead_id, "approval", "success",
              f"auto-approved: {status['approved_unedited']} of {status['decided_by_people']} emails in {seg} approved unedited",
              by=AUTOPILOT, autopilot=evidence)
    return {"ok": True, "approved": True, "evidence": evidence, "next": "send_email"}


@mcp.tool()
def auto_book_meeting(lead_id: str) -> dict:
    """After a positive reply and assign_rep: book the first free slot in the assigned rep's calendar without
    asking, if autopilot booking is on. booked false: the reason says why, so book with book_meeting as usual
    (a person approves). booked true: save the call brief and tell the rep it was booked automatically and that
    they can move it (reschedule_meeting)."""
    lead = LEADS.get(lead_id)
    if lead is None:
        return {"ok": False, "error": "unknown_lead"}
    usual = "find_free_slots and book_meeting: a person approves"
    if not policy()["booking"]["enabled"]:
        return {"ok": True, "booked": False, "reason": "autopilot booking is off", "next": usual}
    h = lead.get("handoff") or {}
    rep_id = h.get("rep_id")
    if (lead.get("outreach") or {}).get("reply_label") != "positive":
        return {"ok": True, "booked": False, "reason": "only after a positive reply", "next": usual}
    if not rep_id or rep_id not in REPS:
        return {"ok": True, "booked": False, "reason": "no rep assigned yet", "next": "assign_rep first"}
    if h.get("meeting_status") == "booked":
        return {"ok": False, "error": "already_booked", "meeting_start": h.get("meeting_start")}
    slots = handoff.find_free_slots(rep_id, lead_id=lead_id)
    if not slots:
        return {"ok": True, "booked": False, "reason": f"{REPS[rep_id].get('name', rep_id)} has no free slot in the next days",
                "next": "ask the rep in #all-salesteam which time works, then book_meeting"}
    r = handoff.book_meeting(lead_id, rep_id, slots[0], by=rep_id)
    if not r.get("ok"):
        return {"ok": True, "booked": False, "reason": r.get("error"), "next": usual}
    log_event(lead_id, "handoff", "success", f"booked automatically (autopilot): first free slot for {rep_id}",
              by=AUTOPILOT, channel="calendar")
    return {**r, "booked": True, "autopilot": True,
            "next": "save_call_brief, then tell the rep in #all-salesteam it was booked automatically and that they can move it"}


@mcp.tool()
def get_autopilot_report() -> dict:
    """The autopilot policy and, per segment (country and industry), the track record of emails people decided,
    whether autopilot may approve there and why not, and how autopilot emails did against people-approved ones."""
    segs = sorted(set(_human_decisions()) | set(_first_emails()))
    return {"policy": policy(), "segments": [segment_status(s) for s in segs],
            "auto_approved_today": _auto_approved_today(),
            "auto_booked": sum(1 for e in INTERACTIONS if e.get("by") == AUTOPILOT and e.get("stage") == "handoff")}
