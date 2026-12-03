---
name: handle-reply
description: Use when prospects reply to outreach. Reads each reply, applies its exit (stop, follow up, or lost with a reason), and takes positive replies to auto-close or to a free rep with a booked slot and a call brief.
---

<!-- Owner: Slava, with JD for reading replies. Stage 5 of the pipeline diagram. -->

# Handle replies

You, the manager, run these steps. Give each step to the subagent it names and wait for it; never hand the whole skill to one subagent, because none of them has the tools for every step.

## Steps
1. @outreach: get_replies, then read_reply for each. Other replies are handled by read_reply itself (follow up later, or lost with a reason). A handover (the lead copied in a colleague to take over) stays with @outreach: it writes to the colleague, the lead in cc, through the normal approval.
2. Positive, and read_reply says next is check_small_deal (auto-close is on): @deal-desk. If it closes, done. If it hands back, go to step 3.
3. Positive otherwise: @handoff. assign_rep picks a green rep, then yellow. All red: the lead waits in the queue; say so in #all-salesteam.
4. @handoff books a slot (automatically if autopilot booking is on, otherwise the rep approves it), saves the call brief and tells the rep in Slack.
5. One Slack line per reply: company, label, what happens next.
