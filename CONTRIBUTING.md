# Contributing to nvision

Run the two suites separately from the repository root. Both components have a local module named `manager.py`. Use Linux with Python 3.11+, SQLite and FFmpeg as described in the [quick start](README.md#try-the-demo). The HEVC fixtures also require libx265.

```sh
python3 -m unittest discover -s nvision-manager -v
python3 -m unittest discover -s nvision-connect -v
python3 nvision-connect/smoke.py --outage 24
```

For UI changes, run the [optional Chromium test](nvision-manager/README.md#verification). For changes to retries, upload handling or queue recovery, include the longer 90-second trial. Use a disposable, synthetic site.

Keep each pull request focused. Describe what changed, the behavior you observed and the test that covers it. Update both clients and the [protocol](CONNECTOR-API.md) together when changing the wire format. Follow the [security guide](SECURITY.md) when reporting issues.
