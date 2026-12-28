# Storewise on OpenNVR

> Storewise is a first-party app from OpenNVR, distributed as a signed image
> (`ghcr.io/open-nvr/storewise`). Its source is not published; see
> [APP_LISTING_TERMS.md](../APP_LISTING_TERMS.md) for what that means for a
> catalog listing. The compose service and the catalog entry are in this
> repository.

Shop analytics from the cameras the shop already has: how many people came
in, which parts of the floor they went to, and how long they stayed there,
hour by hour. Add the till's sales and it shows conversion too.

Storewise runs beside OpenNVR in its own container, with its own page on
port 9340. Its card in the App Catalog has an **Open app** button that opens
the page in a new tab, and you sign in with your OpenNVR account.

## What it needs

| Need | Why |
|---|---|
| Person detection on the cameras you use (OpenNVR's own) | Storewise counts the people OpenNVR already tracks. It takes no video itself and runs no model of its own. |
| A camera that sees the entrance | People in and out are counted where they cross a line you draw across the doorway. |
| A camera over each part of the floor you want figures for | A visit is counted where a person's feet are. |

## Run it

OpenNVR must be running. Install Storewise from **App Catalog**, or from the
repository root:

```bash
docker compose up -d storewise storewise-edge
```

Then, in OpenNVR's App Catalog, on the Storewise card:

1. Start the trial (see below) or enter a licence key.
2. Click **Enable**.
3. Click **Open app**. Accept the certificate warning once; it is OpenNVR's
   own certificate.

## Licence and trial

Storewise is paid: one licence per server. A 14-day trial for up to 4
cameras is built in. Start it from the card's **Start a 14-day trial**
button. On an OpenNVR version that shows only a licence key box, type
`trial` as the key and click **Save & verify**.

A server can use its trial once. For a longer trial, use the link on the
card.

When the trial or the licence ends, Storewise stops counting. The days
already counted, the reports and the setup stay readable.

## Set up the shop

In Storewise, open **Set up**. You need to be an OpenNVR administrator.

1. **The shop.** Its name and time zone.
2. **Main entrance.** Click **Add an entrance camera**, choose the camera
   that sees the door, and click the two ends of a line across the doorway.
   The green arrow shows which way is in. **Swap in and out** turns it.
3. **Zones.** Click **Add a zone**, give it your own name (Menswear,
   Billing, Trial rooms), choose a camera, and click the zone's corners on
   the floor, or use the camera's whole picture. A zone can have several
   cameras.

Choosing a camera here also selects it for Storewise in OpenNVR.

## What it counts

| Number | Meaning |
|---|---|
| Entries, exits | A tracked person whose centre crosses the entrance line, one way or the other. |
| Visits to a zone | A tracked person who stays inside the zone for at least 3 seconds. |
| Average stay | The mean length of the visits to a zone that have ended. |
| Inside now | Visits to a zone still going on. |
| Conversion | The till's sales in an hour or a day, as a share of the entries in it. |

All of it is kept per hour of the shop's own day, for 90 days.

## What you see

| Tab | What is on it |
|---|---|
| Today | People in against the same weekday last week, in the shop now, conversion, average stay and the busiest hour. Then the day by hour, each zone with its visits, average and longest stay, and the last 14 days. Any past day by date. |
| Reports | A range of days as a table and as a CSV file. The till's sales, typed or pasted from a file. |
| Set up | The shop, the entrance, the zones. |

## Limits to know

- A person is one track on one camera. Someone the tracker loses and finds
  again, or who is seen by two cameras, is counted twice.
- Staff are counted with the customers.
- The Set up tab also has a **Look at faces** option, for taking staff out
  of the counts and for unique visitors with their gender and age band. It
  needs a face model that the App Catalog does not install yet, so leave it
  off.
- Sales come in by hand or by paste. Nothing pulls them from a till yet.
- Check the first days' entries against your own count at the door before
  relying on the figures.

## Settings

Set these in OpenNVR's `.env`.

| Variable | Meaning |
|---|---|
| `STOREWISE_PUBLIC_URL` | Where **Open app** sends the browser. Blank means `https://<this host>:9340/`. Set it behind a reverse proxy. |
| `STOREWISE_IMAGE` | The image to run, in place of the catalog's. |
