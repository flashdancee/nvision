# nvision Connect

Connect records H.264 (AVC) and H.265 (HEVC) cameras at a site and sends closed, independently playable MP4s to the [Manager v1 archive](../CONNECTOR-API.md). Capture continues during an uplink outage. Recovered clips retain their original capture times. The archive is separate from Frigate and does not fill gaps in its recording index.

This is a **Linux lab pilot**. Use Python 3.11 or newer and FFmpeg with ffprobe, RTSP, concat, the segment and MP4 muxers, and a decoder for your camera codec. The demo needs lavfi and libx264. Tests also require libx265. There are no pip dependencies. Use a local filesystem with working file locks, atomic rename and fsync. Keep the site clock synchronized.

For the six-scene camera wall, run `python3 demo.py` from the project root. The `add` command also accepts `--scene` with one of `main_gate`, `office_entry`, `loading_bay`, `parking`, `warehouse` or `perimeter`. Each scene comes from a generated still. Use `--demo` for a moving test pattern.

## Quick start with two synthetic cameras

Run from the nvision project root. These commands use a new private lab directory. In the first terminal, create the site and start the sibling Manager on loopback. Keep the printed directory path for the next terminal.

```sh
lab=$(mktemp -d)
printf '%s\n' "$lab"
python3 nvision-manager/manager.py --data "$lab/manager" create "Demo" --code-file "$lab/claim"
python3 nvision-manager/manager.py --data "$lab/manager" serve
```

In the second terminal set `lab` to the printed path. Pair once while the claim is valid, then add the cameras and start Connect.

```sh
lab=/replace/with/printed/path
state="$lab/connect"
python3 nvision-connect/connect.py --state "$state" pair --manager http://127.0.0.1:8787 < "$lab/claim"
python3 nvision-connect/connect.py --state "$state" add front --demo
python3 nvision-connect/connect.py --state "$state" add yard --demo
python3 nvision-connect/connect.py --state "$state" run --segment-seconds 3 --spool-mib 512 --heartbeat-seconds 5
```

The Manager URL and all three run settings shown are the defaults. Each demo camera generates a moving 704×480 H.264 pattern at 3 fps, targeting 238 kbps with a keyframe every two seconds. A three-second target normally produces alternating four- and two-second clips. The final clip may be shorter.

Check either end from another terminal with the same `lab` path.

```sh
python3 nvision-connect/connect.py --state "$lab/connect" status
python3 nvision-manager/manager.py --data "$lab/manager" status
```

Stop the Manager alone to see the queue grow. Restart it with the same data directory and port to drain the queue. Stop Connect with Ctrl+C or SIGTERM. FFmpeg gets a chance to close its current file. Any final clips awaiting acknowledgment stay on disk until the next `run`. Reuse the same state and run command, without repeating pairing or camera setup. Choose durable private storage outside the source tree for any state you intend to keep.

## Configure an existing camera

Stop Connect before changing configuration. Use an unused camera ID matching `[a-z][a-z0-9_-]{0,62}`. Only add cameras belonging to the paired site.

```sh
python3 nvision-connect/connect.py --state "$state" add entrance
```

Enter the entire RTSP URL at the hidden prompt, or redirect a private file containing a single line to stdin. Use a dedicated read-only account and a trusted camera LAN. Percent-encode spaces, non-ASCII characters, quotes, backslashes and reserved characters in credentials. Connect accepts `rtsp://` over TCP and copies the first video stream. Select an H.264 or HEVC stream with regular keyframes. Audio, other tracks and input metadata are omitted. No camera settings are changed.

The CLI stores the source during `add`. Connection and decoding start on `run`. One camera can reconnect while others continue. Camera addition, pairing and a second run are locked out while Connect owns the state. Camera removal, source replacement, ONVIF discovery, transcoding and live view are outside this pilot.

## Credentials and transport

- Use one Connector state directory per site. Connect creates it with mode 0700 and checks ownership and privacy on startup. The bearer token in `identity.json` and camera URLs in `cameras.json` are **plaintext with mode 0600**. Treat the directory, backups and local recordings as confidential. Use encrypted storage if needed. The pilot has no application-level encryption at rest.
- The one-time code goes to the claim endpoint only. Both interactive prompts hide input. FFmpeg receives the camera URL via an ffconcat playlist on stdin. Its diagnostics are suppressed and Connect omits source strings and server response bodies from logs and status. Do not pass secrets on command lines.
- The Manager argument is an origin with no credentials, path prefix, query or fragment. Default HTTP is limited to literal loopback addresses and localhost. Elsewhere use HTTPS with a trusted certificate. Connect uses the system trust store and does not follow redirects. The supplied [Manager](../nvision-manager/README.md) itself listens on loopback. Keep the heartbeat interval below its 45-second offline threshold.
- After revocation obtain a fresh code for the **same site**, stop Connect, then use `pair --replace --manager URL` with the code on stdin. A code for another site may be consumed before the mismatch is known. Connect discards those credentials and preserves the original identity and queue. Never copy another site's state into this directory.

## Read the status

`status` prints JSON with `site_id`, a lock-based `running` boolean and the same camera fields as a heartbeat. A stopped connector reports `paused`. The last saved counters may lag a crash until restart rebuilds the queue.

| Field | Meaning |
| --- | --- |
| `state` | Starting, recording after local validation, offline during reconnect, error on invalid media, or paused when stopped. |
| `last_capture_ms` | Estimated end of the latest validated clip in UTC Unix milliseconds, or null before the first good clip. |
| `queued_clips`, `queued_bytes` | Closed clips still awaiting confirmation, including an active upload. |
| `dropped_clips` | Cumulative local evictions and rejected files. This count cannot measure time when no footage arrived. |

A local recording state says nothing about remote availability. Compare the Manager's archive time and heartbeat with local capture time. A growing queue indicates a delivery problem. Check connectivity, Manager capacity, authorization and uplink speed. HTTP 401 or 403 may require re-pairing. For 409 inspect the site clock and any other writer for that site. Do not manually rename queued files.

## Timing, recovery and limits

- FFmpeg closes on keyframes. ffprobe decodes each MP4 and checks for H.264 or HEVC, the leading keyframe, duration, increasing timestamps and long freezes. Clips exceeding 120 seconds, 64 MiB, the local budget per file or the validation timeout are rejected. Frame gaps above three median frame intervals, with a threshold clamped to 1–2 seconds, fail validation. This is a heuristic for ordinary surveillance feeds. Very slow or damaged streams may be rejected. The tests cannot certify uninterrupted coverage.
- Start time is estimated from local close time minus media duration. Within one capture session, keyframe timestamps preserve spacing and avoid accumulating rounding error. Connect reanchors when the wall estimate differs by over 750 ms. Network buffering, reconnects, changes to the site clock and variable final frame durations can leave gaps or overlaps. Source UTC and frame-perfect time are unavailable. A restart interrupts capture.
- A finalized filename records camera ID, start, duration and SHA-256. Files are synced and atomically renamed. Restart scans them and attempts to validate unfinished `.part` files. A broken tail is counted and discarded. Delivery alternates newer and older queued files. Only 201 and 200 release acknowledged media. Lost replies resend the original body and identity. Connection and server errors back off to 30 seconds. A recovered heartbeat can wake the uploader sooner. Individual conflicts and invalid requests wait 60 seconds while other clips proceed.
- The spool limit is shared across cameras and covers finalized media. On overflow the oldest queued file in insertion order is evicted, skipping the active upload. A newer clip can be lost if the pinned file leaves too little room. Reserve extra disk for state, filesystem overhead, in-progress files and pending validation. Each FFmpeg output file has a hard size limit of the smaller of 64 MiB and the spool budget. Keep free space above the queue limit. Disk failure can stop the service.
- At 238 kbps a 512 MiB spool holds roughly five hours for one camera or 2.5 hours for two before overhead and bitrate changes. Backfill requires spare bandwidth. There is one upload worker and no bandwidth limiter. An abrupt exit can lose an open clip. Linux parent-death signaling prevents an abandoned encoder from filling storage.

## Verification

From `nvision-connect/` run the eight synthetic tests and the optional sibling Manager trial. Both require permission to open loopback sockets. They use disposable state and do not access configured cameras.

```sh
python3 -B -m unittest -v
python3 -B smoke.py --outage 90
```

The tests cover generated H.264 and HEVC RTSP/TCP feeds, multiple cameras, timing and standalone decode, secret handling, lost acknowledgments, HTTP rejection, overflow, corrupt partial files, SIGKILL recovery and SIGTERM. The smoke trial stops the actual Manager, restarts Connect halfway through the outage, then checks capture keys, durations, hashes and decodability after recovery. It reads its own temporary Manager database for reconciliation. See [lab results](TESTS.md).
