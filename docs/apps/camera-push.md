# Camera push on OpenNVR

> Camera push is a first-party plugin from OpenNVR, distributed as a signed
> image (`ghcr.io/open-nvr/camera-push`). Its source is not published; see
> [APP_LISTING_TERMS.md](../APP_LISTING_TERMS.md) for what that means for a
> catalog listing. Everything it needs from your server (the compose
> services, the catalog entry, core's gateway and provider API) is in this
> repository.

Some cameras can send ("push") their video to a server address over RTMP. Camera push is that server. A place with no fixed address and no spare computer types this server's address and a key into the camera, and the video arrives here. Each one shows under **Administration → Camera push**, and is an ordinary camera in OpenNVR: live view, recording, detection and apps work as for any other.

Camera push is a **plugin-provided feature** ([PLUGIN_FEATURES.md](../PLUGIN_FEATURES.md)):

- **It is licensed.** A free 14-day trial covers up to two cameras. A longer trial can be requested from the Camera push page.
- **To start it:** install it from the Camera push page (or Settings → Plugins), then start the trial or enter a licence key there. It is a plugin, part of OpenNVR, so it is not in the App Catalog.
- **Until then** the Camera push page shows what it takes. Without it, core works exactly as before.

## Before you use it

- **RTMP is not encrypted.** The video and the camera's key cross the internet in the clear. Someone on the way (the place's internet provider, a shared or badly secured router) could watch the video, or copy the key and send other video in its place. Use Camera push only where that is acceptable. Where it is not, use a VPN from the place's router, or [Remote sites](sites.md), which is encrypted.
- **One port is opened to the internet.** Cameras connect to TCP port 1935 on this server. Open it on the server's firewall and on any router in front of it. Nothing else is opened, and the plugin has no route to your LAN or the internet.
- **The camera must support RTMP push** with H.264 video. Audio may be AAC or G.711, or off. Turn the maker's "smart" codec off.

## Set it up

1. Install the plugin from **Administration → Camera push**, and start the trial or enter a licence key.
2. Set the name cameras reach this server by, in `.env`, then start the plugin again:

   ```
   CAMERA_PUSH_PUBLIC_HOST=nvr.example.com
   ```

   Left blank, the addresses use `PUBLIC_HOSTNAME`, or the name your browser reached OpenNVR by.
3. Open TCP port 1935 to the internet.

| Setting (`.env`) | Meaning | Default |
|---|---|---|
| `CAMERA_PUSH_PUBLIC_HOST` | Name or address cameras send to | `PUBLIC_HOSTNAME`, else the name the page was opened with |
| `CAMERA_PUSH_RTMP_PORT` | Port cameras send to | 1935 |
| `CAMERA_PUSH_RTMP_BIND` | Address of this server the port is opened on | 0.0.0.0 (all) |

## Add a camera

1. On the Camera push page, press **Add camera** and give it a name. It appears in Cameras at once, and shows as not connected until the camera sends.
2. Type the address shown into the camera's RTMP page. Cameras with one field take the whole address; cameras with a server field and a key field take the two parts.
3. The row turns to **Sending** within a few seconds.

The key is the only thing that protects the stream. Treat it like a password.

- **Make a new key** cuts the camera off until the new address is typed into it. Use it if a key may have leaked.
- **Pause** cuts the camera off and refuses it until **Resume**.
- **Delete** removes it. You choose whether it is also deleted from Cameras (its recordings stay until they age out) or kept there with its recordings.

## When the licence or trial ends

Every camera is cut off and none may connect. The cameras and the recordings already made stay in OpenNVR. With a new licence key the cameras connect again by themselves; nothing is retyped into them.
