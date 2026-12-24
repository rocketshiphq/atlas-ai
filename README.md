# Atlas


A self-hosted Meta ads launch console. Atlas turns a batch of approved creative into Meta ads in one pass. It
uses a template ad you already run for the Page, copy, link, call to action and placements.

- **Pick the destination.** Choose an ad account, Page, campaign, ad set and template ad. Atlas can also
  create a campaign or ad set from a template.
- **Add creative.** Upload images and videos, or import them from Google Drive. Atlas matches files named for
  a placement (`_916`, `_1x1`, `_reel`, `_story` and so on) into one ad with placement-specific assets.
- **Review, then launch.** A launch review checks the account, Page, template, ad set, copy and URL against
  Meta before anything is created. Ads are created only when you press launch.
- **Keep a record.** Launch history stores what was created, with links back to Ads Manager.
- **Work as a team.** Workspaces with owner, admin, operator and viewer roles.

It is a FastAPI app with a plain JavaScript front end, the Meta Marketing API, and Firestore for sessions,
workspaces and launch history. The open-source edition has no billing: every workspace you create has full
access.

## Meta platform terms

**You run Atlas with your own Meta app, and you are responsible for complying with Meta's terms.** That
includes the [Meta Platform Terms](https://developers.facebook.com/terms/), the
[Developer Policies](https://developers.facebook.com/devpolicy/) and the
[Advertising Standards](https://transparency.meta.com/policies/ad-standards/).

- Atlas acts only on accounts, Pages and ad sets that the signed-in person can already manage. It asks for
  `ads_management`, `pages_read_engagement` and `pages_show_list`.
- While your Meta app is in development mode, only people with a role on the app can sign in. Other people
  can use it only after Meta approves those permissions in App Review.
- Atlas spaces out ad creation, limits parallel uploads (`MAX_CONCURRENT_UPLOADS`, default 3) and backs off
  when Meta reports a rate limit. It does not try to get around Meta's limits.
- Every ad still goes through Meta's normal ad review.

Atlas is not affiliated with or endorsed by Meta or Google.

## Configure your organization

Deployment-specific values live in one file. Atlas reads `ATLAS_ORGANIZATION_FILE`, else `organization.json`
at the repository root. Without a file, every value below is neutral.

```sh
cp organization.example.json organization.json   # then edit it
scripts/organization.py check
```

| Key | Used for |
| --- | --- |
| `organizationName` | Page titles ("Atlas by Example Co") and the default workspace name |
| `supportEmail` | The "Need help?" link and the privacy page |
| `metaAppReviewed` | `true` only after Meta has approved your app's permissions; adds "Meta app reviewed" to the sign-in page |
| `publicAppOrigin` | The production CORS origin when `CORS_ALLOWED_ORIGINS` is not set |
| `metaSystemUserWorkspaceIds` | Workspaces allowed to use the Meta system-user token (see below) |
| `gcp.project`, `gcp.region`, `gcp.service` | `scripts/deploy_production.sh` |
| `gcp.metaSystemUserSecret` | The Secret Manager secret `scripts/check_meta_system_user.py` reads |

Secrets never go in this file. They are environment variables (next section).

## Set up the Meta and Google apps

1. **Meta.** Create a Business app at [developers.facebook.com](https://developers.facebook.com/apps/) and add
   Facebook Login and the Marketing API. Add `https://<your host>/api/meta/callback` (or
   `http://localhost:5003/api/meta/callback`) as a valid OAuth redirect URI.
2. **Google Drive (optional).** Create an OAuth client (web application) and an API key in Google Cloud, enable
   the Drive and Picker APIs, and add `https://<your host>/api/google/callback` as a redirect URI.

## Run locally

Python 3.11 or later.

```sh
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt pytest
cp .env.example .env                              # then edit it (below)
python app_simple.py                              # http://localhost:5003
```

For local development set at least:

```sh
ENVIRONMENT=development
ATLAS_ACCESS_MODE=open          # one workspace from the ATLAS_WORKSPACE_* variables, no Firestore needed
FACEBOOK_APP_ID=...
FACEBOOK_APP_SECRET=...
FACEBOOK_REDIRECT_URI=http://localhost:5003/api/meta/callback
# optional: GOOGLE_CLIENT_ID, GOOGLE_CLIENT_SECRET, GOOGLE_REDIRECT_URI, GOOGLE_API_KEY
```

Remove the sample `DATABASE_URL`, `REDIS_URL` and Firestore lines from your copy if you are not using them.
Locally, sessions are kept in a file when `SESSION_BACKEND` is unset.

Tests:

```sh
python -m pytest tests scripts/tests
```

## Deploy

Atlas runs as one container (`Dockerfile`, served by Hypercorn) and stores state in Firestore. The included
script deploys to Cloud Run with no traffic, smoke-tests the new revision, and moves traffic only with
`--promote`:

```sh
scripts/deploy_production.sh            # project, region, service and URL come from organization.json
scripts/deploy_production.sh --promote
```

Run the service with HTTP/2 enabled (`gcloud run services update <service> --use-http2`). Without it, Cloud
Run rejects uploads over 32 MB.

Set these on the service. Keep secrets in Secret Manager.

| Variable | Notes |
| --- | --- |
| `ENVIRONMENT=production` | Turns on the production checks (also implied on Cloud Run) |
| `SECRET_KEY` | Required. Signs session cookies |
| `TOKEN_ENCRYPTION_KEY` | Encrypts Meta and Google tokens at rest (falls back to `SECRET_KEY`) |
| `SESSION_BACKEND=firestore`, `SESSION_ENCRYPTION_KEYS`, `SESSION_ENCRYPTION_ACTIVE_KEY_ID` | Shared, encrypted sessions. See `.env.example` |
| `COMMERCIAL_BACKEND=firestore`, `LAUNCH_HISTORY_BACKEND=firestore`, `GOOGLE_CLOUD_PROJECT` | Workspaces and launch history |
| `FACEBOOK_APP_ID`, `FACEBOOK_APP_SECRET`, `FACEBOOK_REDIRECT_URI` | Your Meta app |
| `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET`, `GOOGLE_REDIRECT_URI`, `GOOGLE_API_KEY` | Google Drive import (optional) |
| `PUBLIC_APP_ORIGIN` or `CORS_ALLOWED_ORIGINS` | Your public URL (defaults to `publicAppOrigin`) |

Firestore is used only from the server. `firestore.rules` denies all browser access.

### Switch new Google Drive connections to a team OAuth client

1. Keep `GOOGLE_CLIENT_ID` and `GOOGLE_CLIENT_SECRET` pointing to the original client. Older sessions have no client ID and rely on this pair. Register the exact existing `GOOGLE_REDIRECT_URI` with the new web OAuth client and enable Drive access for the same scope.
2. Configure `GOOGLE_TEAM_CLIENT_ID=<team-web-client-id>` and `GOOGLE_TEAM_CLIENT_SECRET=<team-secret-reference>` on every serving instance. Use your deployment’s secret binding for the secret. Roll out the client-aware code everywhere with `GOOGLE_NEW_CONNECTION_CLIENT=legacy` (the default).
3. Set `GOOGLE_NEW_CONNECTION_CLIENT=team` for new consent requests. Check a fresh Drive connection, an existing connection and a token refresh for each client. Authorizations already in progress finish with the client that started them.
4. To roll back new connections, set `GOOGLE_NEW_CONNECTION_CLIENT=legacy` everywhere. Keep both credential pairs and the client-aware release serving until outstanding authorizations and sessions for the retired client have expired or users have reconnected. A token issued by one client cannot be transferred by changing the selector.

### Give people access

In production, people need a workspace. Create one and a single-use owner invitation:

```sh
GOOGLE_CLOUD_PROJECT=<project> \
  python scripts/provision_workspace.py --workspace-id acme --name "Acme" --claim-base-url https://<your host>/claim
```

Send the printed `claim_url` to the owner. They open it, sign in with Meta, and can then add members by Meta
user ID in Settings.

For a single team, `COMMERCIAL_PUBLIC_ACCESS_ENABLED=true` skips workspace provisioning instead. Everyone who
can sign in to your Meta app becomes an operator in the `ATLAS_WORKSPACE_*` workspace. Use it only while your
app is in development mode, or if you are content for any Meta user to sign in.

### Optional: a Meta system user

By default Atlas creates ads with the signed-in person's token. To use a business-owned system-user token
instead, put it in `META_SYSTEM_USER_TOKEN` and list the workspaces that may use it in
`metaSystemUserWorkspaceIds`. Atlas falls back to the person's token for accounts or Pages that are not assigned
to the system user. `scripts/check_meta_system_user.py` lists what the token can reach without printing it.

## Project layout

| Path | What |
| --- | --- |
| `app_simple.py` | The FastAPI app: upload and launch endpoints, pages, middleware |
| `routes/` | Meta sign-in, accounts, ads, Google Drive, workspaces and launch history APIs |
| `facebook_service.py`, `exact_clone.py`, `preflight.py` | Meta Marketing API calls, ad copying, launch checks |
| `persistence/` | Firestore sessions, workspaces and launch history |
| `commercial_access.py`, `commercial_route_policy.py` | Workspace roles and the per-route access policy |
| `static/`, `templates/` | The browser app |
| `organization.py`, `organization.example.json` | Organization configuration |
| `scripts/` | Deploy, workspace provisioning and configuration tools |

## Licence

MIT. See [LICENSE](LICENSE) and [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).


### Regenerate Tailwind CSS

The checked-in `static/tailwind.css` is served directly. Production needs no Node.js.
After changing utility classes in the templates, Python-rendered pages, or UI scripts, run
from the repository root:

```sh
npm ci --prefix scripts/tailwind
./scripts/tailwind/node_modules/.bin/tailwindcss -c scripts/tailwind/tailwind.config.cjs -i scripts/tailwind/input.css -o static/tailwind.css --minify
```

Commit the regenerated stylesheet with the source changes. Update the stylesheet version
query in `templates/index.html` and `app_simple.py` when the generated CSS changes.
