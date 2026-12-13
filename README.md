# Dispatcharr fork

<p align="center">
  <img src="https://github.com/Dispatcharr/Dispatcharr/blob/main/frontend/src/images/logo.png?raw=true" height="200" alt="Dispatcharr Logo" />
</p>

---

This is a fork of [Dispatcharr](https://github.com/Dispatcharr/Dispatcharr). It keeps Dispatcharr's IPTV, guide, VOD, DVR, and streaming tools, and adds the lineup, playback, and logging below. Two plugins are included: **Olympus Guide** and **Viewer Log**.

## Changes in this fork

### Packages

Python and frontend packages are updated to the most recent versions.

### Playlists and groups

- A group can belong to one playlist, or a shared group can be limited to the playlists that should show it. Another playlist can keep its own group with the same name.
- Hiding a group on one playlist leaves the channel in place and lists it under the group its M3U stream already uses.
- Each playlist can store its own group and its own guide for a channel. M3U, XMLTV, Xtream, and the TV guide use that playlist's group and guide.
- M3U refresh matches group names on shared groups, so a playlist-owned group stays with that playlist.
- On M3U & EPG, the Groups screen names the playlist you opened. Show and hide applies only to that M3U. The same group can be visible on one account and hidden on another.

### Channels page

- The streams group list is the groups marked visible on your active M3U accounts.
- Choosing an M3U narrows that list to the groups enabled on that account. A name or tvg-id search keeps groups that still have a matching stream there.
- The group and M3U dropdowns search and scroll the full list.
- Every active M3U account from M3U & EPG appears in the M3U list.

### Playback

- A provider feed that sends no picture is skipped for 90 seconds. The next open starts on the following backup. If every feed was silent, playback starts again from the first one.
- The main lineup channels stay connected after the last viewer leaves, so the next open can start on a picture already buffered. Every other channel still closes when the last viewer leaves.
- If the start buffer is still empty after the startup timeout, playback moves to the next stream.
- Delivery hands the player the provider address directly, so Dispatcharr does not rebuffer or remux that video.

### Viewer addresses

- Port 80 and port 9191 stay the public HTTP addresses. Existing playlist URLs stay on HTTP.
- A proxy on the server accepts those connections, records the viewer's address, and passes it to Dispatcharr. Viewer Log stores that address on the next connection. Streams already playing keep the old connection until that viewer reconnects.
- When the public name is served through Cloudflare, the recorded address is the viewer Cloudflare already sends. No Cloudflare setting has to change.
- Docker keeps its normal published-port proxy, so port 80 keeps answering. On boot the forwarding is restored only after that proxy is listening.
- The address proxy does not buffer, compress, or remux video, so it does not add spooling or lag. Redirect delivery still sends the player to the provider for the picture.
- Port 443 accepts HTTPS for the public name and forwards it to Dispatcharr.

## Included plugins

### Olympus Guide

Cleans channel names, group names, and empty guides for the playlists you select. Preview shows the result before anything is written. Apply writes it. Revert puts the provider names, groups, and guides back. A channel you edited after Apply is left as you edited it.

- Remove a leading group, channel number, and quality tag. `Sports | 104: ESPN HD` becomes `ESPN`. A provider slot such as `US (Peacock 091):` comes off when that service is the group. Station names that contain the group words, such as `CBS SPORTS NETWORK`, stay.
- Remove prefixes, suffixes, emoji, and extra labels. `HD`, `FHD`, `UHD`, `SD`, and resolution tags come off the end. `HDTV` stays. `PACKAGE` comes off the end of group names.
- Remove a leading `USA |` or `USA:` from group names, with find-and-replace and extra phrases.
- Hide channels by provider country or region. Hidden channels stay in Dispatcharr and drop out of the M3U, Xtream, and guide output.
- Fill an empty guide from the channel name. `Lakers vs Celtics @ 7:30 PM ET` becomes that programme. Channels that already have a guide are skipped.
- Run the saved rules again after each playlist refresh, so new channels pick up the same names and groups.
- Cleaning a playlist's streams touches a channel only when that channel was created from the selected playlist, or when every one of its streams comes from that playlist.

### Viewer Log

Records who watched what. Open **Plugin Pages** and choose **Viewer Log**. Filter any table by username, or leave the box blank to see every account.

- **Watching now** shows live sessions, including accounts seen from more than one address.
- **Recent sessions** shows channel, programme, duration, and bytes.
- **Monthly totals** rolls finished sessions up by month, account, and channel.
- **Security events** records failed logins and blocked playlist or guide downloads.
- **Spool checks** records whether a spinner was the player stopping its read or the provider sending no picture.
- A session closes after the player has been gone.
- Storage is built-in SQLite, or an external PostgreSQL database, with its own retention.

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
