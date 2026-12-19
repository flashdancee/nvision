# nvision

**Record H.264 and H.265 (HEVC) cameras on Linux.** Browse saved footage by capture time, check camera health and recover queued clips after an archive outage.

[Try the demo](#try-the-demo) · [Connect a camera](nvision-connect/README.md#configure-an-existing-camera) · [Manager guide](nvision-manager/README.md) · [Outage test](#simulate-an-outage) · [Protocol](CONNECTOR-API.md)

![The nvision camera wall with Main gate selected, five other views, recording count and upload queue](nvision-manager/docs/desktop.png)

The wall shows the **latest saved frame** for each camera. Select a tile to give it priority, select it again to review footage, or switch to an equal grid. The timestamps show when the clips began. The wall refreshes every five seconds while visible.

## Try the demo

Use Linux, Python 3.11+ with SQLite, and FFmpeg with ffprobe, lavfi and libx264. No camera, cloud account, GPU or frontend build is required.

```sh
git clone https://github.com/flashdancee/nvision.git
cd nvision
python3 demo.py
```

1. Open the loopback address printed in the terminal. The port changes on each run.
2. Run the displayed `cat` command in a second terminal. Paste the temporary operator key into the sign-in form.
3. Allow a few seconds for six cameras to deliver their first clips. Choose **Main gate** to play a saved clip.
4. Press **Ctrl+C** to stop both services and remove the temporary credentials and footage.

The demo encodes six AI-generated still scenes as short MP4 clips. For two moving test patterns, run `python3 demo.py --patterns`. The screenshots here come from the running UI with synthetic clips and simulated status reports. The [manual setup](nvision-connect/README.md#quick-start-with-two-synthetic-cameras) keeps state across restarts.

## Find and download footage

![Recordings view with the selected gate clip, a 19-second gap in the list and a matching break in the timeline](nvision-manager/docs/archive.png)

Choose a camera and local time to find recordings. The break in this timeline marks **19 seconds between saved clips**. A clip that arrives late appears at its original capture time. Download retrieves the original MP4, including when the browser played a converted copy.

| Camera input | What Manager stores | Browser playback |
| --- | --- | --- |
| H.264 / AVC | Original H.264 video in MP4 | Play directly in an H.264-capable browser. |
| H.265 / HEVC | Original HEVC video in MP4 | Try native playback first. If unsupported, Manager uses FFmpeg and libx264 for a temporary H.264 copy. |

Connect copies the first video stream over RTSP/TCP and omits audio. Use regular keyframes and an FFmpeg build that decodes the camera codec. Conversion takes CPU and time, particularly on large clips.

## Check a site

<table>
<tr>
<td width="70%" valign="top">

![Manager showing queued uploads for the office entry and a perimeter camera offline with two dropped clips](nvision-manager/docs/health.png)

**Camera health** · The office camera has three clips queued. The perimeter camera is offline with two drops. Compare the last local capture with the newest saved clip to see where delivery stopped.

**Managing sites** · Use the gear to pair or revoke a connector, check archive capacity or inspect the latest heartbeat. Switch sites from the bottom bar.

</td>
<td width="30%" valign="top">

![Mobile camera wall with navigation across the top and the priority camera above five other previews](nvision-manager/docs/mobile.png)

</td>
</tr>
</table>

## How it works

```mermaid
flowchart LR
  A["RTSP cameras<br/>H.264 or HEVC"] --> B["Connect<br/>FFmpeg"]
  B --> C["Local disk queue"]
  C -->|MP4 + capture time| D["Manager<br/>SQLite archive"]
  D --> E["Camera wall<br/>and playback"]
  D -.->|Commit confirmed| C
```

**Connect** validates each completed clip and queues it on local disk. If Manager goes offline, the queue survives a connector restart. A full queue can drop footage.

**Manager** pairs a site with a one-use code, verifies the uploaded video and commits the media and metadata together. Retrying a clip after a lost acknowledgment leaves one copy in the archive. Missing frames cannot be recovered from a camera that stopped recording.

## Simulate an outage

Run this independently of the demo. It creates a disposable archive and two synthetic cameras.

```sh
python3 nvision-connect/smoke.py --outage 90
```

The test stops Manager, restarts Connect halfway through the outage and restores Manager. Expect connection warnings while it is offline. The final report checks queued clips against their original times, hashes and decoded durations. [Read the test results](nvision-connect/TESTS.md).

## Deployment limits

This is a **single-operator, loopback-only pilot**. The operator key can access every site. Connector credentials and local recordings are unencrypted. There is no automatic retention or public gateway. Review [security and data handling](SECURITY.md) before connecting a test camera.

The archive runs independently of Frigate. Live streaming, object detection and Frigate timeline integration are outside this build.

[Contributing](CONTRIBUTING.md) · [MIT license](LICENSE)
