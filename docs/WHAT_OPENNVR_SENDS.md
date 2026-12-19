# What OpenNVR sends to the project

An OpenNVR installation sends the project one thing: an anonymous install
count. A new installation has it on, without a question; it can be turned
off at any time, and an air-gapped installation never sends it.

| | Install count |
|---|---|
| What is sent | A random install ID, the OpenNVR version, the platform |
| When | Once a day, with the update check |
| On for | A new installation (the installer says so in one line) |
| Off by | `INSTALL_COUNT=off` in `.env` (the ID is deleted) |
| Never sent | On an air-gapped installation (`AIR_GAPPED=on`), whatever `INSTALL_COUNT` says |
| Installed before this default | Stays as it was: not counted unless it was turned on |

Your video, images, audio, camera names and addresses, events, users and
passwords are never part of it.

## Release notices

The installer does not ask for an email address and sends none. Release
notices are one short mail per release (security fixes, what the release
adds, new apps and hardware support); anyone who wants them signs up in
their own browser at <https://opennvr.org/notify/>. That link is printed
under "Community & help" at the end of every start. The full list of what
the sign-up stores is on that page.

The web app links to the same page: a one-line offer above the dashboard
(shown to an administrator once a camera is added, until they sign up or
say no), and a button on the Support page and in Configuration → OpenNVR
Updates. It is a link, opened in your browser. It fills in your account's
email address from the part of the URL after `#`, which a browser never
sends to any server, and nothing is sent until you press the button on
opennvr.org and confirm the mail that follows. The links carry
`utm_source=opennvr-app` so the website's page counts can tell how many
visits came from the app.

The Support page also links to the contact form on opennvr.org, to talk to
the team or ask for a pilot. The OpenNVR version and the number of cameras
are added to that form only when you tick the box for them, and you see and
can edit the whole message before you send it.

## Install count

When it is on, the daily update check also sends this to
`https://updates.opennvr.org/v1/ping`:

```json
{"id": "3f2b8c1e-9a4d-4e6f-8b7a-1c2d3e4f5a6b", "version": "0.1.12", "platform": "linux/arm64"}
```

- `id` is a random UUID made on this machine and kept in
  `data/updates/install-id`. It is not derived from the hardware, the
  network or your account.
- `version` is the OpenNVR release that is running.
- `platform` is what Docker reports, such as `linux/amd64` or `linux/arm64`.

That is the whole request. The service does not store the IP address it
came from, and the count and the release-notice list share no key, so a
counted installation cannot be matched to a person. The count tells the project how
many installations are alive, on which versions and on which hardware.

- **Air-gapped:** with `AIR_GAPPED=on` in `.env` nothing is sent, even
  when `INSTALL_COUNT=on`. The offline bundle and the air-gapped install
  set it.
- **Turn it off:** set `INSTALL_COUNT=off` in `.env`. The next update check
  deletes the ID from disk; turning it on again later makes a new one.
- **It rides on the update check.** With the update runner off
  (`UPDATE_RUNNER=off`) or updates set to *Off* in Configuration → OpenNVR
  Updates, nothing is sent even when the count is on. An update from an
  offline bundle never sends it.
- **It cannot break anything.** A failure is silent and retried at the next
  check; the update check never waits on it for more than 5 seconds.

The code is `server/updater/ping.py`, about 90 lines.

## Scripted installs

A scripted install counts like an interactive one. A script can say
otherwise in the environment:

```bash
OPENNVR_INSTALL_COUNT=off ./start.sh     # not counted
OPENNVR_AIR_GAPPED=on ./start.sh         # air-gapped: nothing is sent, ever
```

`OPENNVR_NOTIFY_URL` in `.env` points the count at another copy of the
service; the service is open source, in
[`notify-worker/`](https://github.com/open-nvr/opennvr-site/tree/main/notify-worker)
of the website's repository, along with the list of everything it stores.

## What this page does not cover

This page is about data sent to the OpenNVR project. Downloading releases
and container images talks to GitHub and its container registry, like any
download, and integrations you set up yourself (a webhook, Telegram, Home
Assistant) talk to what you pointed them at.
