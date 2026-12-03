#!/usr/bin/env bash
# Deploy the sandbox MCP tool server to Google Cloud Run and print its /mcp URL.
#   scripts/deploy_mcp.sh [gcp-project] [region]
# Cloud Run builds the Dockerfile at the repo root. One instance max: there is one store, and a second
# instance would see different leads (and both would write the same snapshot).
#
# The record: if the Cloud Storage bucket STATE_BUCKET (default <project>-sales-state) exists, it is mounted
# at /state and the server keeps its snapshot in /state/state.json (SALES_STATE), so leads, the event log,
# approvals and the team survive restarts. Without the bucket the server runs in memory and resets on restart.
# One-time setup of the bucket (a person runs it; it changes permissions):
#   gcloud storage buckets create gs://<project>-sales-state --location europe-north1 --uniform-bucket-level-access
#   gcloud storage buckets add-iam-policy-binding gs://<project>-sales-state \
#     --member serviceAccount:<project-number>-compute@developer.gserviceaccount.com --role roles/storage.objectUser
#
# The non-empty variables in .env (LangSmith, Anthropic, OpenMail, ...) go to the service through a
# temporary YAML file that is deleted afterwards, so no key is printed or committed.
set -euo pipefail
# Git Bash on Windows rewrites "volume=state,mount-path=/state" into a C:/Program Files/Git/... path. Exclude
# only arguments starting with volume= (turning conversion off everywhere breaks gcloud's own wrapper).
export MSYS2_ARG_CONV_EXCL='volume='
cd "$(dirname "$0")/.."
PROJECT="${1:-$(gcloud config get-value project 2>/dev/null)}"
REGION="${2:-europe-north1}"
SERVICE=sales-tools
BUCKET="${STATE_BUCKET:-$PROJECT-sales-state}"

STATE_PATH=""
VOLUME_ARGS=(--clear-volumes --clear-volume-mounts)
if gcloud storage buckets describe "gs://$BUCKET" --project "$PROJECT" --format 'value(name)' >/dev/null 2>&1; then
  STATE_PATH=/state/state.json
  VOLUME_ARGS+=(--execution-environment gen2
    --add-volume "name=state,type=cloud-storage,bucket=$BUCKET"
    --add-volume-mount "volume=state,mount-path=/state")
  echo "record: gs://$BUCKET mounted at /state (SALES_STATE=$STATE_PATH)"
else
  echo "warning: no bucket gs://$BUCKET, so the server runs in memory and loses its leads on restart (see the top of this script)"
fi

ENV_FILE="$(mktemp)"
trap 'rm -f "$ENV_FILE"' EXIT
python3 - "$ENV_FILE" "${STATE_PATH:+yes}" <<'EOF_PY'
import json, os, sys
out, mounted = sys.argv[1:]  # the path is written here, not passed in: Git Bash would rewrite /state
pairs = {}
if os.path.exists(".env"):
    for line in open(".env", encoding="utf-8"):
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = (s.strip() for s in line.split("=", 1))
        v = v.strip('"').strip("'")
        if v and k not in ("HOST", "PORT", "SALES_STATE"):
            pairs[k] = v
print(f"passing {len(pairs)} variables from .env: {', '.join(pairs) or 'none'}")
if mounted:
    pairs["SALES_STATE"] = "/state/state.json"
with open(out, "w", encoding="utf-8") as f:
    for k, v in pairs.items():
        f.write(f"{k}: {json.dumps(v)}\n")
EOF_PY

gcloud services enable run.googleapis.com cloudbuild.googleapis.com artifactregistry.googleapis.com --project "$PROJECT"
gcloud run deploy "$SERVICE" --source . --project "$PROJECT" --region "$REGION" \
  --allow-unauthenticated --min-instances 0 --max-instances 1 --memory 512Mi --quiet \
  --env-vars-file "$ENV_FILE" "${VOLUME_ARGS[@]}"
URL="$(gcloud run services describe "$SERVICE" --project "$PROJECT" --region "$REGION" --format 'value(status.url)')/mcp"
echo "MCP server: $URL"
echo "Next: scripts/set_mcp_url.sh $URL (only if the URL changed; it doesn't on a redeploy)"
