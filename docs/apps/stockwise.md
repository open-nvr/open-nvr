# Stockwise on OpenNVR

> Stockwise is a first-party app from OpenNVR, distributed as a signed image
> (`ghcr.io/open-nvr/stockwise`). Its source is not published; see
> [APP_LISTING_TERMS.md](../APP_LISTING_TERMS.md) for what that means for a
> catalog listing. The compose service and the catalog entry are in this
> repository.

Stock counting for a godown or warehouse, from the cameras already there.
You give each camera a job (goods in, goods out, both, or shifting between
two areas) and draw a line across the way people carry. Every load carried
across the line is counted into a running stock, and each count keeps its
picture with the load boxed on it, so a person can check any figure.

Stockwise runs beside OpenNVR in its own container, with its own page on
port 9360. Its card in the App Catalog has an **Open app** button that opens
the page in a new tab, and you sign in with your OpenNVR account.

## What it needs

| Need | Why |
|---|---|
| Person detection on the cameras you use (OpenNVR's own) | Stockwise counts when a person crosses the line. It takes no video itself. |
| Recording on those cameras | The picture of each crossing, and of moments before it, comes from the recording. Without one it uses the camera's picture now, which is less sure. |
| An open-vocabulary detector (the `open-vocab` profile) | It is asked to find "cardboard box", "sack" and the other phrases you set, on the carrier. |

Without the detector Stockwise still runs, but it counts every person who
crosses the line as one load and marks each such count **proxy**. Treat
those as crossings, not goods.

The detector is slow on a CPU: most of a minute for one picture, and a carry
needs up to four. Counts then appear minutes late, and at a busy door they
fall back to proxy counts. Use a GPU for the detector at a door with steady
traffic.

## Run it

OpenNVR must be running. Install Stockwise from **App Catalog**, or from the
repository root:

```bash
docker compose up -d stockwise
```

For real counts, start the detector too:

```bash
docker compose --profile open-vocab up -d
```

Then, in OpenNVR's App Catalog, on the Stockwise card:

1. Start the trial (see below) or enter a licence key.
2. Click **Enable**.
3. Click **Open app**. Accept the certificate warning once; it is OpenNVR's
   own certificate.

## Licence and trial

Stockwise is paid: one licence per server. A 14-day trial for up to 4
cameras is built in. Start it from the card's **Start a 14-day trial**
button. On an OpenNVR version that shows only a licence key box, type
`trial` as the key and click **Save & verify**.

A server can use its trial once. For a longer trial, use the link on the
card.

## Set up a camera

In Stockwise, open **Set up** and click **Set up** on a camera.

1. Choose what the camera is for: goods in, goods out, both ways, or
   shifting from one area to another.
2. Choose what it counts, or leave it to count boxes and sacks as it sees
   them.
3. Click two points on the picture to draw the line. Draw it across the way
   people carry, where the carrier is in full view.
4. Check the green arrow. A load carried the way it points is counted as
   the camera's job says. **Turn the arrow round** reverses it.
5. Click **Save**.

Under **Items** you can change what Stockwise looks for: each item has a
name, a unit, and up to six phrases the detector is asked for.

## What you see

| Page | What is on it |
|---|---|
| Live | Each counting camera with its line, the people in view, and every count as it is made. |
| Today | Goods in, out and shifted, by camera and by hour. |
| Lorries | A lorry's count checked against its challan. |
| Stock | The running stock of each item, and manual corrections. |
| Movements | Every count with its picture, its grade, and who corrected it. |
| Reports | Days, movements and vouchers as CSV. |

Each count has a grade. **good** means the detector saw the load on the
carrier and could compare with earlier pictures. **fair** means it had no
earlier picture to compare with. **proxy** means nothing looked at the load.

## Limits to know

- A camera that looks straight down, or far from the door, gives the
  detector little to go on. A camera near eye level, side-on to the path,
  counts best.
- Loads carried by a trolley or a forklift are not counted. Stockwise counts
  what a person carries.
- The counting rules were tuned on a small amount of footage. Check the
  first days' counts against your own before relying on them, and correct
  any count from the **Movements** page.

## Settings

Set these in OpenNVR's `.env`.

| Variable | Meaning |
|---|---|
| `STOCKWISE_PUBLIC_URL` | Where **Open app** sends the browser. Blank means `https://<this host>:9360/`. Set it behind a reverse proxy. |
| `STOCKWISE_LOAD_TIMEOUT_S` | Seconds to wait for the detector on one picture (85). KAI-C's own limit is `KAI_C_INFER_TIMEOUT_S`. |
| `STOCKWISE_IMAGE` | The image to run, in place of the catalog's. |
