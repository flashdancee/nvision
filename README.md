# nvision

**Keep recording when the archive goes offline.** nvision is a Linux prototype for recording H.264 cameras, buffering clips locally and playing them back in a browser. Start with two generated video feeds. You don't need a camera, a cloud account or a GPU.

[Try the demo](#try-the-demo) · [Simulate an outage](#simulate-an-outage) · [Connect](nvision-connect/README.md) · [Manager](nvision-manager/README.md) · [Protocol](CONNECTOR-API.md)

![Manager showing the last capture, pending uploads, dropped clips and a playback timeline with a gap](nvision-manager/docs/desktop.png)

*Manager with synthetic footage. The capture time, last saved clip and queue tell you whether a camera has stopped or delivery is falling behind.* [Mobile view](nvision-manager/docs/mobile.png)

## Try the demo

Use a Linux machine with Python 3.11 or newer, SQLite support, FFmpeg with ffprobe, lavfi and libx264, and an H.264-capable browser. No pip packages or frontend build are required.

```sh
git clone https://github.com/flashdancee/nvision.git
cd nvision
python3 demo.py
```

1. Open the local address printed in the terminal. The port changes each run.
2. Run the displayed `cat` command in another terminal to read the temporary operator key. Paste it into the local sign-in form.
3. Select **Demo site** and either **front** or **yard**. Wait a few seconds, then select a saved clip to play it.
4. Press **Ctrl+C** in the first terminal to stop both processes and remove the demo archive and credentials.

The demo uses a temporary directory, a 256 MiB archive quota and a 64 MiB queue. Follow the [manual setup](nvision-connect/README.md#quick-start-with-two-synthetic-cameras) to keep state across restarts.

## How it works

```text
H.264 cameras or generated feeds
          │
          ▼
   Connect + FFmpeg ──► Local disk queue
                               │  MP4 uploads with original capture times
                               ▼
                        Manager + SQLite ──► Browser playback
```

**Connect** closes clips at keyframes, checks that each clip decodes, and queues it on disk. If Manager is unavailable, the queue survives a connector restart. A full queue can drop footage. Its drop counter helps you spot that loss.

**Manager** pairs each site with a single-use code. It commits media with its metadata and acknowledges duplicate uploads so a lost response can be retried. Review footage by capture time even when it arrived late. A gap during a camera or recorder outage cannot be reconstructed from missing frames.

## Simulate an outage

Run this independently of the demo. It creates its own temporary archive and two generated cameras.

```sh
python3 nvision-connect/smoke.py --outage 90
```

The test stops Manager, restarts Connect halfway through the outage and restores Manager. Expect connection warnings while it is offline. The final report counts queued clips recovered and checks unique capture times, file hashes and decoded durations. [Read the test results and limits](nvision-connect/TESTS.md).

## Deployment limits

This is a single-operator lab build. Manager listens only on loopback. Keep it private. The operator key can access every site. The connector stores credentials in local files, and recordings are unencrypted. There is no automatic retention or public access gateway. Review [security and data handling](SECURITY.md) before connecting a test camera.

The archive runs independently of Frigate. It has no live view, object detection or Frigate timeline integration. FFmpeg is installed separately.

## Contributing

Start with the [test commands](CONTRIBUTING.md) and [connector protocol](CONNECTOR-API.md). Use synthetic footage in reports and pull requests.

[MIT license](LICENSE)
