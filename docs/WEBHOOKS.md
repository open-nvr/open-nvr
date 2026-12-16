# Webhooks

A **webhook integration** (*Settings → Integrations → Add → Webhook*) posts
JSON to a URL you give it: every alert, and whatever a workflow's
`webhook: { to: <name> }` action sends ([WORKFLOWS.md](WORKFLOWS.md)).
This page is for whoever builds the receiver.

## What arrives

A `POST` with a JSON body and these headers:

| Header | Always | Meaning |
|---|---|---|
| `Content-Type` | yes | `application/json` |
| `X-OpenNVR-Delivery` | yes | A fresh id per delivery (32 hex characters). OpenNVR does not retry, but proxies and queues in between can replay: de-duplicate on it. |
| `X-OpenNVR-Timestamp` | with a signing secret | Unix seconds when the delivery was signed. |
| `X-OpenNVR-Signature` | with a signing secret | `v1=` and the hex HMAC-SHA256, below. |
| `X-Auth-Token` | with a secret token | The integration's *Secret Token*, sent as is. |

An alert's body is `{"subject", "message", ...}` with the alert's fields;
a workflow's is `{"text", "workflow", "run", "correlation_id", "camera",
"outcome", "reason", ...}` plus the action's `body`.

## Verify the signature

Set a **signing secret** on the integration (*Generate* makes a random
one). Copy it to the receiver before saving: the form masks it afterwards.

```
signature = "v1=" + hex( HMAC-SHA256( key = signing secret,
                                      message = timestamp + "." + raw body ) )
```

A receiver should:

1. **Use the raw body bytes**, before any JSON parsing: re-serialising
   changes spacing and key order, and the signature no longer matches.
2. **Reject an old timestamp**: more than 5 minutes from your clock
   (replays of a captured delivery). Keep the server's clock on NTP.
3. **Compare in constant time.**
4. **De-duplicate** on `X-OpenNVR-Delivery`.

Python (Flask):

```python
import hashlib, hmac, time
from flask import Flask, abort, request

SECRET = b"whsec_..."           # from Settings > Integrations
app = Flask(__name__)

@app.post("/opennvr")
def opennvr():
    ts = request.headers.get("X-OpenNVR-Timestamp", "")
    sig = request.headers.get("X-OpenNVR-Signature", "")
    body = request.get_data()          # raw bytes, not request.json
    if not ts.isdigit() or abs(time.time() - int(ts)) > 300:
        abort(401)
    want = "v1=" + hmac.new(SECRET, ts.encode() + b"." + body, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(want, sig):
        abort(401)
    event = request.get_json()
    return "", 204
```

Node (Express):

```js
const crypto = require("crypto");
const express = require("express");
const SECRET = "whsec_...";          // from Settings > Integrations
const app = express();

app.post("/opennvr", express.raw({ type: "application/json" }), (req, res) => {
  const ts = req.get("X-OpenNVR-Timestamp") || "";
  const sig = req.get("X-OpenNVR-Signature") || "";
  if (!/^\d+$/.test(ts) || Math.abs(Date.now() / 1000 - Number(ts)) > 300) return res.sendStatus(401);
  const want = "v1=" + crypto.createHmac("sha256", SECRET)
    .update(ts + ".").update(req.body).digest("hex");      // req.body is the raw Buffer
  const ok = want.length === sig.length && crypto.timingSafeEqual(Buffer.from(want), Buffer.from(sig));
  if (!ok) return res.sendStatus(401);
  const event = JSON.parse(req.body);
  res.sendStatus(204);
});
```

The server's own reference is `verify_webhook` in
`server/services/integration_service.py`, and its tests
(`server/tests/test_webhook_signing.py`) check a delivery against an
independent computation of the same formula.

## Signing secret or secret token?

- **Signing secret** (recommended): proves the delivery came from this
  OpenNVR, that the body was not changed, and that it is recent. The
  secret itself never travels.
- **Secret token**: sent in `X-Auth-Token` on every request. Simpler for
  a receiver that can only compare a header, but anyone who sees one
  delivery has it.

Both can be set during a migration. To **rotate** the signing secret,
accept both the old and the new on the receiver, change it in OpenNVR,
then drop the old one.

Slack and Teams integrations are not signed: those services do not check
a signature, and their webhook URL is the secret.

## Where deliveries may go

Webhook targets are held to a policy: never cloud metadata addresses, and
only hosts in `WEBHOOK_ALLOWED_HOSTS` when that is set. Errors are kept
coarse on purpose (a delivery says it failed, not why), so the test
button cannot be used to probe the network; the server log has the
detail.
