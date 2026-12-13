# 🎬 Dispatcharr — Your Ultimate IPTV & Stream Management Companion

<p align="center">
  <img src="https://github.com/Dispatcharr/Dispatcharr/blob/main/frontend/src/images/logo.png?raw=true" height="200" alt="Dispatcharr Logo" />
</p>

---

## This copy compared with CustomDispatcharr

This folder is the app running on the server. It was compared with [jo15765/CustomDispatcharr](https://github.com/jo15765/CustomDispatcharr) at `65324d2` (`plugin-pages`). Logos, the database, Python cache, the uWSGI socket, and the one-off Python scripts used to apply live edits were left out. The application code those edits changed is included.

### Playlist groups and guides

A channel group can belong to one playlist, or a shared group can be limited to selected playlists. Another playlist can keep its own group with the same name. Hiding a group on one playlist leaves the channel in place and shows it under the group its M3U stream already uses.

Each playlist membership can store its own group and its own guide. The M3U, XMLTV, and Xtream outputs use that playlist's group name and guide. The TV guide grid does the same. M3U refresh matches group names only on shared groups, so a playlist-owned group is not reused by another account. Assigning a playlist-owned group to a channel files that channel on that playlist instead of moving every playlist.

### Channels page, M3U list, and group visibility

The streams filter on the Channels page lists groups that are enabled on an active M3U account. Choosing an M3U narrows that list to the groups enabled on that account. A name or tvg-id search keeps only groups that still have a matching stream on the same account. The M3U dropdown lists every active account from M3U & EPG, including accounts with no streams.

The group and M3U dropdowns search the full list and scroll, so groups below the first screen (such as NHL and ESPN+) can be opened.

On M3U & EPG, Edit → Groups and the Groups button open the same screen. The title and the banner name the playlist being edited. Show and hide writes only that account's group row. The same group can be visible on one M3U and hidden on another.

Those two screen changes are in the built pages `static/assets/Channels-CNiA8RiC.js`, `static/assets/ContentSources-dl6-9btR.js`, `static/assets/index-BL4z81D5.js`, `static/index.html`, and `frontend/dist/index.html`. CustomDispatcharr does not track `static/` or `frontend/dist`, so they stay in this folder and on the server. The server compose file mounts those built files, plus `apps/channels/api_views.py`, from `/opt/dispatcharr/overrides` so a container recreate keeps them.

### Playback

A provider feed that sends no picture is remembered for 90 seconds. The next open of that channel skips it and starts on the following backup. If every feed was silent, the ladder starts again from the first one.

Nine lineup channels stay connected after the last viewer leaves, so the next open can start on a picture already in the buffer: ABC 2 WSB, NBC, FOX 5, CBS WANF, ESPN, ESPN 2, SEC Network, ACC Network, and ESPN U. Every other channel still closes when the last viewer leaves. The id list is in `apps/proxy/live_proxy/warm_channels.py` and matches this server's channel rows.

If the start buffer is still empty after the stream startup timeout, playback switches streams. The viewer log can record whether a spinner was the player stopping its read or the provider sending no picture.

### Olympus Guide

Cleaning can run on the selected playlist's stream titles and group names, including streams that are not channels yet. A channel is changed only when it was created from that playlist, or when every one of its streams comes from that playlist. Group renames stay on shared groups. A playlist-owned group is not overwritten.

Name cleaning also removes a leading `USA |` or `USA:`, a leading provider slot such as `US (Peacock 091):` when that service is the group, and repeated CRX tags (stars, resolutions, and bracket labels). `PACKAGE` is removed from the end of group names. `HD`, `FHD`, `UHD`, and `SD` come off the end of a name. `HDTV` stays. Streams that are not channels yet can receive a guide parsed from the title, and `_Favorites` is skipped.

### Viewer Log

Viewer Log can record spool rows for a spinner, close a live session after the player has been gone, and filter security events by username prefix.

### Playlist data on this server

This is stored in the database, not in these files. JSimpsonMain already had 42 of the groups that are visible on the IninityBobG M3U. The other 24 visible groups had streams and no channels, so they did not appear on that playlist. Those 24 were added to JSimpsonMain only (8,595 channels). ChadCannon1, BryceCannon, and Bsil were not changed. Show/hide on every M3U account was not changed. The profile name in Dispatcharr is JSimpsonMain.

---

## 📖 What is Dispatcharr?

Dispatcharr (pronounced like "dispatcher") is an **open-source powerhouse** for managing IPTV streams, EPG data, and VOD content with elegance and control.\
Born from necessity and built with passion, it started as a personal project by **[OkinawaBoss](https://github.com/OkinawaBoss)** and evolved with contributions from legends like **[dekzter](https://github.com/dekzter)**, **[SergeantPanda](https://github.com/SergeantPanda)** and **[Seth](https://github.com/sethwv)**.

> Think of Dispatcharr as the \*arr family's IPTV cousin — simple, smart, and designed for streamers who want reliability and flexibility.

---

## 🎯 What Can I Do With Dispatcharr?

Dispatcharr empowers you with complete IPTV control. Here are some real-world scenarios:

💡 **Consolidate Multiple IPTV Sources**\
Combine streams from multiple providers into a single interface. Manage, filter, and organize thousands of channels with ease.

📺 **Integrate with Media Centers**\
Use HDHomeRun emulation to add virtual tuners to **Plex**, **Emby**, or **Jellyfin**. They'll discover Dispatcharr as a live TV source and can record programs directly to their own DVR libraries.

📼 **Record with Built-in DVR**\
Schedule one-time or recurring recordings from the TV Guide, manage series rules, and optionally strip commercials with Comskip. Watch recordings while they're still in progress.

📡 **Create a Personal TV Ecosystem**\
Merge live TV channels with custom EPG guides from XMLTV or Schedules Direct. Generate schedules or use auto-matching to align channels with program data. Export as M3U, Xtream Codes API, or HDHomeRun device.

⏪ **Watch Catch-up / Timeshift**\
Replay recent programs from Xtream Codes providers that advertise archives. Catch-up sessions show up on the Stats page alongside live and VOD, with per-user and global controls.

🔧 **Transcode & Optimize Streams**\
Configure output profiles with FFmpeg transcoding to optimize streams for different clients (reduce bandwidth, standardize formats, or add audio normalization).

🔐 **Centralize VPN Access**\
Run Dispatcharr through a VPN container (like Gluetun) so all streams route through a single VPN connection. Your clients access geo-blocked content without needing individual VPNs, reducing bandwidth overhead and simplifying network management.

🚀 **Monitor & Manage in Real-Time**\
Track live, VOD, and catch-up sessions, client connections, and bandwidth usage with live statistics. Monitor buffering events and stream quality. Automatic failover keeps viewers connected when streams fail—seamlessly switching to backup sources without interruption.

👥 **Share Access Safely**\
Create multiple user accounts with granular permissions. Share streams via M3U playlists or Xtream Codes API while controlling which users access which channels, profiles, or features. Network-based access restrictions available for additional security.

🔌 **Extend with Plugins**\
Build custom integrations using Dispatcharr's robust plugin system. Automate tasks, connect to external services, or add entirely new workflows.

---

## ✨ Why You'll Love Dispatcharr

✅ **Stream Proxy & Relay** — Intercept and proxy IPTV streams with real-time client management\
✅ **M3U & Xtream Codes** — Import, filter, and organize playlists with multiple backend support\
✅ **EPG Matching & Generation** — XMLTV, Schedules Direct, or dummy guides; auto-match EPG to channels or generate custom schedules\
✅ **Built-in DVR** — Schedule recordings and series rules from the guide, with optional Comskip and in-progress playback\
✅ **XC Catch-up / Timeshift** — Proxy provider archives to clients, advertise catch-up in guides, and monitor sessions in Stats\
✅ **Video on Demand** — Stream movies and TV series with rich metadata and IMDB/TMDB integration\
✅ **Multi-Format Output** — Export as M3U, XMLTV EPG, Xtream Codes API, or HDHomeRun device\
✅ **Real-Time Monitoring** — Live, VOD, and catch-up connection stats, bandwidth tracking, and automatic failover\
✅ **Stream Profiles** — Configure how Dispatcharr connects to backend streams (VLC, FFmpeg, Streamlink, or custom commands)\
✅ **Output Profiles** — Transcode what stream profiles deliver before it reaches the client (e.g. AC3 for media servers, AAC for browsers) with fMP4 or MPEG-TS container selection\
✅ **Multi-User & Access Control** — Granular permissions and network-based access restrictions\
✅ **Plugin System** — Extend functionality with custom plugins for automation and integrations\
✅ **Fully Self-Hosted** — Total control, no third-party dependencies

---

# Screenshots

<div align="center">
  <img src="docs/images/channels.png" alt="Channels" width="750"/>
  <img src="docs/images/guide.png" alt="TV Guide" width="750"/>
  <img src="docs/images/stats.png" alt="Stats & Monitoring" width="750"/>
  <img src="docs/images/m3u-epg-manager.png" alt="M3U & EPG Manager" width="750"/>
  <img src="docs/images/vod-library.png" alt="VOD Library" width="750"/>
  <img src="docs/images/settings.png" alt="Settings" width="750"/>
</div>

---

## 🛠️ Troubleshooting & Help

- **General help?** Visit [Dispatcharr Docs](https://dispatcharr.github.io/Dispatcharr-Docs/)
- **Community support?** Join our [Discord](https://discord.gg/Sp45V5BcxU)

---

## 🚀 Get Started in Minutes

### 🐳 Quick Start with Docker (Recommended)

```bash
docker pull ghcr.io/dispatcharr/dispatcharr:latest
docker run -d \
  -p 9191:9191 \
  --name dispatcharr \
  -v dispatcharr_data:/data \
  ghcr.io/dispatcharr/dispatcharr:latest
```

> Customize ports and volumes to fit your setup.

First-time web setup is limited to local/private networks by default. If you are installing on a VPS or otherwise reaching the UI from a public IP, either create the admin with `docker exec <container> python manage.py createsuperuser`, or set `DISPATCHARR_SETUP_ALLOWED_IP` to your client IP (see comments in the compose files). The setup page also shows the IP Dispatcharr sees.

Behind a reverse proxy, set `DISPATCHARR_TRUSTED_PROXIES` to your proxy's IP or CIDR so Network Access, Stats, and rate limits see real client IPs (defaults trust private/loopback peers; use `none` to ignore forwarded headers).

The optional Reverse Proxy Auth setting (Settings → Reverse Proxy Auth) signs users in from an identity header asserted by an authenticating proxy such as Cloudflare Access, oauth2-proxy, or Authelia. It only honors proxies listed in an explicitly set `DISPATCHARR_TRUSTED_PROXIES`: the private/loopback default is not trusted for sign-in, so while that variable is unset the setting signs nobody in.

---

### 🐋 Docker Compose Options

| Use Case                    | File                                                    | Description                                                                                                   |
| --------------------------- | ------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------- |
| **All-in-One Deployment**   | [docker-compose.aio.yml](docker/docker-compose.aio.yml) | ⭐ Recommended! A simple, all-in-one solution — everything runs in a single container for quick setup.        |
| **Modular Deployment**      | [docker-compose.yml](docker/docker-compose.yml)         | Separate containers for Dispatcharr, Celery, Redis, and Postgres — perfect if you want more granular control. |
| **Development Environment** | [docker-compose.dev.yml](docker/docker-compose.dev.yml) | Developer-friendly setup with pre-configured ports and settings for contributing and testing.                 |

---

### 🛠️ Building from Source

> ⚠️ **Warning**: Not officially supported — but if you're here, you know what you're doing!

If you are running a Debian-based OS, use the `debian_install.sh` script. For other OS, contribute a script and we’ll add it!

---

## 🤝 Want to Contribute?

We welcome **PRs, issues, ideas, and suggestions**!

- Prior to contributing, please read the [CONTRIBUTING.md](https://github.com/Dispatcharr/Dispatcharr/blob/main/CONTRIBUTING.md)

> Whether it's writing docs, squashing bugs, or building new features, your contribution matters! 🙋

---

## 📚 Documentation & Roadmap

- 📖 **Documentation:** [Dispatcharr Docs](https://dispatcharr.github.io/Dispatcharr-Docs/)

**Upcoming Features (in no particular order):**

- 🎬 **VOD Management Enhancements** — Granular metadata control and cleanup of unwanted VOD content
- 📁 **Media Library** — Import local files and serve them over XC API
- 👥 **Enhanced User Management** — Customizable XC API output per user account
- 🔌 **Fallback Videos** — Automatic fallback content when channels are unavailable
- 📡 **HLS Output** — Serve streams as HLS alongside existing container formats

---

## ❤️ Shoutouts

A huge thank you to all the incredible open-source projects and libraries that power Dispatcharr. We stand on the shoulders of giants!

---

## ✉️ Connect With Us

Have a question? Want to suggest a feature? Just want to say hi?\
➡️ **[Open an issue](https://github.com/Dispatcharr/Dispatcharr/issues)** or reach out on [Discord](https://discord.gg/Sp45V5BcxU).

---

## 💖 Support Dispatcharr

[![Dispatcharr Open Collective](https://opencollective.com/dispatcharr/tiers/badge.svg)](https://opencollective.com/dispatcharr/contribute)

Open Collective provides a transparent way for anyone who finds value in Dispatcharr to support things like:
• Infrastructure costs (Domains, Servers, etc.)
• Apple Developer Program and Google Play Developer accounts
• Helping contributors dedicate more time to improving the project

Support is completely optional, and Dispatcharr will always remain free and open-source.

[Contribute here](https://opencollective.com/dispatcharr/contribute)

---

## ⚖️ License & Legal

Dispatcharr is licensed under **GNU AGPL v3.0**: For full license details, see [LICENSE](https://www.gnu.org/licenses/agpl-3.0.html).

Dispatcharr is a trademark of the Dispatcharr project. Use of the Dispatcharr name or logo requires permission from the maintainers.

---

### 🚀 _Happy Streaming! The Dispatcharr Team_
