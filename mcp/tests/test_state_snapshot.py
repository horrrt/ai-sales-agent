"""The SALES_STATE snapshot is the deployed server's record (a JSON file on a Cloud Storage mount):
a restart must bring back the leads, keep the team as the tools left it, and still add new people from the team file."""
import json
import os
import subprocess
import sys
from pathlib import Path

MCP = Path(__file__).resolve().parents[1]


def start_server_process(state: Path, code: str) -> dict:
    """Import the store in a fresh process (as a restarted server would) and return what `code` prints as JSON."""
    env = {**os.environ, "SALES_STATE": str(state)}
    env.pop("SALES_NOW", None)
    r = subprocess.run([sys.executable, "-c", "import json\nfrom sales_tools import store\n" + code],
                       cwd=MCP, env=env, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout.strip().splitlines()[-1])


def test_a_restart_brings_back_leads_and_the_team(tmp_path):
    state = tmp_path / "state" / "state.json"
    start_server_process(state, """
store.LEADS["L-001"] = {"lead_id": "L-001", "company": {"name": "Acme"}, "stage": "drafted"}
first = next(iter(store.REPS))
store.REPS[first]["status"] = "red"
del store.REPS[sorted(store.REPS)[-1]]  # as if this person joined the team file after the snapshot was taken
store.save()
print(json.dumps({}))
""")
    assert state.exists()
    after = start_server_process(state, """
print(json.dumps({"leads": list(store.LEADS), "reps": store.REPS}))
""")
    assert after["leads"] == ["L-001"]
    team_file = json.loads((MCP.parent / "data" / "reps.demo.json").read_text())
    first, newest = next(iter(team_file)), sorted(team_file)[-1]
    assert after["reps"][first]["status"] == "red"  # the saved team wins
    assert newest in after["reps"]  # someone only in the team file still joins


def test_without_sales_state_nothing_is_written(tmp_path):
    out = start_server_process(tmp_path / "unused.json", "store.STATE_FILE = None\nstore.save()\nprint(json.dumps({}))")
    assert out == {} and not (tmp_path / "unused.json").exists()
