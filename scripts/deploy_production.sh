#!/usr/bin/env bash
# Guarded production deploy for Atlas on Cloud Run.
#
# Guards (the 2026-10-13 incident shipped a feature-branch working tree without
# the latest main fix and with a stale commit label):
#   1. working tree must be clean
#   2. HEAD must equal origin/main (override with --allow-non-main for a hotfix)
#   3. deploy with NO traffic, tagged and labelled with the real commit sha
#   4. smoke-check the tagged revision, the system-user token, and error logs
#   5. shift traffic only with --promote, then verify the canonical host
#
# Usage: scripts/deploy_production.sh [--promote] [--allow-non-main] [--tag-prefix release]
set -euo pipefail

# Project, region, service and public URL come from the organization configuration (README.md).
ORG_GET="$(cd "$(dirname "$0")" && pwd)/organization.py get"
PROJECT="$($ORG_GET gcp.project)"
REGION="$($ORG_GET gcp.region)"
SERVICE="$($ORG_GET gcp.service)"
CANONICAL="$($ORG_GET publicAppOrigin)"
PROMOTE=0
ALLOW_NON_MAIN=0
TAG_PREFIX="release"

while [ $# -gt 0 ]; do
  case "$1" in
    --promote) PROMOTE=1 ;;
    --allow-non-main) ALLOW_NON_MAIN=1 ;;
    --tag-prefix) shift; TAG_PREFIX="$1" ;;
    -h|--help) sed -n '2,13p' "$0"; exit 0 ;;
    *) echo "unknown argument: $1" >&2; exit 2 ;;
  esac
  shift
done

die() { echo "DEPLOY ABORTED: $*" >&2; exit 1; }
describe() { gcloud run services describe "$SERVICE" --region "$REGION" --project "$PROJECT" "$@"; }

cd "$(git rev-parse --show-toplevel)"

# ---- guards -------------------------------------------------------------
[ -z "$(git status --porcelain)" ] || die "working tree is not clean; commit or stash first"
git fetch -q origin
HEAD_SHA="$(git rev-parse HEAD)"
MAIN_SHA="$(git rev-parse origin/main)"
if [ "$HEAD_SHA" != "$MAIN_SHA" ] && [ "$ALLOW_NON_MAIN" -ne 1 ]; then
  die "HEAD ($(git rev-parse --short HEAD)) is not origin/main ($(git rev-parse --short origin/main)). Merge first, or pass --allow-non-main for a deliberate hotfix."
fi
SHA="$(git rev-parse --short HEAD)"
TAG="${TAG_PREFIX}-${SHA}"
PREVIOUS_REV="$(describe --format=json | python3 -c "
import json,sys
for t in json.load(sys.stdin)['status']['traffic']:
    if t.get('percent')==100: print(t['revisionName'])")"
echo "deploying $SHA as tag $TAG (currently serving: ${PREVIOUS_REV:-unknown})"

# ---- deploy with no traffic ---------------------------------------------
gcloud run deploy "$SERVICE" --source . --region "$REGION" --project "$PROJECT" \
  --no-traffic --tag "$TAG" --update-labels "commit-sha=${SHA}" --quiet
REV="$(describe --format='value(status.latestCreatedRevisionName)')"
TAG_URL="$(describe --format=json | python3 -c "
import json,sys
for t in json.load(sys.stdin)['status']['traffic']:
    if t.get('tag')=='$TAG': print(t['url'])")"
[ -n "$TAG_URL" ] || die "could not find the tagged URL for $TAG"
echo "revision $REV ready at $TAG_URL"

# ---- smoke checks on the candidate ---------------------------------------
for path in /login /api/meta/status; do
  code="$(curl -sS -o /dev/null -w '%{http_code}' "${TAG_URL}${path}")"
  [ "$code" = "200" ] || die "candidate ${path} returned ${code}"
  echo "ok  ${path} -> ${code}"
done

if gcloud run revisions describe "$REV" --region "$REGION" --project "$PROJECT" --format=json \
   | python3 -c "import json,sys; env=json.load(sys.stdin)['spec']['containers'][0]['env']; sys.exit(0 if any(e['name']=='META_SYSTEM_USER_TOKEN' and 'valueFrom' in e for e in env) else 1)"; then
  echo "ok  META_SYSTEM_USER_TOKEN is bound from Secret Manager"
  python3 scripts/check_meta_system_user.py --project "$PROJECT" || die "system-user token check failed"
else
  echo "WARN: META_SYSTEM_USER_TOKEN is not bound on $REV; uploads will use operator logins only"
fi

echo "waiting 20s for startup logs..."
sleep 20
ERRORS="$(gcloud logging read "resource.type=\"cloud_run_revision\" AND resource.labels.revision_name=\"${REV}\" AND severity>=ERROR" \
  --project "$PROJECT" --limit 5 --format='value(timestamp,textPayload,httpRequest.status)' 2>/dev/null || true)"
[ -z "$ERRORS" ] || die "candidate revision already has ERROR logs:
$ERRORS"
echo "ok  no ERROR logs on $REV"

# ---- promote --------------------------------------------------------------
if [ "$PROMOTE" -ne 1 ]; then
  echo
  echo "Candidate verified and serving 0% traffic. Promote with:"
  echo "  gcloud run services update-traffic $SERVICE --region $REGION --project $PROJECT --to-revisions ${REV}=100"
  exit 0
fi

gcloud run services update-traffic "$SERVICE" --region "$REGION" --project "$PROJECT" \
  --to-revisions "${REV}=100" --quiet >/dev/null
for path in /login /api/meta/status; do
  code="$(curl -sS -o /dev/null -w '%{http_code}' "${CANONICAL}${path}")"
  [ "$code" = "200" ] || die "canonical ${path} returned ${code} after promotion; roll back with: gcloud run services update-traffic $SERVICE --region $REGION --project $PROJECT --to-revisions ${PREVIOUS_REV}=100"
done
echo "PROMOTED $REV ($SHA) to 100% on $CANONICAL"
echo "rollback: gcloud run services update-traffic $SERVICE --region $REGION --project $PROJECT --to-revisions ${PREVIOUS_REV}=100"
