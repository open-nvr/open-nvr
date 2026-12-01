# What OpenNVR sends to the project

An OpenNVR installation sends the OpenNVR project nothing unless the person
installing it says yes. There are two things it can send, each asked about
once by the installer, each off when nobody was asked.

| | Release notices | Install count |
|---|---|---|
| What is sent | The email address you type | A random install ID, the OpenNVR version, the platform |
| When | Once, when you type it | Once a day, with the update check |
| Asked how | "Email (or type "no" to skip)" | "Count this installation? (y/n)", no default |
| Off by | Typing `no`, or the unsubscribe link in any mail | `INSTALL_COUNT=off` in `.env` |
| A scripted or offline install | Not asked, nothing sent | Not asked, not counted |

Your video, images, audio, camera names and addresses, events, users and
passwords are never part of either.

## Release notices

The installer offers one short mail per release: security fixes, what the
release adds, new apps and hardware support. About two mails a month.

- Typing an address is the consent. Pressing Enter subscribes nobody; the
  question is asked again until you type an address or `no`.
- The admin login you chose a moment earlier is not sent. It is offered
  (`same`) only when it is a real address, and used only if you type that.
- The address goes to `https://updates.opennvr.org/v1/subscribe` with the
  word `installer`, and nothing else: no install ID, version or host name.
- You get one confirmation mail. Until you use its link no notice is sent,
  and an unconfirmed address is deleted after 7 days.
- Every notice has your own unsubscribe link. Using it deletes the address.
- If the machine has no internet the installer says so and carries on.

The installer records only that you answered (`RELEASE_NOTICES=subscribed`
or `declined` in `.env`), so you are not asked again. It does not keep the
address. You can sign up or read the full list of what is stored at
<https://opennvr.org/notify/>.

## Install count

If you answer `y`, the daily update check also sends this to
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
came from, and the count and the mailing list share no key, so a counted
installation cannot be matched to a person. The count tells the project how
many installations are alive, on which versions and on which hardware.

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

Neither question is asked when the installer has no terminal. A script can
still opt in, or record a refusal, in the environment:

```bash
OPENNVR_NOTIFY_EMAIL=ops@example.org ./start.sh    # or OPENNVR_NOTIFY_EMAIL=no
OPENNVR_INSTALL_COUNT=on ./start.sh                # or OPENNVR_INSTALL_COUNT=off
```

`OPENNVR_NOTIFY_URL` (in the environment for the installer, in `.env` for
the count) points both at another copy of the service; the service is open
source, in [`notify-worker/`](https://github.com/open-nvr/opennvr-site/tree/main/notify-worker)
of the website's repository, along with the list of everything it stores.

## What this page does not cover

This page is about data sent to the OpenNVR project. Downloading releases
and container images talks to GitHub and its container registry, like any
download, and integrations you set up yourself (a webhook, Telegram, Home
Assistant) talk to what you pointed them at.
