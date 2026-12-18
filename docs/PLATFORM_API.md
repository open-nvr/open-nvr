# The operator API — provisioning OpenNVR from code

Everything the web UI does goes through `/api/v1/*`, so everything the
UI does can be scripted: creating users and roles, adding cameras,
assigning skills, granting per-camera access, installing and licensing
apps. This page is the map. The full, always-current reference is the
generated Swagger UI at **`/docs`** on any running stack (`/redoc` for
the reading version, `/openapi.json` for tooling). Every other surface
is specified too — see [API_STANDARDS.md](API_STANDARDS.md).

Two other doors exist and are *not* this page:

* **Apps** talk to core with their own key through the SDK's
  `OpenNVR()` client — [APP_PLATFORM.md](APP_PLATFORM.md). They do not
  hold user credentials.
* **The OpenNVR Agent** (camera-agent) and adapters use the internal
  key on `/internal/*` — [TWO_DOORS.md](TWO_DOORS.md).

## 1. Authenticating

| Step | Route | Notes |
|---|---|---|
| Is this a fresh install? | `POST /auth/check-setup` | Returns `needs_setup`, `registration_open` |
| First administrator | `POST /auth/first-time-setup`, then `POST /auth/first-time-setup/verify` | One-shot, needs the setup token printed by `init_db`. Step 1 sets the password and returns the TOTP secret plus a `setup_session`; step 2 takes that session and a code from the secret, confirms the authenticator, returns the recovery codes and signs the operator in. Until step 2 the account signs in with its password alone and lands on the MFA enrolment wall |
| Log in | `POST /auth/login` (form) / `POST /auth/login-json` | Returns access + refresh JWTs; MFA-enrolled users pass the TOTP too |
| Refresh / log out | `POST /auth/refresh`, `POST /auth/logout` | A refresh keeps the sign-in's session; logging out ends that session (its access and refresh tokens and its event sockets). `{"everywhere": true}` ends every session of the account. API tokens are not sessions and keep working. |
| One sign-in per person | `GET`/`PUT /auth-settings/single-session` (superuser), `POST /auth/session-takeover` | Policy `{"mode": "off" \| "newest_wins" \| "ask", "role_ids": []}` (empty list = everyone). `newest_wins`: a sign-in ends the person's other open sessions, whose next call gets 401 with `X-Session-Ended: replaced`. `ask`: the sign-in (password, MFA or SSO) answers 409 `{"error": "session_conflict", "sessions": [{device, ip, method, started_at, last_seen_at}], "takeover_token"}`; posting `{"takeover_token"}` within 3 minutes (once) ends the others and returns the tokens. Sessions idle over 10 minutes do not count |
| Who am I | `GET /auth/me`, `GET /users/me/permissions` | The second one is what the UI uses to hide controls |
| MFA | `POST /auth/mfa/setup`, `/mfa/verify` | `/mfa/setup` only before enrolment (409 after); `/mfa/disable` is retired (410) |
| Your authenticator apps | `GET /auth/mfa/factors`, `POST /auth/mfa/factors/totp`, `POST /auth/mfa/factors/{id}/confirm`, `PATCH`/`DELETE /auth/mfa/factors/{id}` | Several apps per account. Once you have a working one, adding, renaming, turning off or removing needs `current_password` in the body and a code in `X-MFA-Code`; the last working app can't be removed or turned off |
| Recovery codes | `POST /auth/mfa/recovery-codes`; `/mfa/verify` and the first `/factors/{id}/confirm` return a set | 10 one-time codes, shown once, hashed at rest; a new set replaces the old. A code works as the `code` of `/auth/login-json` and in place of `X-MFA-Code` on `/auth/mfa/*` (used up either way), never for other MFA-gated actions |
| Another user's 2FA (superuser) | `GET /users/{id}/mfa/factors`, `PATCH`/`DELETE /users/{id}/mfa/factors/{fid}`, `POST /users/{id}/mfa/reset` | Your own code in `X-MFA-Code`; not on yourself. Turning off or removing their last working app, or a reset, ends their sessions |

Send `Authorization: Bearer <access token>` on every other call.

Until a local account has a working authenticator app, its session reaches only `/auth/me`, `/auth/logout`, `/auth/mfa/*`, `/users/me` and `/users/me/permissions`; anything else answers 403 `{"error": "mfa_enrollment_required"}`.

`POST /auth/register` — self-registration — is **closed by default**
(403). An operator opens it with the `public_registration_enabled`
setting; self-registered users get the default role and can never be
superusers by that path.

### API tokens are not sign-ins

An API token (`Authorization: Bearer onvr_…`, made under Settings →
API Tokens) reaches **only a fixed list of routes**, whatever scopes it
holds. Every other route answers 403 `This endpoint is not available to
API tokens` before the scopes are looked at. The list is
`TOKEN_ROUTES` in `server/services/api_tokens.py`; the reference shows
it per operation:

* each signed-in operation in `/docs` ends with **API tokens:** allowed
  with a named permission, or not available;
* `/openapi.json` carries the same as `x-api-token`:
  `{"allowed": true, "permission": "cameras.view"}` or
  `{"allowed": false}`.

A scope therefore means less on a token than the same permission on a
person. `cameras.manage` on a token reaches `PUT /cameras/{id}` and may
change only `detection_enabled` (and `is_active` where the site lets
recording be paused). Creating, deleting or re-pointing cameras, and
anything else that handles stream URLs or camera passwords, is not
open to tokens.

To script those, sign in as a user instead: `POST /auth/login-json`
with `{"username", "password", "code"}` returns an access token (30
minutes) and a refresh token (30 days); send the access token as
`Authorization: Bearer …` and renew it with `POST /auth/refresh`
`{"refresh_token": "…"}`. If the device firewall is on, approve the
script's sign-in as a trusted device.

## 2. Users, roles, permissions

### Users — `/users`

| | Route | Who |
|---|---|---|
| Create | `POST /users/` | `users.manage`* |
| List / read | `GET /users/`, `GET /users/{id}` | `users.view`* |
| Update | `PUT /users/{id}` | `users.manage`*; `PUT /users/me` for yourself (a new `password` or `email` needs `current_password` and, with an authenticator, `X-MFA-Code`; the username is changed by an administrator) |
| Deactivate / reactivate | `DELETE /users/{id}`, `POST /users/{id}/activate` | `users.manage`* |
| Delete permanently | `DELETE /users/{id}/permanent` | superuser |
| Two-factor reset, authenticators | `POST /users/{id}/mfa/reset`, `GET`/`PATCH`/`DELETE /users/{id}/mfa/factors…` | `users.manage`* (`GET`: `users.view`*) |
| Permissions, with why | `GET /users/{id}/permissions` — each permission's `effective`, `source` (`superuser`, `override:allow`, `override:deny`, `role:<name>`, `none`) and `override`; `roles` lists every role held | `users.view`* |
| Per-user permissions | `PUT /users/{id}/permission-overrides` — `{"<permission>": "allow" \| "deny" \| "inherit"}`; all entries are checked before any is applied | `users.manage`* |
| Extra roles | `PUT /users/{id}/roles` — `{"extra_role_ids": [...]}`, set exactly | `users.manage`* |
| Delegation switch | `GET`/`PUT /admin/delegation` — `{"enabled": bool}`; `GET` lists `all_access_people` | superuser |

\* A superuser always; anyone else holding the permission only once a
superuser has switched **delegated administration** on
(`PUT /admin/delegation`), which every site starts with off. Before
turning it on, check `all_access_people`: everyone holding a role with
`full_access` becomes a real administrator. A delegated administrator
acts only on people strictly below them — not a superuser, not someone
whose role has `full_access`, not themselves, and not anyone holding a
permission or camera they lack or holding exactly what they hold — and
gives only what they hold: a role whose permissions are all theirs (never
one with `full_access`), an allow override on a permission they hold.
Superuser status and renaming stay with superusers, API tokens cannot
administer users, and every delegated deactivation, reactivation,
password or e-mail change and two-factor action is recorded as a
`delegated_admin_action` system event as well as audited.

A user has one primary role (`role_id`) and may hold extra roles
(`extra_role_ids` / `extra_role_names` on the user). They hold the
permissions of all their roles added together; a per-user allow or deny
then decides over the roles, and a deny beats `full_access`. A role held
by anyone, as primary or extra, cannot be deleted. The dashboard shows
a user's roles as one set: which one is primary only matters to single
sign-on and end dates, and it keeps the primary role while it is still
held. Each user also carries `full_access` (holds every permission: the
users list marks them Administrator), `sso_role_ids` (the roles single
sign-on gave at the last sign-in, which it takes back once the provider's
groups no longer map them) and `role_expires_at` (when the primary role
ends). Changing `role_id` keeps every end date: the new primary role keeps
the one it had as an extra role, and an old primary role with an end
date stays, as an extra role, until then.

`UserCreate` / `UserUpdate` carry `is_superuser`. Minting or promoting
a superuser, or demoting one, requires the **caller's current TOTP
code in the `X-MFA-Code` header** — a superuser sees every camera and
holds every permission, so it is the most privileged write in the API.
The last active superuser cannot be demoted, deactivated or deleted.

```bash
curl -X POST $NVR/api/v1/users/ -H "Authorization: Bearer $TOK" \
     -H "X-MFA-Code: 123456" -H "Content-Type: application/json" \
     -d '{"username":"ops","email":"ops@example.com","password":"…",
          "role_id":2,"is_superuser":false}'
```

### Roles and the permission catalogue — `/roles`, `/permissions`

Roles are named bundles of permissions; `init_db` seeds `admin`,
`operator` and `viewer`. `GET /permissions/` lists the catalogue,
`PUT /permissions/roles/{role_id}` sets a role's bundle, `POST /roles/`
creates a new role (`"copy_from": <role_id>` starts it with that role's
permissions; its cameras are not copied).

The three built-in roles (`key` set in the response) are the same on every
site: renaming one, changing its description or setting its bundle answers
`403`, and it cannot be deleted. Duplicate it with `copy_from` to make a
role you can change. Their cameras (`/camera-groups/access/roles/…`) are still the
site's to give.

Reading roles and the catalogue needs `roles.view` (or `roles.manage`,
`permissions.manage`, `users.manage`); creating, renaming and deleting a
role needs `roles.manage`; setting a role's bundle needs
`permissions.manage`. A superuser always; anyone else only under delegated
administration (above). A role is shared, so a delegated administrator
changes one only when they do not hold it, everyone holding it (as a
primary or extra role) is strictly below them, and its permissions before
and after are all theirs — never `full_access`. A role single sign-on
gives (default role or role map) is renamed or deleted only by a
superuser. Deleting a custom permission row stays superuser-only.

**Camera groups** (`/camera-groups`) are named sets of cameras. The
built-in group **All cameras** (`key: "all"`, `builtin: true`) holds every
camera, including ones added later, and cannot be edited or deleted (400);
it replaced the role "every camera" flags (`PUT /roles/{id}/cameras` and
`all_cameras_*` are gone: the upgrade gave each role the same tiers on All
cameras). `POST /camera-groups/`, `PUT /camera-groups/{id}` (`name`,
`description`, `camera_ids`), `POST /camera-groups/{id}/cameras`
(`camera_ids`, added to what is there) and `DELETE /camera-groups/{id}`.
`GET /camera-groups/names` (`cameras.view`) lists the groups holding any of
the caller's cameras with how many, for the Cameras page filter;
`GET /cameras/?group_id=` lists one group's cameras.

What a role or person is given, each per tier `{"view", "manage", "hear"}`
(hear needs view; all false takes it away), works like a grant on every
camera it covers; what they may do there still comes from permissions:

* `GET|PUT /camera-groups/access/roles/{role_id}`: the role's `groups`
  (`group_id` + tiers) and single `cameras` (`camera_id` + tiers). PUT
  replaces both (audited `role.camera_access`).
* `GET|PUT /camera-groups/access/users/{user_id}`: the person's own
  `groups`; GET adds `from_roles` (what each of their roles gives). PUT
  replaces their groups, keeping the end date of a group that stays
  (audited `user.camera_groups`). A person's single cameras stay
  CameraPermission grants (`/cameras/{id}/permissions`).
* `PUT /camera-groups/{id}/roles/{role_id}` and `/users/{user_id}` set one
  holder on one group.

Writes are superuser only and audited (`camera_group.*`); reading needs
`roles.view`, `users.view` or `cameras.assign`. The access report names
the group or role that gave a camera.

**Time-limited access.** `GET /users/{id}/access-expiry` (`users.view`)
lists what one person was given that can end: `kind` `role` (the primary
role), `override` (key: the permission), `extra_role`, `camera` or
`camera_group` (key: the id), each with `expires_at`. When the primary
role ends, another of the user's roles takes its place (one with no end
date first, else the one ending last); a user with no other role is
deactivated, audited as `user.deactivated`. A superuser's role never
ends. `PUT /users/{id}/access-expiry`
`{"kind", "key", "expires_at"}` sets the end (a future UTC instant) or
clears it (`null`); audited as `user.access_expiry.set`. Ending sooner
needs the right to change the item, ending later or never needs the right
to give it; API tokens are refused. Within 30 s of the date the server
deletes the item and audits `user.access_expired`.

**Two-person approval for footage.** A site policy, off by default:
`PUT /footage-requests/policy` `{"export", "delete"}` (superuser). When a
part is on, `POST /recordings/export/ticket`, `DELETE
/mediamtx/admin/recordings/{camera_id}/{segment}` and `DELETE
/recordings/orphans/{id}` answer **409** with an `X-Footage-Request` header
and record a pending request for exactly what was asked (asking again
reuses it). A holder of `recordings.approve` who is not the requester and
can see the camera calls `POST /footage-requests/{id}/approve` (or
`/deny`, optional `{"note"}`); the requester then repeats the same call
within 30 minutes and it goes through once. Pending requests expire after
24 hours. `GET /footage-requests` (`recordings.view` or
`recordings.approve`) returns the policy, your requests and those waiting
for you. API tokens cannot ask for approval, so they get 403 while the
policy covers the action. Audited as `footage_request.*`.

The catalogue is `resource.action` strings. The ones that gate what a
developer or integrator usually needs:

| Permission | Gates |
|---|---|
| `cameras.view` / `cameras.manage` | Read cameras / create, update, delete cameras and their assignments |
| `cameras.assign` | Giving other users access to the cameras one manages (see *Per-camera access*). Nobody gets it on upgrade except through `full_access` |
| `recordings.view` / `recordings.manage` | Playback / retention and deletion |
| `live.view` | Live streams |
| `live.audio` | Hearing camera audio in the dashboard players, together with the camera grant's `can_hear` (see *Per-camera access*). Given to every role with `live.view` on upgrade |
| `alerts.view` / `alerts.manage` | The inbox / acknowledging and policy |
| `alerts.sound` | Hearing alarm sounds in the dashboard (the alerts show without it); `alarm_sound_enabled` on the users API is a shortcut over it, and apps get it as `alarm_sound` in the user context. Given to every role with `alerts.view` on upgrade |
| `ai.view` / `ai.manage` | Adapters and models / configuring them, granting adapter permissions |
| `byom.manage` | Uploading and managing custom models |
| `apps.install` | One-click install of catalog apps (superuser still enables them) |
| `users.view` / `users.manage`, `roles.view` / `roles.manage`, `permissions.manage` | Identity administration |
| `settings.view` / `settings.manage` | Site settings |
| `audit.view`, `compliance.view` | Read the audit log / compliance reports. `audit.view` also reads the access report: `GET /access-report/cameras/{id}` (who can see, watch, play back, hear or manage a camera, and why) and `GET /access-report/users/{id}` (every permission and camera an account reaches, and why); `?format=csv` exports (audited) |
| `network.*`, `onvif.discover`, `firmware.*`, `integrations.*`, `cloud.*`, `byok.manage` | The corresponding admin pages |

A superuser implicitly holds every permission.

## 3. Cameras — `/cameras`

| | Route | Who |
|---|---|---|
| Create | `POST /cameras/` | `cameras.manage`; the creator gets a view+manage grant on it. Not open to API tokens |
| List / read | `GET /cameras/`, `GET /cameras/{id}` | scoped — see below |
| Update / delete | `PUT /cameras/{id}`, `DELETE /cameras/{id}` | `cameras.manage` + the camera at the manage tier. A token may only `PUT` `detection_enabled` (and `is_active`, see [API tokens](#api-tokens-are-not-sign-ins)) |
| Discover | `GET /cameras/by-ip/{ip}` | signed in |
| Connection and transport | `POST /cameras/{id}/test-connection`, `POST /cameras/{id}/probe-transport`, `PUT /cameras/{id}/transport-security`, `POST /cameras/{id}/provision-mediamtx` | `cameras.manage` + manage tier |
| Media server status | `GET /cameras/{id}/mediamtx-status` | `cameras.view` + view tier |
| Streams | `GET /cameras/{id}/stream/urls`, `GET /cameras/{id}/snapshot` | `live.view` + view tier |
| PTZ | `/cameras/{id}/ptz/*` | `ptz.control` + manage tier |

Each per-camera route checks two layers: the permission for the action,
and the camera at a **tier**. *View*: a `can_view` grant, a role with
every camera to see, or a superuser. *Manage*: a `can_manage` grant, a
role with every camera to manage, or a superuser. *Hear*: sight, then
`can_hear` on the grant or a role with every camera to hear. An
API token reaches only the cameras in its allow-list, within its
owner's. `GET /cameras/{id}/permissions/check?require_manage=` answers
the same question.
| Skills | `GET /cameras/assignable-skills`; `assignments` on create/update | `cameras.manage` |

### Assignments — what a camera *does*

`assignments` is a list of `{"skill": "...", "labels": [...]?}` (max 8,
one per skill). A skill is an open vocabulary
(`license_plate_recognition`, `occupancy_counting`, `loitering`, …).
Assignments are how an operator points an app at a camera: an app's
roster is every camera assigned a skill the app `provides` (or the app
id itself) — [CAMERA_ASSIGNMENTS.md](CAMERA_ASSIGNMENTS.md),
[APP_CREDENTIALS.md](APP_CREDENTIALS.md).

### Per-camera access — who may *see* a camera

Access to a camera comes from a grant, or from a role that holds every
camera (see *Roles*). The camera's `owner_id`
records who added it and gives nothing by itself: adding a camera writes
its creator an ordinary view+manage grant, which an administrator can
lower or revoke like any other. Upgrading converts each existing owner
into that grant (migration `d3e5f7a9b1c2`), so nobody loses access.

| | Route |
|---|---|
| Grant / update | `POST /cameras/{id}/permissions` — `{"user_id", "can_view", "can_manage", "can_hear"}` |
| List grants | `GET /cameras/{id}/permissions` — grant rows only; `is_owner` marks the person who added the camera |
| Revoke | `DELETE /cameras/{id}/permissions/{user_id}` |
| One user's access to every camera | `GET /users/{user_id}/cameras` — per camera: `grant`, `effective` (`view`, `live`, `manage`, `hear` once the user's permissions count too), `editable`, `may_give` |
| Users one may give access to | `GET /users/assignable?q=` — active users, `id` and names only |
| Check | `GET /cameras/{id}/permissions/check` |
| Cameras I may hear | `GET /streams/audio-access` — `{"camera_ids": [...]}` |

Granting, changing, listing and revoking are open to a superuser, the
person who added the camera while they still manage it, or a holder of
`cameras.assign` who manages that camera (has a `can_manage` grant). Nobody turns on a right they lack
on that camera themselves (`can_view` on a camera they cannot see,
`can_hear` on one they cannot hear: 403), and only a superuser changes
their own grants. Keeping or removing a right is never refused.

`can_hear` lets the user hear the camera's audio, if their
role also holds `live.audio`; otherwise the dashboard plays the camera muted
and hides its sound controls. Left out, a new grant gets `true` when the
assigner may hear the camera, and an existing grant keeps its value. Administrators pass the
`can_hear` check on every camera, and an administrator can turn
a camera's audio off for everyone with `audio_enabled` on `PUT /cameras/{id}`.
This is a dashboard setting: the stream URLs still carry the audio track.

The scope this produces is applied
everywhere a camera appears — timeline, recordings, occupancy, alerts,
app config and state — and is forwarded to apps as the signed user
context ([APP_SURFACES.md §5](APP_SURFACES.md)). Superusers see all
cameras; a camera nobody holds a grant on is superuser-only.

## 4. Apps and licences — `/apps`

| | Route | Who |
|---|---|---|
| Catalog (curated index, merged with installed state) | `GET /apps/index` | any user |
| Install / uninstall a listing | `POST /apps/index/{id}/install`, `/uninstall`, `GET …/install-status` | `apps.install` |
| Installed apps | `GET /apps` | any user (scoped) |
| Enable / disable | `POST /apps/{id}/enable`, `/disable` | superuser — enable returns **402** while a licensed app has no valid key |
| Config | `GET/PUT /apps/{id}/config` | read: any user (own cameras only) / write: superuser or camera manager for per-camera keys |
| Live status, UI, actions | `GET /apps/{id}/status`, `GET /apps/{id}/ui`, `POST /apps/{id}/actions/{name}` | user context forwarded |
| Licence key | `PUT /apps/{id}/license`, `POST /apps/{id}/license/verify`, `DELETE /apps/{id}/license` | superuser; the key is stored encrypted and never returned |
| App credential | `POST /apps/{id}/key/rotate`, `DELETE /apps/{id}/key` | superuser |

Apps register *themselves* (`POST /apps/register`) with the SDK — an
operator never calls that. `kind: external` listings in the index are
links, not installs (400 on install).

## 5. Everything else

Recordings (`/recordings`), the timeline (`/events`), occupancy
(`/occupancy`), the alerts inbox (`/alerts-inbox`), AI models and
adapters (`/ai-models`, `/ai-model-management`, `/skills`),
integrations, network and firewall, audit logs (`/audit-logs`),
compliance, cloud — all under `/api/v1`, all in `/docs`, all subject to
the same permission catalogue and camera scope.

## Conventions

* JSON in, JSON out; errors are `{"detail": "..."}` with the HTTP
  status carrying the meaning (401 unauthenticated, 403 forbidden, 404
  not found *or* not visible to you, 402 licence required, 409 conflict).
* IDs are integers for users, roles and cameras; strings for apps and
  adapters.
* Timestamps are RFC 3339 / ISO 8601, UTC.
* Every write is audited (`GET /audit-logs`).
* Breaking changes to operator routes follow the same rule as the app
  contract: announced in `CHANGELOG.md` one minor release ahead
  ([DEVELOPER_PROGRAM.md](DEVELOPER_PROGRAM.md#the-compatibility-promise)).
