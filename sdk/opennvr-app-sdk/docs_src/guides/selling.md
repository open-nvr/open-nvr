# Selling an app

**OpenNVR takes no fee.** The platform gives you the hook and stays out
of the transaction: what you sell, how you price it and who you sell to
are yours, and so is the copyright.

## Declare it

```python
AppManifest(
    ...,
    pricing="paid",                      # free | paid | subscription | contact
    price_note="$29 / camera / year — 14-day trial",
    entitlement="license_key",           # the gate
    trial={"days": 14, "limits": {"cameras": 2}},   # optional built-in trial
)
```

The catalog shows the badge and the note. Because `entitlement` is
`license_key`, it refuses to enable the app until a key is verified. With
`trial` set, it also offers "Start a 14-day trial".

## Verify it

The administrator enters a key; core asks **your** code whether it is
valid. Nothing in the platform inspects the key.

You can write the check yourself, or use the SDK's checker
(`pip install "opennvr-app-sdk[licensing]"`). It is the one OpenNVR's own
paid apps use:

- **Signed licences, checked offline.** Ed25519, so air-gapped sites work
  and nothing phones home.
- **Licences for one server, or any server.** Core sends its server ID;
  the administrator sees it beside the licence box and sends it to you.
- **A built-in trial** from your `trial` terms. It runs once: core's
  record stops a reinstall from starting it again, and a clock set back
  doesn't revive it.
- **Optional trial-only keys.** If you hand out longer trials from a web
  form, the key that signs them can only make capped trials for one
  server, so a leak costs little.

```python
--8<-- "cookbook/10_selling_an_app.py:33:68"
```

Then answer core with it. Take `previous` and `server_id` as keyword
arguments, and the SDK passes them through:

```python
--8<-- "cookbook/10_selling_an_app.py:83:98"
```

A refusal's message is shown to the administrator, so it says what to do:
"This licence is for another server (ABCD-…). This server's ID is WXYZ-…".

## Make keys and sign licences

```bash
opennvr-licence keygen --out my-app-k1          # my-app-k1.key stays offline
opennvr-licence sign --key my-app-k1.key --kid k1 --licensee "Acme Ltd" \
    --features my-app --days 365 --limit cameras=16 --server ABCD-EFGH-JKLM-NPQR
opennvr-licence sign --key - ...                # the key from stdin (a password manager)
opennvr-licence show onvl1....                  # what a licence says
```

Put the **public** key in your app. The private key never goes into the
app, CI or an image: anyone who holds it can make licences for your app.
To rotate it, ship a new public key under a new `kid` in an update.

## Apply it live

Core stores the key encrypted and re-delivers your verdict on the config
poll, so `on_entitlement_update` is where it takes effect. Feed it to the
`Gate`, and ask the gate before doing work:

```python
if not self.gate.allowed():   # no licence, or it ended a second ago
    return []
limit = self.gate.limit("cameras")
```

The gate keeps the last verdict in your data volume, so a restart knows
it before the first poll. It stops work at the verdict's end time by the
machine's own clock, not at core's next daily re-check.

## Offer a longer trial

A catalog entry can carry a `trial_request_url`. The app's card then
shows "Request an extended trial", linking there with the app id and the
server ID (`?feature=my-app&server=ABCD-…`). Your page issues a licence
signed with a trial-only key, capped by your `trial_caps`.

## What you can license

Your app is Apache-2.0-friendly: the SDK's licence lets you ship closed
code if you want to. See [Licensing](../licensing.md) for why an app
built on this SDK carries no AGPL obligation from the platform core.

Most successful paid apps sell something the code *needs* rather than
the code itself: a site-tuned model, a data feed, a hosted notifier,
support. That keeps the app listable in the catalog (where every entry
is open and reviewable, which is what makes it installable in a hospital
or a ministry) while the thing of value stays yours.

The checker runs on the customer's machine, so it is a lock for honest
customers, not a vault: the licence terms are what protect you.

Full example:
[`10_selling_an_app.py`](https://github.com/open-nvr/open-nvr/blob/main/sdk/opennvr-app-sdk/cookbook/10_selling_an_app.py).
