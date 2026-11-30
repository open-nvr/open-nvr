# Copyright (c) 2026 OpenNVR
# SPDX-License-Identifier: Apache-2.0
"""OpenNVR's own licence keys: the public halves only.

These verify licences OpenNVR signs for its own paid apps and features.
A public key can only check a signature, never make one; the private
halves are kept offline and never reach this repository, CI or an image.

Another publisher does not use these: it makes its own pair with
``opennvr-licence keygen`` and passes its own public keys to
:func:`opennvr_app_sdk.licensing.make_verifier`.

A change to this file decides which licences OpenNVR's apps accept, so it
is owned in ``.github/CODEOWNERS``, and every OpenNVR product pins these
keys' fingerprints in its own tests.
"""

from __future__ import annotations

from types import MappingProxyType

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from ._core import public_key_from_b64

#: Signs full licences (and extended trials when needed). kid -> base64url.
OPENNVR_KEYS_B64 = MappingProxyType({
    "k1": "pnKT4ayliQM5ICGE0OH3kND0uOX_wrcjEy2JCKoJOlQ",
})

#: Signs extended trials only (held by the trial service at opennvr.org).
#: What it signs is further bounded by each product's trial caps.
OPENNVR_TRIAL_KEYS_B64 = MappingProxyType({
    "t1": "qXENSnqjtpxhArQAEBWTekUI1IsbSKN9igMyH99pvdg",
})

#: Licence ids OpenNVR has withdrawn. Takes effect when an app built with
#: this list is installed, then at core's next daily re-check.
OPENNVR_REVOKED: frozenset[str] = frozenset()

OPENNVR_KEYS: MappingProxyType[str, Ed25519PublicKey] = MappingProxyType(
    {kid: public_key_from_b64(raw) for kid, raw in OPENNVR_KEYS_B64.items()})
OPENNVR_TRIAL_KEYS: MappingProxyType[str, Ed25519PublicKey] = MappingProxyType(
    {kid: public_key_from_b64(raw) for kid, raw in OPENNVR_TRIAL_KEYS_B64.items()})
