# Guard Scan Compliance on OpenNVR

> Guard Scan Compliance is a first-party app from OpenNVR, distributed as a
> signed image (`ghcr.io/open-nvr/guard-scan-pro`). Its source is not
> published; see [APP_LISTING_TERMS.md](../APP_LISTING_TERMS.md) for what
> that means for a catalog listing. Everything it needs from your site (the
> pose adapter, the compose service, the catalog entry) is in this
> repository.

Checks that the guard wands every person entering (left arm, right arm,
front, back) and flags what the scanner finds. Every screening is kept, the
clean ones too, so the compliance figure is complete scans over all
screenings rather than a count of complaints.

The app runs beside OpenNVR in its own container, with its own page,
**Entry Screening**, on port 9310. The App Catalog card's **Open app**
button opens that page in a new tab, and you sign in with your OpenNVR
account. OpenNVR provides the lower layer: the camera streams, body
keypoints from the yolo-pose adapter through KAI-C (the
`guard-scan-compliance` compose profile starts both), the alerts, and live
and recorded video.

## Run it

OpenNVR must be running. Install the app from **Settings → App Catalog**,
or from the repo root:

```bash
docker compose -f docker-compose.yml -f docker-compose.apps.yml --profile guard-scan-compliance up -d
```

Then, on the app's card:

1. Select the entrance camera (Configure → Cameras).
2. On the camera's card, press **Set up** and draw the **scan zone**, where
   the person being screened stands.
3. Optionally draw the **guard post** and sample the guard's **uniform
   colour** from that camera's picture.

Open **https://\<host\>:9310/**, or use **Open app** on the card.

## Entry Screening

- **The figures:** the compliance rate, screenings through the day, how
  often people checking the footage agree with the app, and which
  surfaces are missed most.
- **The list:** every screening with its photo, outcome, surfaces and
  camera. Screenings in progress show at the top as they happen.
- **Live:** the app's cameras, paged like the dashboard when there are
  many.
- **A screening:** the footage of that screening with a mark at each
  surface as it was scanned, the photos, and a check where a person says
  whether the app got it right. Those answers are kept and can be
  exported to tune the rule.
- **Report and CSV:** a printable report and exports of the screenings and
  the reviews.

A user sees the screenings of the cameras they may view, and needs the
`alerts.view` permission.

The screenings, photos and reviews are kept by the app on its
`opennvr_guard_scan_data` volume for 90 days.

Live video comes from OpenNVR's own web server at `https://<host>`. If
the browser reaches OpenNVR at another address, set `opennvr_public_url`
in the app's settings. The browser must already accept OpenNVR's
certificate, so open OpenNVR once in that browser before you open the page.

## Coming from an earlier OpenNVR

Earlier OpenNVR releases kept the screenings in OpenNVR's own database and
showed Entry Screening as one of OpenNVR's pages. Before upgrading such a
server, run this app on it and copy the screenings across while OpenNVR
still serves them. On the old release:

1. Save this as `docker-compose.guard-scan-import.yml` beside the other
   compose files:

   ```yaml
   services:
     guard-scan-compliance:
       image: ghcr.io/open-nvr/guard-scan-pro:1.6.0
       pull_policy: missing
       command: ["--config", "/app/config.docker.yml"]
       volumes:
         - opennvr_guard_scan_data:/data
   volumes:
     opennvr_guard_scan_data:
   ```

2. Start the app with it. The trial starts now:

   ```bash
   docker compose -f docker-compose.yml -f docker-compose.apps.yml -f docker-compose.guard-scan-import.yml \
       --profile guard-scan-compliance up -d --no-deps guard-scan-compliance
   ```

3. Copy the screenings, as an administrator. It is safe to run again:

   ```bash
   docker exec -it opennvr_guard_scan_compliance \
       python tools/import_from_core.py --username admin
   ```

It asks for the password, and for the authenticator code when the account
has one. Then delete the extra file and upgrade OpenNVR; the copied screenings stay on the volume. OpenNVR's `guard_screenings` table is left
in place and is no longer written.

## Updates

The app is released on its own, not with OpenNVR. A site checks for a new
release every few hours and installs it the same way it installs OpenNVR
releases: by itself in the maintenance window when updates are automatic
(the default). Only a release signed by the app's own release workflow is
installed.

```
./start.sh update --apps                                 # what is available
./start.sh update --apps --app guard-scan-compliance     # install it (.\start.ps1 on Windows)
```

## Licence and trial

The app needs a licence. It comes with a trial: 14 days on up to 4
cameras.

- **Start the trial** on the app's card under Applications. A server gets
  one trial; reinstalling the app doesn't start it again.
- **For longer, or more cameras,** use the card's *Request an extended
  trial* link.
- **To buy a licence,** send the server ID shown beside the licence box. A
  licence is made out to that server and is entered in the same box.

Without a valid licence the app screens nobody. Screenings already kept,
reviews and reports stay readable. When the licence limits the number of
cameras, the selected cameras are screened lowest camera number first, and
Entry Screening names the ones left out. The licence is checked on the
server itself, so it works offline.
