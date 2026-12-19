# nvision Manager

A local operator console and archive for [nvision Connect](../nvision-connect/) on one Linux host. The Manager binds **127.0.0.1 only**. It does not request camera credentials, ingest RTSP, write Frigate databases or import recordings into Frigate. Use synthetic footage in this pilot.

![Six-camera priority wall with simulated footage](docs/desktop.png)

[Mobile wall](docs/mobile.png) · [Recordings](docs/archive.png) · [Camera health](docs/health.png) · [Connector protocol](../CONNECTOR-API.md)

## Use the dashboard

- **Camera wall** shows the first frame of each camera’s most recent saved clip. Select a tile to prioritize it, then select it again to open playback. The stacked layers button toggles an equal grid. A preview may crop edges to fill its tile. Open the recording to see the full frame.
- **Recordings** opens the selected camera’s clip list and timeline. Use the magnifying glass to focus the date and time field. Download saves the selected clip, or the latest clip if none is playing.
- **Manage sites** opens pairing, camera health and capacity. The bottom bar switches sites and links to camera status. Use the lock to end the session.

Manager accepts H.264 (AVC) and H.265 (HEVC) video. It attempts native playback first. If the browser rejects the original, FFmpeg can create an H.264 playback copy using libx264. This uses temporary disk space and CPU. Download and archive bytes remain unchanged.

## Run a synthetic site

Run shell commands from the **nvision project root**. You need Linux with procfs, Python 3.11+ with SQLite and the FFmpeg tools `ffmpeg` and `ffprobe`. Use an FFmpeg build with decoders for your camera codecs and the MJPEG encoder for thumbnails. The synthetic source and playback conversion use libx264. Use a browser with H.264 MP4 support. No Python packages, Node runtime or frontend build are required to serve the console.

Start Manager in one terminal.

```sh
python3 nvision-manager/manager.py --data nvision-manager/data serve --port 8787 --quota-mib 1024
```

Open [the console](http://127.0.0.1:8787/). Read the automatically generated `nvision-manager/data/operator.key` privately and paste its contents into the login form. It grants access to **all sites**. The console keeps the key in memory. Lock or reload the tab when done.

In a second terminal, create the site and pair Connect using a private file. Use fresh directories and an unused code filename on first run.

```sh
python3 nvision-manager/manager.py --data nvision-manager/data create "West Annex" --code-file nvision-manager/data/first.code
python3 nvision-connect/connect.py --state nvision-manager/data/demo-connect pair --manager http://127.0.0.1:8787 < nvision-manager/data/first.code
python3 nvision-connect/connect.py --state nvision-manager/data/demo-connect add front --demo
python3 nvision-connect/connect.py --state nvision-manager/data/demo-connect run --segment-seconds 4 --heartbeat-seconds 5
```

The demo generates 704×480 H.264 at 3 fps with a 238 kbps target and a two-second keyframe interval. The bitrate of a short generated sample can vary. The connector has its own state subdirectory for this demonstration.

You can also choose **New site** in the console and enter that code at the Connect `pair` prompt without file redirection. Each code expires in ten minutes and works once. The console shows it only when issued. CLI code files stay on disk after use and cannot be overwritten by Manager. Protect them and discard them after pairing.

Allow a few seconds for capture, upload and heartbeat. Select a site and camera, then select a clip or a colored interval. Enter a local date and time and press **Go** to list up to 100 clips starting through the end of that minute, newest first. **Older**, **Newer** and **Latest** navigate the history. The timestamp shown by the player is the original start time. The console refreshes every five seconds while visible.

Stop each process with Ctrl+C. Connect can leave a final clip queued at shutdown. To resume, repeat only the two `serve` and `run` commands. For a quick liveness check use `curl http://127.0.0.1:8787/health`.

## Manage credentials and inspect health

```sh
python3 nvision-manager/manager.py --data nvision-manager/data status
python3 nvision-manager/manager.py --data nvision-manager/data revoke SITE_ID
python3 nvision-manager/manager.py --data nvision-manager/data pair SITE_ID --code-file nvision-manager/data/replacement.code
python3 nvision-connect/connect.py --state nvision-manager/data/demo-connect pair --replace --manager http://127.0.0.1:8787 < nvision-manager/data/replacement.code
```

Replace `SITE_ID` with the full ID from `create`, `status` or the console’s copy button. Stop Connect before changing its credentials. **New code** and CLI `pair` invalidate the old token and any outstanding code immediately, even if the new code goes unused. Revocation stops Manager from accepting that connector’s heartbeats and uploads. It preserves the archive and does not stop capture on the connector. The CLI works directly on local files and assumes the operator owns them.

Use a dedicated private local directory. Manager creates it with mode 0700 and creates secrets with mode 0600. The server reads the operator key at startup. To rotate the operator key, stop Manager, move the old key to a private location outside the data directory, then restart and sign in with the new key.

### Read the indicators

| Indicator | Meaning |
| --- | --- |
| Pending, expired, revoked | No active connector. Pending indicates an unused, unexpired code. |
| Paired, online, offline | Paired is waiting for a first heartbeat. Online requires a heartbeat received by Manager in the past 45 seconds. After 45 seconds without one, the site becomes offline. Configure Connect to report more frequently than this. |
| Last capture | The connector’s most recent local capture timestamp, possibly null. Queue and dropped counters also come from its last report and can be old. An upload in progress may still count as queued. |
| Last saved | The greatest indexed capture end time, calculated as start plus duration. Backfill cannot move it backwards. No upload time is substituted for original capture time. |
| Recording | The site is online, Connect reports recording and a clip newly committed under the current pairing ends within the last 120 seconds, allowing 5 seconds of positive clock skew. |
| Waiting, stale, clock ahead | Connect reports recording but the current pairing lacks a new clip, its most recent clip is old, or its clock appears ahead. Other reported states include starting, paused, error and offline. |
| Archive only | Saved clips exist but the camera is absent from the latest configuration report. The previous report is also cleared on revocation or replacement. |

The timeline colors the intervals on the current page and marks positive gaps between adjacent clips. FFmpeg confirms decoding at ingest. A playable clip can still contain missing frames or timestamp jumps. No continuous coverage, live view, incident history, retention guarantee or independent clock validation is provided.

## HTTP and storage behavior

The public loopback routes are the static console, `GET /health` (process liveness) and `POST /v1/claim` (requires the code). The [v1 contract](../CONNECTOR-API.md) defines the heartbeat and segment formats. Each connector token permits writes for its own site only. Manager stores hashes of codes and tokens and obtains the site exclusively from the token. Send UTF-8 JSON as `application/json` with a content length. The JSON body limit is 256 KiB.

The following operator routes require `Authorization: Bearer <contents of operator.key>`. Keep secrets out of URLs. All API times are Unix milliseconds in UTC.

| Method and route | Behavior |
| --- | --- |
| GET /api/sites | Returns sites, cameras, reported and effective status, heartbeat receive times, used bytes and quota. |
| POST /api/sites | Send `{"name":"West Annex"}` to create a site and return its ID, name, one-time code and expiry. CLI creation prints only the ID and name. |
| POST /api/sites/SITE_ID/pair | Issue a replacement code. |
| POST /api/sites/SITE_ID/revoke | Revoke active and pending credentials. |
| GET /api/sites/SITE_ID/segments?camera=front | Returns `segments` with id, camera, start_ms, duration_ms, sha256 and bytes. For another page, pass the optional response field `before` as `&before=TIMESTAMP`, an exclusive upper bound on start time. |
| GET /api/sites/SITE_ID/segments/ID/preview.jpg | JPEG of the first frame. Camera status includes `latest_id` and `latest_start_ms` when footage exists. |
| GET /api/sites/SITE_ID/segments/ID/compat.mp4 | Temporary H.264 playback copy. The source clip stays in its original codec. |
| GET /api/sites/SITE_ID/segments/ID | Returns the scoped MP4. Supports a single byte range. The console downloads one selected clip into a temporary browser object URL. |

Two rendering jobs can run concurrently. The frame extraction timeout is 10 seconds and the playback conversion timeout is 45 seconds. FFmpeg fits derivatives inside 1280×1080. A conversion timeout or missing encoder can prevent playback. Download the original to use another player.

The server stages at most two concurrent uploads in anonymous files, each limited to 64 MiB. It checks the body digest, MP4 file type, single H.264 or HEVC video stream, duration of 1–120000 ms and agreement with probe duration within 1 ms. It then decodes with FFmpeg, requiring at least one frame. The probe and decode each have a 20-second timeout. Heavy clips can time out at Connect first. Retried delivery is safe.

Manager commits the payload and metadata together in `manager.sqlite` with WAL and full synchronization. A write transaction rechecks active credentials, available capacity and the unique site/camera/start tuple. HTTP 201 acknowledges commit. An identical retry returns 200 even at full capacity. Different bytes or duration at the same tuple return 409. Invalid credentials return 401, invalid media returns 422 and excess quota returns 507. A busy validator can return 503. Connect should retain unacknowledged media subject to its own spool limit.

**The quota covers committed MP4 bytes across all sites.** Allow additional disk space for temporary uploads, SQLite indexes, database pages, the WAL and the demo connector’s local spool. The console warns at 90%. No automatic purge occurs. To accept more footage after reaching the limit, check free disk space and restart Manager with a larger quota. Run a single Manager process per archive. Keep the database and its sidecars together on local storage.

This pilot uses plain HTTP on loopback, a single trusted operator and unencrypted local storage. There is no tenant login, network gateway, external media sandbox, managed backup, restore workflow or automatic retention. Keep it off public interfaces and do not forward the listener.

## Verification

```sh
python3 -m unittest discover -s nvision-manager -v
```

Install FFmpeg with both libx264 and libx265 for the test fixtures. The suite uses disposable state, ephemeral loopback ports and synthetic video. It covers claim races and expiry, token rotation, revocation during validation, duplicate and conflicting uploads, malformed and incomplete media, quota races, process loss after acknowledgment, site isolation, ranges, pagination and heartbeat transitions. The sibling client test runs when `nvision-connect/manager.py` is present.

For an optional browser pass, make Playwright available to Node and run `node nvision-manager/browser-test.cjs`. It uses `/usr/bin/chromium` by default, or set `CHROMIUM` to a compatible executable. It exercises the camera wall, H.264 playback, HEVC fallback, byte-identical downloads, time filtering, site changes and credential management at desktop and mobile viewport sizes. Set `SCREENSHOTS=1` to capture local previews.

The optional recovery test `python3 nvision-connect/smoke.py --outage 24` runs two demo cameras, interrupts Manager, restarts Connect while offline, then verifies queued clips after recovery. The short lab exercise does not test physical power loss or an extended WAN outage.
