"""Store for the sandbox tool server: the lead sheet, the event log, reps, approvals and the wait queue.

Owner: Ayaan. Still in memory, with an optional JSON snapshot so a local server keeps its state across
restarts: set SALES_STATE=path/to/state.json. The snapshot is written after every tool call (see
server.py). On Cloud Run the filesystem is wiped on restart, so a deployed server still needs a real
database (docs/fleet-prompts-v2.md §2).

- SOURCE: candidate leads the lead search can find (the personas with SALES_LEADS=personas, otherwise
  data/sample_leads.json). Not the record: a candidate only becomes a lead through add_lead.
- LEADS: the lead sheet, keyed by lead_id. add_lead skips duplicates by email and domain.
- INTERACTIONS: the event log, append-only.
- REPS: the sales team and their traffic lights (data/reps.json, else data/reps.demo.json).
- APPROVALS: one per draft, written by record_approval; send_email checks it.
- OUTBOX: every email we send (or hold until business hours), as a message record: from, to, cc, subject,
  body, thread_id, sent_at or scheduled_for.
- INBOX: every email we receive: from, to, cc, subject, body, received_at, in_reply_to, attachments.
- CLOCK: SALES_NOW (or CLOCK["now"]) fixes the time for tests and evals; otherwise the real time.
- QUEUE: positive replies waiting for a rep when every rep is red.
- CALENDARS: each rep's calendar, rep_id -> events {event_id, start, end, kind busy|meeting, status, lead_id}
  (data/calendars.json, else data/calendars.demo.json, else empty).
- PROPOSALS: rule changes the weekly review proposes, for a person to approve.
"""
import json
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from . import sim, tracing

DATA = Path(__file__).resolve().parents[2] / "data"


CLOCK: dict = {}  # {"now": iso time} pins the clock; saved with the state so a test server keeps it


def clock() -> datetime:
    """The current time, timezone-aware UTC. SALES_NOW or CLOCK["now"] pin it (tests, evals, demos)."""
    pinned = CLOCK.get("now") or os.environ.get("SALES_NOW")
    if pinned:
        t = datetime.fromisoformat(pinned)
        return (t if t.tzinfo else t.replace(tzinfo=timezone.utc)).astimezone(timezone.utc)
    return datetime.now(timezone.utc)


def now() -> str:
    return clock().isoformat()


def _load_json(*names: str):
    for name in names:
        p = DATA / name
        if p.exists():
            return json.loads(p.read_text())
    raise FileNotFoundError(f"none of {names} in {DATA}")


# SALES_LEADS=personas: the simulated prospects are the lead source (see sim.py).
SOURCE: dict[str, dict] = sim.leads() if sim.ENABLED else {l["lead_id"]: l for l in _load_json("sample_leads.json")}

_brief_file = DATA / "customer_brief.json"
if not _brief_file.exists():  # personas are written for the demo customer; otherwise the TODO example
    _brief_file = DATA / ("customer_brief.demo.json" if sim.ENABLED else "customer_brief.example.json")
BRIEF: dict = json.loads(_brief_file.read_text())

LEADS: dict[str, dict] = {}
INTERACTIONS: list[dict] = []
REPS: dict[str, dict] = _load_json("reps.json", "reps.demo.json")
try:
    CALENDARS_START: dict = _load_json("calendars.json", "calendars.demo.json")
except FileNotFoundError:
    CALENDARS_START = {}
APPROVALS: dict[str, dict] = {}
OUTBOX: list[dict] = []
INBOX: list[dict] = []
QUEUE: list[dict] = []
CALENDARS: dict[str, list[dict]] = {k: list(v) for k, v in CALENDARS_START.items()}
WEBSITES: dict[str, dict] = {}  # domain -> {title, pages: [{path, text}]}: sites import_website can read (sandbox)
PROPOSALS: list[dict] = []

STATE_FILE = os.environ.get("SALES_STATE")
_STATE = {"leads": LEADS, "interactions": INTERACTIONS, "reps": REPS, "approvals": APPROVALS,
          "outbox": OUTBOX, "inbox": INBOX, "queue": QUEUE, "proposals": PROPOSALS, "clock": CLOCK, "calendars": CALENDARS, "websites": WEBSITES, "brief": BRIEF}


def load() -> None:
    """Load the snapshot into the live objects (in place, so every module keeps its reference)."""
    if not STATE_FILE or not Path(STATE_FILE).exists():
        return
    saved = json.loads(Path(STATE_FILE).read_text())
    roster = dict(REPS)  # the team file (data/reps.json): people added to it after the snapshot still join below
    for key, obj in _STATE.items():
        if key in saved and key != "brief":  # the brief is merged below, so a fixture can change part of it
            obj.clear()
            (obj.update if isinstance(obj, dict) else obj.extend)(saved[key])
    # The saved team is the record (traffic lights, lead counts, changes made through the tools); someone new in
    # the team file is added, so adding a salesperson is: add them to the file and redeploy.
    for rid, rep in roster.items():
        REPS.setdefault(rid, rep)
    _upgrade_old_outbox()
    # Test fixtures (evals/fleet) can also set the lead source and change the brief. Neither is saved back.
    if "source" in saved:
        SOURCE.clear()
        SOURCE.update(saved["source"])
    for k, v in (saved.get("brief") or {}).items():
        BRIEF[k] = {**BRIEF[k], **v} if isinstance(v, dict) and isinstance(BRIEF.get(k), dict) else v


def _upgrade_old_outbox() -> None:
    """Snapshots from before message records kept {to, draft_subject, draft_body, sent_at, reply} per sent email.
    Turn each into a message in the outbox, and its reply into a message in the inbox."""
    for i, m in enumerate(OUTBOX):
        if "message_id" in m:
            continue
        lid, reply = m["lead_id"], m.pop("reply", None)
        new = {"message_id": f"{lid}-out-old{i}", "thread_id": f"T-{lid}", "lead_id": lid, "direction": "out",
               "from": "", "to": [m["to"]] if isinstance(m.get("to"), str) else list(m.get("to") or []), "cc": [],
               "subject": m.get("draft_subject", ""), "body": m.get("draft_body", ""), "in_reply_to": None,
               "attachments": [], "status": "sent", "scheduled_for": None, "sent_at": m.get("sent_at"), "asked": True}
        if reply:
            email = (new["to"] or [""])[0]
            INBOX.append({"message_id": f"{lid}-in-old{i}", "thread_id": new["thread_id"], "lead_id": lid,
                          "direction": "in", "from": email, "to": [], "cc": [], "subject": "Re: " + new["subject"],
                          "body": reply.get("body", ""), "received_at": m.get("sent_at"), "in_reply_to": new["message_id"],
                          "attachments": [], "handled": bool(m.get("handled")), "from_lead": True})
        OUTBOX[i] = new


def save() -> None:
    """Write the snapshot atomically (temp file, then rename), so a crash never leaves half a file."""
    if not STATE_FILE:
        return
    path = Path(STATE_FILE)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".state-", suffix=".json")
    with os.fdopen(fd, "w") as f:
        json.dump(_STATE, f, ensure_ascii=False, indent=1, default=str)
    os.replace(tmp, path)


def set_stage(lead: dict, stage: str, at: str | None = None) -> None:
    """Move a lead to a stage and remember when it first got there (at: when it happened, if not now)."""
    lead["stage"] = stage
    lead.pop("needs_person", None)  # the lead moved on, so whatever a person had to decide is settled
    lead.setdefault("stage_times", {}).setdefault(stage, at or now())
    lead["updated_at"] = now()


def ask_person(lead: dict, reason: str) -> None:
    """Park a lead for a person's decision. due_follow_ups lists it (kind needs_person) until the lead moves on."""
    lead["needs_person"] = {"reason": reason, "since": now()}


def log_event(lead_id: str, stage: str, outcome: str, message: str = "", channel: str = "internal",
              loss_reason: str | None = None, **extra) -> dict:
    """Append one row to the event log. Tools call this for facts; agents call log_interaction for decisions.

    trace_id is the LangSmith trace of the tool call that wrote the row (None when tracing is off). A row that
    records an outcome is also posted as feedback on the lead's earlier traces (tracing.on_event).
    """
    entry = {"timestamp": now(), "lead_id": lead_id, "stage": stage, "channel": channel, "message": message,
             "outcome": outcome, "loss_reason": loss_reason, "prompt_version": extra.pop("prompt_version", None),
             "variant": extra.pop("variant", None), "trace_id": tracing.current_trace_id(),
             "by": extra.pop("by", "tool"), **extra}
    INTERACTIONS.append(entry)
    if lead_id in LEADS:
        LEADS[lead_id]["updated_at"] = entry["timestamp"]
    tracing.on_event(entry, INTERACTIONS)
    return entry


load()
