# OpenNVR Documentation

Start here. Pick the row that matches what you're doing.

## New to the project?
- **[ARCHITECTURE.md](ARCHITECTURE.md)** — how the whole system fits together (read this first).
- **[DESIGN_NOTES.md](DESIGN_NOTES.md)** — the *why* behind non-obvious decisions.

## Run it
- **[../DOCKER_QUICKSTART.md](../DOCKER_QUICKSTART.md)** — Docker install, retention, production hardening, compose-file reference.
- **[HOME_ASSISTANT_USER_GUIDE.md](HOME_ASSISTANT_USER_GUIDE.md)** — what OpenNVR gives Home Assistant, how to connect (MQTT discovery today, the native integration when released), automations, troubleshooting.
- **[HOME_ASSISTANT.md](HOME_ASSISTANT.md)** — network setup when Home Assistant runs on another machine: WebRTC hosts, optional RTSPS, CORS, mDNS discovery, tokens.
- **[LOCAL_SETUP.md](LOCAL_SETUP.md)** — run the backend / frontend / KAI-C from source for development.
- **[../USER_MANUAL.md](../USER_MANUAL.md)** — day-to-day operator guide (add cameras, playback, users).
- **[WORKFLOWS.md](WORKFLOWS.md)** — write and run a workflow: set up the model, the file format, the safety rule, Test and On, Ask a person, reading a run, and the API until the Workflows page lands.
- **[WEBHOOKS.md](WEBHOOKS.md)** — receiving OpenNVR's webhooks: what is sent, and verifying the HMAC signature (Python and Node examples).

## Contribute
- **[../CONTRIBUTING.md](../CONTRIBUTING.md)** — PR flow, conventions, running tests.
- **[DEVELOPER_PROGRAM.md](DEVELOPER_PROGRAM.md)** — **start here if you are building an app**: the deal (open source under the org, we build and ship it, no fee, sell what the code needs), the compatibility promise.
- **[APP_LISTING_TERMS.md](APP_LISTING_TERMS.md)** — the terms a catalog listing is under: what you keep, what you promise, removal, liability.
- **[FIRST_DETECTOR.md](FIRST_DETECTOR.md)** — write your first detector app in ~15 minutes.
- **[BUILDING_EFFICIENT_APPS.md](BUILDING_EFFICIENT_APPS.md)** — **the rules every app follows**: detections from the bus, a costly model only when something happened, every model call through KAI-C, reuse what the platform already computed. Each with its reason, its measurement and a reference app; the source of the `AGENTS.md` and Claude skill a scaffolded app carries, and of the `opennvr-app validate` rule checks.
- **[CONTRIBUTING_APPS.md](CONTRIBUTING_APPS.md)** — publish an app to the catalog.
- **[EXTERNAL_APP_WALKTHROUGH.md](EXTERNAL_APP_WALKTHROUGH.md)** — a paid, out-of-tree app built on the PyPI SDK, and what the walk found.
- **[APP_SURFACES.md](APP_SURFACES.md)** — the surfaces (config, state, actions) an app exposes.
- **[APPS_INSTALL.md](APPS_INSTALL.md)** — one-click install design (desired-state + reconciler).
- **[APP_CREDENTIALS.md](APP_CREDENTIALS.md)** — per-app keys: the register handshake, roster scoping, rotate/revoke.
- **[APP_NETWORK.md](APP_NETWORK.md)** — enforced egress: the internal apps network, the proxy, declared and allowed hosts, what the operator sees, plain-TCP clients.
- **[APP_PLATFORM.md](APP_PLATFORM.md)** — the `OpenNVR` client: cameras, snapshots, recordings, timeline, AI, alerts, durable state, domain-event consumption.
- **[SITE_AGENT.md](SITE_AGENT.md)** — Remote sites: cameras at other places, relayed by a small agent at each (provided by the Sites plugin); and **[SITE_SETUP_AT_THE_SITE.md](SITE_SETUP_AT_THE_SITE.md)**, for the person at the site.
- **[PLUGIN_FEATURES.md](PLUGIN_FEATURES.md)** — features a separately installed plugin provides: core's feature gateway, the provider API, plugin cameras, registration without the site key, licences and trials.
- **[SDK_REFERENCE.md](SDK_REFERENCE.md)** — index of every public `opennvr_app_sdk` name, by task.
- **[opennvr.org/sdk](https://opennvr.org/sdk)** — the published API reference, generated from the SDK docstrings (`make sdk-site`).
- **[sdk/opennvr-app-sdk/cookbook/](../sdk/opennvr-app-sdk/cookbook/)** — one runnable example per class: how it is subclassed, which APIs it uses. Exercised by the test suite.
- **[PLATFORM_API.md](PLATFORM_API.md)** — the operator API: users (incl. superusers + MFA), roles and the permission catalogue, cameras, assignments, per-camera access, apps and licences.
- **[API_STANDARDS.md](API_STANDARDS.md)** — every surface and the open spec that describes it: OpenAPI 3.1 for HTTP (core, KAI-C, adapters, and each app, generated from its manifest), AsyncAPI 3.0 for the bus, and `opennvr-app spec`.

## Build on the AI layer
- **[CONTRIBUTING_ADAPTERS.md](CONTRIBUTING_ADAPTERS.md)** — publish a model: the task-convention bargain, the conformance bar, and the adapters-index listing that makes it installable.
- **[AI_ADAPTER_CONTRACT.md](AI_ADAPTER_CONTRACT.md)** — the REST/WebSocket wire spec adapters implement.
- **[KAI_C_USAGE.md](KAI_C_USAGE.md)** — the register of KAI-C in OpenNVR: every place the platform calls it, what each call buys, and the three-state (registered / healthy / unreachable) and provenance rules that go with it.
- **[apps-index-entry.template.yml](apps-index-entry.template.yml)** — template for an App Store catalog entry.

## Security, compliance & deployment
- **[SECURITY_ARCHITECTURE.md](SECURITY_ARCHITECTURE.md)** — threat model + the `V-###` control matrix (code refs `See V-###` point here).
- **[WHAT_OPENNVR_SENDS.md](WHAT_OPENNVR_SENDS.md)** — what an installation sends the project: an anonymous install count, on for a new installation, never on an air-gapped one, and how to turn it off.
- **[COMPLIANCE.md](COMPLIANCE.md)** — control-to-framework mapping (procurement evidence).
- **[ENTERPRISE.md](ENTERPRISE.md)** — the enterprise offer: reference appliance deployment, the compliance evidence pack, §889, support with response times, custom AI.
- **[REFERENCE_APPLIANCE.md](REFERENCE_APPLIANCE.md)** — the known-good site: three sizes, storage arithmetic, three network segments, host hardening, the checklist the evidence pack scores.
- **[design/models-service.md](design/models-service.md)** — OpenNVR Models: site-tuned detection models as signed, licensed bundles; the app, the bundle, the adapter path (shipped), the service, pricing shape.
- **[GOVERNMENT_DEPLOYMENT.md](GOVERNMENT_DEPLOYMENT.md)** — air-gapped / regulated deployment brief.
- **[EDGE_AUTONOMY.md](EDGE_AUTONOMY.md)** — edge / robotics on-board agent notes.
- **[../SECURITY.md](../SECURITY.md)** — how to report a vulnerability.

## Product & positioning
- **[../README.md](../README.md)** · **[../POSITIONING.md](../POSITIONING.md)** · **[COMPARISONS.md](COMPARISONS.md)** · **[USE_CASES.md](USE_CASES.md)** · **[TWO_DOORS.md](TWO_DOORS.md)**

## Project & legal
- **[ROADMAP.md](ROADMAP.md)** · **[SUPPORT.md](SUPPORT.md)** · **[../CHANGELOG.md](../CHANGELOG.md)**
- **[LICENSING.md](LICENSING.md)** · **[CLA.md](CLA.md)** · **[../TRADEMARK.md](../TRADEMARK.md)**

## Working with AI assistants
Point your assistant at [ARCHITECTURE.md](ARCHITECTURE.md) and this index first. Keeping docs
consistent (one canonical doc per topic) is what lets an assistant reason about the codebase
without tripping on contradictions. If your setup uses a repo-level agent file
(e.g. `AGENTS.md` / `CLAUDE.md`), have it link here.

---
*Detailed design blueprints (HTML) live in [`design/`](design/) and are linked from [TWO_DOORS.md](TWO_DOORS.md).*
