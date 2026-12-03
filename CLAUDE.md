# CLAUDE.md

Context for Claude Code (and people) working in this repo. The README covers setup; this file covers what the
running system looks like and the mistakes that cost us time.

## What runs where

- **Agent**: a LangSmith Fleet agent ("Sales Assistant"): a manager plus 8 subagents. Source of truth is `fleet/`
  (`AGENTS.md`, `tools.json`, `subagents/`, `skills/`). Fleet is a deployment of git, not the other way round.
- **Slack**: channel `#all-salesteam`. People mention `@LangSmith Fleet` (Fleet's shared bot); the agent has no Slack
  user of its own. The sender's Slack member ID decides who is asking. Fleet's own chat has no sender, so the agent
  refuses actions there that need a role; test in Slack.
- **Tool server**: our MCP server (`mcp/sales_tools`) on Google Cloud Run, project `ai-sales-agent-dtu-2026`, region
  `europe-north1`, URL `https://sales-tools-250515337499.europe-north1.run.app/mcp`. Registered in Fleet as the custom
  MCP named exactly `sales_tools`. 66 tools.
- **Record**: the server keeps all state (leads, event log, mail, approvals, team, calendars, brief) in
  `gs://ai-sales-agent-dtu-2026-sales-state/state.json`, written after every tool call and loaded on startup. One
  JSON file today; a real database is the target (`docs/fleet-prompts-v2.md` §2). Every tool call is also traced in
  LangSmith (project from `LANGSMITH_PROJECT`), with outcomes posted back as feedback per lead.
- **Leads**: the deployed server runs `SALES_LEADS=personas`: 12 simulated Nordic prospects in `simulator/personas/`
  with pre-written research, homepage screenshot fixtures, and LLM replies. Web research and lead sourcing are stubs.
  All addresses are `.sandbox.test`; no real email can be sent.
- **Team**: the deployed roster is `data/reps.deploy.json` (demo people plus our real Slack salespeople rep-4..6).
  Tests and evals use `data/reps.demo.json`. Don't mix them.
- **Customer**: the deployed brief is the fictional demo customer Kvitto (`data/customer_brief.demo.json`).

## Access to the tool server (read this first)

- **The server is closed right now** (since 3 Dec 2026): Cloud Run ingress is `internal`, so every request from the
  internet, Fleet included, gets a 404 and the agent can't reach its tools. Nothing is deleted. Reopen it with
  `gcloud run services update sales-tools --region europe-north1 --ingress all`, and close it again with
  `--ingress internal`.
- **Without `SALES_MCP_TOKEN` the server has no password**, and its URL is in this public repo. Anyone could change
  the record or run tools that spend the Anthropic key. To lock it properly: put `SALES_MCP_TOKEN=<token>` in `.env`,
  add the static header `Authorization: Bearer <token>` to the `sales_tools` connection in Fleet (edit it; deleting
  the connection may strip the tools from the agent), then redeploy. Header first, token second, or Fleet is locked out.

## Who needs what

| To | You need |
|---|---|
| Read the code, ask Claude about it, run the tests | Nothing beyond this repo and your own Claude account |
| Run the server locally | Python and uv. For traces and the Claude yes/no checks, your own `.env` with `LANGSMITH_API_KEY` and `ANTHROPIC_API_KEY` (without them, those checks have no answer and route to a person) |
| Use the agent | A seat in the team's LangSmith Fleet workspace, the `#all-salesteam` Slack channel, and your Slack member ID in `data/reps.deploy.json` |
| Reopen or close the server | A Google account added to the Google Cloud project `ai-sales-agent-dtu-2026` with **Cloud Run Developer** (`roles/run.developer`), and the Google Cloud CLI (`gcloud auth login`) |
| Redeploy (`scripts/deploy_mcp.sh`) | The same account with **Editor** on the project (simplest; deploying needs Cloud Run, Cloud Build, Artifact Registry and the state bucket), plus the project's `.env` keys from whoever holds them, shared privately |
| Read the record or the logs | **Storage Object Viewer** on the bucket `ai-sales-agent-dtu-2026-sales-state`, and **Logs Viewer** on the project |

A project owner adds people in the Google Cloud Console under IAM & Admin, then IAM, then Grant access. Any Google
account works, inside DTU or not. Nobody else needs a billing account; the project's billing covers it.

## Rules that cost us time to learn

- **Never point `fleet/` at a temporary tunnel.** Fleet ties every tool and approval key to the server URL; a new
  URL means building a new Fleet agent by hand. The Cloud Run URL above is fixed across redeploys.
- **Avoid re-importing the Fleet zip.** Each import creates a new agent (skills and schedules re-attached by hand).
  Change prompts by pasting the changed files into the existing agent, and add new tools to a subagent in Fleet's UI.
  Keep `fleet/` in git identical to what is in Fleet; `scripts/check_fleet_export.sh <export.zip>` compares them.
- **The manager routes, subagents act.** The manager runs each skill step by step and gives each step to the
  subagent that owns it. Handing a whole skill to one subagent fails, because no subagent has another stage's tools.
- **Server-side changes need only a redeploy**, not a Fleet change: `bash scripts/deploy_mcp.sh` (needs gcloud
  logged in to the project). It passes the non-empty `.env` variables and mounts the state bucket.
- **Adding a salesperson**: add them to `data/reps.deploy.json` with their Slack member ID, then redeploy. The saved
  team in `state.json` wins for existing people; new people from the file are added.
- **Start the sandbox over**: `gcloud storage rm gs://ai-sales-agent-dtu-2026-sales-state/state.json`, then redeploy.

## Windows (Git Bash) pitfalls

- Shell scripts must have LF line endings (`.gitattributes` enforces it). CRLF gives `set: pipefail: invalid option`.
- Git Bash rewrites arguments like `/state` into `C:/Program Files/Git/state`. `deploy_mcp.sh` works around it; keep
  that in mind for any new gcloud flag that contains an absolute path.
- Use Windows Python or MSYS `python3` for `scripts/package_fleet.py`; both now produce forward-slash zip paths.

## Approvals and autopilot

- Every email, booking, quote, contract, outcome, payment, rule change and brief/team change asks a person. The tools
  enforce it (`mcp/sales_tools/access.py`), not just the prompts.
- Autopilot (`mcp/sales_tools/tools/autopilot.py`) lets the agent approve emails itself per segment (country and
  industry) once people have decided at least 30 emails there, 90% unedited, with spot checks, a daily cap, a claims
  check and an automatic pause. Booking autopilot is a plain switch. Both are off; an admin turns them on with
  `update_brief autopilot`. Only decisions made by people count towards the track record.

## Working in the code

- Tests: `cd mcp && uv sync && uv run pytest -q` (or `mcp/.venv/Scripts/python.exe -m pytest -q mcp/tests` on Windows).
  Known failure: `test_pipeline_weights_open_deals_and_flags_quiet_ones`.
- Every test must be listed in `docs/use-cases.md` (one-letter-plus-number IDs; `test_use_cases.py` checks it).
- Every server tool must be reachable by some agent in `fleet/**/tools.json` (`test_fleet_tools.py`), and
  `python3 scripts/package_fleet.py --check` must pass before anything goes to Fleet.
- The LLM yes/no checks go through `sales_tools/decide.py`; a `None` answer always routes to a person.
- Secrets live in `.env` (git-ignored; see `.env.example`). Never commit keys. The repo is public.

## Docs worth reading

`docs/architecture.md` (how the pieces fit), `docs/pipeline.md`, `docs/fleet-prompts-v2.md` (system of record and the
learning loop), `docs/access-and-behaviour.md` (who can do what), `docs/use-cases.md`.
