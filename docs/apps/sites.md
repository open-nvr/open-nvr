# Remote sites on OpenNVR

> Remote sites is a first-party plugin from OpenNVR, distributed as a signed
> image (`ghcr.io/open-nvr/sites`). Its source is not published; see
> [APP_LISTING_TERMS.md](../APP_LISTING_TERMS.md) for what that means for a
> catalog listing. Everything it needs from your server (the compose service,
> the catalog entry, core's gateway and provider API) is in this repository.

Cameras at other places (shops, branches, warehouses) are sent to this server by a small agent at each place. The agent connects out, so nothing is opened on that place's router. Each place shows as a site under **Administration → Sites**, with its health, its cameras and its agent. Its cameras are ordinary cameras in OpenNVR: live view, recording, alerts and PTZ work as for any other.

Remote sites is a **plugin-provided feature** ([PLUGIN_FEATURES.md](../PLUGIN_FEATURES.md)):

- **It is licensed.** A free 14-day trial covers one site and up to four cameras. A longer trial can be requested from the Sites page.
- **To start it:** install it from the Sites page (or Settings → Plugins), then start the trial or enter a licence key there. After a reinstall, **Resume trial** carries on a trial that still runs; a licence key has to be entered again. It is a plugin, part of OpenNVR, so it is not in the App Catalog.
- **Until then** the Sites page shows what it takes. Without it, core works exactly as before.

**More:**

- [SITE_AGENT.md](../SITE_AGENT.md): for whoever runs the server. Setting up a site, the agent and how it connects, and what the server can and cannot reach.
- [SITE_SETUP_AT_THE_SITE.md](../SITE_SETUP_AT_THE_SITE.md): the one page for the person at the site.
