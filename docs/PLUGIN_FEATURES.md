# Features provided by a plugin

Some OpenNVR features are provided by a separately installed **plugin**. A plugin runs in its own container and talks to core only over HTTP. Core shows the feature in its UI and keeps the feature's API paths. The plugin does the work.

Remote sites (`/sites`) is the first such feature; Camera push (`/camera-push`) is the second.

This page is for whoever writes or reviews a plugin. Admins only see the result: the feature's page in the UI, and while the plugin is missing or not licensed, a panel that says what it takes.

## How it fits together

```
browser / remote agent ──► core  /api/v1/<feature>/**   (the feature gateway, routers/pro_gateway.py)
                                 │   installed, enabled, licensed?  no ─► 402 {"pro_required": …} (users) · 404 (public clients)
                                 ▼   yes
                           plugin container (address from core's table)
                                 │
                                 └─► core  /api/v1/internal/provider/**   (provider API, routers/provider_api.py)
core camera code (ONVIF, PTZ, drivers) ─► services/camera_http.py ─► plugin /_core/relay/{http,rtsp}
```

### Core's feature table

The table is `services/pro_features.py::FEATURES`. For each feature it names:

- the app id allowed to provide it;
- the fixed address core calls the plugin at (a Docker service name and port);
- the API paths core forwards, each either **for users** (with a permission) or **public** (the plugin authenticates those clients itself);
- request body limits per path.

A plugin cannot add a feature, add or widen a path, or point core at another address. A new feature is a row in this table, in core.

### What "may run" means

A feature may run when the providing app is:

1. installed, registered with `provides: ["feature:<id>"]`, and holding its own app key;
2. licensed and in date, when its manifest says `entitlement: license_key`;
3. enabled.

`GET /api/v1/features` reports each feature's state: `not_installed`, `disabled`, `unlicensed`, `expired` or `ready`. It also reports the plugin's trial terms (`trial` in its manifest) whether this server already used a trial, until when it runs or ran (`trial_until`), and whether it can be resumed (`trial_resumable`). A feature row in core's table may also name a `trial_request_url`: a page where an administrator asks for a longer trial. The UI links to it (https only) with `feature` and `server` (the server ID) in the query; the admin's browser opens it, and core never calls it. While a trial runs, the feature's page shows a strip with the days left, that link and a licence-key box. A licensed app gets the same on its card under Applications: the trial button, the days left and the link, whose page comes from the app's catalog entry (`trial_request_url` in `server/config/apps_index.yml`). An app that is running when its new version starts needing a licence starts its trial by itself on that upgrade, once, and only if it offers one.

## The gateway (`routers/pro_gateway.py`)

The gateway does all of the following before a request reaches a plugin:

- **Path:** decoded once. A path with `..`, a backslash, an encoded slash or dot, a NUL or an empty segment is refused.
- **User paths:**
  - The caller must be a signed-in user with the path's permission.
  - The user's own core token and cookies are **not** forwarded.
  - The plugin gets two things instead:
    - `X-OpenNVR-User`: a signed, 60-second context with the user's id, username, superuser flag and camera scope, for the plugin to read;
    - `X-OpenNVR-User-Grant`: a 5-minute grant signed with a key only core has. The plugin cannot read it or make one; it hands it back unchanged when it acts for that user (see the provider API).
- **Public paths:** the only `Authorization` passed on is a bearer with the plugin's own client prefix in core's table (`site_` for site agents). A user's core token or device token never reaches the plugin.
- **Headers:** anything the client sent under `X-OpenNVR-*`, `X-Real-IP`, `X-Forwarded-*`, `X-Internal-Api-Key` or `X-Device-Token` is dropped. Core sets its own:
  - the real client IP;
  - `X-OpenNVR-Call`, a 60-second token signed for this plugin, with `purpose: gateway`.
- **Path characters:** besides the above, an encoded `#`, `?` or `%` is refused.
- **Bodies:** streamed to the plugin as they arrive, not read whole first, cut off past the path's limit (413) or when they stop arriving for 30 seconds.
- **Concurrency:** public paths and user paths have separate budgets of forwarded requests waiting at once, so a flood of public requests never locks the admins out; one client address holds at most 32 on the public paths. No database session is held while the plugin answers.
- **Answers:** only a short list of the plugin's response headers is passed back (content type, disposition, caching, `Retry-After`, language); never cookies, redirects or CORS headers. Content that a browser could run (HTML, script) is served as `application/octet-stream`, with `nosniff` and a sandboxing Content-Security-Policy.

The device firewall lets a feature's public paths through; the plugin authenticates those clients.

## The provider API (`routers/provider_api.py`)

A plugin calls back into core with **its own app key**. The site key is refused on these routes, so a plugin never needs it. A plugin only ever touches cameras it owns (`managed_by` is its id); another camera is a plain 404.

| Route | What | Acting for a user? |
|---|---|---|
| `GET /cameras` | its cameras | |
| `POST /cameras` | a publisher camera it feeds, created like any camera (only while the feature may run) | yes |
| `PATCH /cameras/{id}` | name, label, credentials, sub stream, control route (only while the feature may run) | yes |
| `DELETE /cameras/{id}` | deleted exactly as an admin deletes one (bin, recordings kept) | yes |
| `POST /cameras/{id}/release` | hand it back: no longer the plugin's, recordings kept | yes |
| `POST /cameras/{id}/publish-token` | a 5-minute token for its paths (refused while the feature may not run) | |
| `POST /cameras/{id}/kick` | end its running sessions | |
| `POST /probe` | core probes devices the plugin found (ONVIF, then RTSP), through the plugin | yes |
| `POST /system-events` | raise or clear one of its own alerts, always `<plugin>:<key>` | |
| `POST /audit` | an audit row, always `<plugin>.<action>`, as the user when a grant is given | optional |

"Acting for a user" means the request carries the `X-OpenNVR-User-Grant` the gateway gave the plugin with that user's request. Core checks four things:

- it minted the grant for this plugin (the plugin cannot sign one: the key is core's own);
- it is still fresh;
- the user may manage cameras;
- for one camera, that the camera is within the user's own camera scope.

Core then audits the action as that user, via the plugin. The plugin's id is always written last into an audit row's details and an alert's data, so the plugin cannot pass itself off as another.

## Cameras a plugin provides

A plugin's camera is an ordinary publisher camera with five extra columns:

| Column | Meaning |
|---|---|
| `managed_by` | the plugin's id |
| `external_ref` | the plugin's own reference |
| `external_label` | where the camera is, for lists |
| `control_via_provider` | core's camera requests go through the plugin |
| `publisher_substream` | the publisher also feeds `<path>-sub` |

Only the provider API sets these columns.

When an administrator deletes one of the plugin's cameras on the Cameras page, core tells the plugin: `POST <plugin>/_core/events` with `{"event": "camera.deleted", "data": {"camera_id": …, "external_ref": …}}` and a call token for `purpose: events`. It is best-effort, so the plugin also compares its cameras with `GET /cameras` now and then and drops any core no longer lists. A plugin ignores events it does not know.

How core reaches such a camera:

- With `control_via_provider` set, core's camera code (ONVIF, PTZ, vendor drivers, RTSP DESCRIBE) reaches the camera by a route name, `c<id>.<plugin>.opennvr-provider.invalid`. `services/camera_http.py` sends those requests to the plugin's `/_core/relay/http` and `/_core/relay/rtsp`, with a call token (`purpose: relay`).
- The request names the camera, never an address. The plugin sends it to the camera's real address on its side, unchanged. A Digest response is computed over the exact URL, so it must not be rewritten.
- A device the plugin found but that is no camera yet: `d<a-b-c-d>.<context>.<plugin>.opennvr-provider.invalid`. The context is the plugin's own word for where the device is (one of its remote sites). The plugin decides whether the device may be reached.

## Registering without the site key

Core writes one random **bootstrap token** per feature in its table to `data/plugin-keys/<app id>/token`. Only that plugin's container mounts its own folder, read-only:

```yaml
volumes:
  - ./data/plugin-keys/<app id>:/run/opennvr-plugin:ro
```

The plugin registers with this token in `X-OpenNVR-Plugin-Token` the first time, or after losing its key:

```
POST /api/v1/apps/register   {"url": …, "manifest": …, "wants_key": true}
```

It gets its own app key back and uses that from then on. The token registers only the app id core's table names for it, only while that app holds no key (first start, or after an administrator revoked the key; otherwise 409), and is no identity anywhere else.

A feature's app registers only as itself: with its own key, or with its bootstrap token. Neither an administrator nor the site key can register (or re-register) it, since that would hand over its key, and the feature, to whoever did. Any other app registered by a signed-in user takes the `apps.install` permission.

## Where the plugin's image comes from

A plugin is part of OpenNVR, not an app, so the App Catalog does not show it. An administrator installs it from the feature's own page (for Remote sites, Administration → Sites) or from **Settings → Plugins**, which lists every plugin with its state and version and removes one. Both use the one-click installer when this server runs it (`APP_INSTALLER=on` and `APPS_INSTALL_ENABLED=true`, [APPS_INSTALL.md](APPS_INSTALL.md)), and otherwise show the command to run on the host. The App Catalog's lists (`GET /api/v1/apps/index`, `GET /api/v1/apps`) leave out every app id in core's feature table; `GET /api/v1/features` carries the feature's `page` and its `install` facts instead.

Underneath, a plugin keeps an entry in the catalog's index (`server/config/apps_index.yml`), so the same installer and update runner handle it. The entry has `license: proprietary`, `updates: registry` and a `signing.identity`:

- The catalog installer and the update runner check every image with cosign against that identity before compose starts it. An image that is not signed by it is not installed.
- The identity is the plugin repository's **own** release workflow, run for a `v*` tag. A keyless signature carries the identity of the workflow file that runs `cosign sign`, so a build workflow shared between plugins must not sign. If it did, every plugin would have the same signer, and an image signed for one would pass as another.
- The compose service is the only container that mounts the plugin's one-time token folder, so the image that registers as the plugin is the one the catalog checked.

## Licences and trials

Licences use core's existing entitlement flow (`services/app_entitlements.py`):

1. An administrator enters a key, or starts the plugin's trial (the key `trial`).
2. Core asks the plugin (`POST /entitlement/verify`, call token `purpose: entitlement`). It sends the key and core's previous verdict (`previous`). Core also keeps a lasting record of a trial and until when it ran (`trial_until` in `previous`), which a later key or none never replaces, so neither a plugin that lost its own state nor a new key starts the trial again.
   Removing a plugin forgets its key, not its trial: while the built-in trial still runs, the UI offers *Resume trial*, which stores the key `trial` again and keeps the original end date. An extended trial comes back only with its own signed key, and the button is never offered over another key that works or is not checked yet.
   It also sends this server's ID (`server_id`), so a licence sold for one server can be refused on any other.
3. Core records the verdict, and asks again once a day (`services/licence_recheck.py`), so a licence the plugin has since withdrawn stops working within a day. A plugin that does not answer keeps its last verdict.
4. The gateway forwards only while the verdict is valid and in date.

**The server ID** (`services/server_identity.py`) is derived from core's `SECRET_KEY`: the same across restarts, updates and a plugin's reinstall, different on every server, and it reveals nothing of the key. Administrators see it beside the licence box, on the feature's page and on the app's card, and send it with a licence request. It changes only if `SECRET_KEY` changes; a licence made out to the old ID then needs re-issuing. It is a soft lock: a server copied whole, secret included, has the same ID.

The plugin decides what a key means. When a licence or trial ends:

- core issues no new publish tokens;
- the plugin ends its running streams (`kick`);
- recordings already made stay.

## The contract

`docs/api/pro-features.yaml` is the contract between core and a plugin, in both directions:

- **`provider` operations** are served by core: registration and the provider API, with their request and answer shapes.
- **`plugin` operations** are served by a plugin: `/health`, the relay, `/_core/events` and `/entitlement/verify`.

Both sides test against this one file. Core's tests (`server/tests/test_pro_features_contract.py`, plus the answer checks in `test_provider_api.py`) check that core serves every provider operation with exactly the fields it lists, and that what core sends a plugin fits it. A plugin's tests check the other half: its routes, and its calls into core.

To change it: add optional fields freely. Never drop a field, rename one, or make one required without a new path. A plugin built against an older contract must keep working.

## Security checklist for a plugin

- [ ] Every request is checked: `X-OpenNVR-Call` (signed with the sha256 of the plugin's own key, `aud` = its id, the right `purpose`, unexpired), and `X-OpenNVR-User` on user paths.
- [ ] When acting for a user, it sends core's `X-OpenNVR-User-Grant` back unchanged, and refuses what the user's camera scope does not allow.
- [ ] Paths are checked again (no `..`, encoded slashes or dots, empty segments).
- [ ] The plugin never asks for or stores the site key.
- [ ] Only what core forwarded is trusted: the client IP is `X-Real-IP`, as core set it.
- [ ] Its own secrets (credentials it holds) are encrypted with its own key, in its own volume.
- [ ] It only reaches devices it found itself, and only on the networks it serves.
