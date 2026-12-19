# Connect lab results

16 December 2026 · Linux · Python 3.14.10 · FFmpeg and ffprobe n9.1

Run the [verification commands](README.md#verification) using the same Python environment as the connector. The source also passed the Python 3.11 grammar check. Only Python 3.14 was available for runtime testing.

## Automated checks

All seven tests passed with local FFmpeg and loopback fixtures.

| Scenario | Result |
| --- | --- |
| RTSP/TCP and demo cameras together | Generated 704×480 H.264 RTP packets at 3 fps over interleaved TCP. The first full RTSP clips lasted 4,000 and 2,000 ms. Every frame timestamp matched its expected position within 1 ms. Each clip decoded independently. |
| Private state and transport | The CLI rejected invalid camera IDs, playlist injection, non-loopback HTTP and credentials in Manager origins. Checked file modes, FFmpeg child arguments, status, logs, heartbeats and media for synthetic secret markers. |
| Acknowledgment and retry | The receiver discarded its first response after accepting the body. A retry used the same path and payload and received 200. Simulated disconnects, 204, redirects, invalid credentials, conflicts, invalid media and a full Manager retained the file. |
| Credential rotation | A different site claim left the existing identity untouched. A replacement for the same site updated the stored credential. |
| Crash with rejected credentials | Killed the connector while the receiver returned 401. Restart delivered the same queued path and bytes. A subsequent SIGTERM finished within the 15-second test limit. |
| Spool recovery and pressure | Recovered two closed partial files, rejected a corrupt tail and evicted an unpinned clip when the two-file budget filled. Drop counts survived reconstruction. |
| Frozen timeline | Rejected an otherwise decodable MP4 with a four-second presentation timestamp jump. |

The synthetic RTSP fixture exposed an initial overlap caused by startup buffering. Limiting analysis in both the concat and nested RTSP demuxers corrected that case. A separate variable-cadence synthetic check showed small differences between packet-derived durations and keyframe spacing. Connect now uses the segmenter's keyframe times within a session.

## Two-camera outage and offline restart

The initial 90-second trial used the sibling Manager and two demo cameras. The Manager had committed two clips before shutdown. Connect restarted offline with 32 queued clips. The queue grew to 60 by Manager restoration. Every one of those 60 camera IDs, capture times, durations and digests appeared in the recovered archive. No local drops were reported.

The trial verified 68 unique archived clips including concurrent capture during recovery. Each stored body matched its SHA-256 and decoded with the declared duration. Four clips closed around final shutdown remained in the disposable local queue. The trial then removed both sets of temporary data. Totals can vary with shutdown and recovery timing.

## Repeat run on 18 December 2026

The 90-second outage test recovered all 60 clips queued at reconnect. Connect restarted offline with 32 queued clips. Manager held 70 distinct verified clips by the end of the run. Two more clips closed at final shutdown and remained local until the disposable test directory was removed. Both Python suites passed (20 tests total). The Chromium test exercised sign-in, playback, site switching, revocation and layout changes with synthetic media.

## Camera wall and HEVC verification · 18 December 2026

All eight Connect tests and 14 Manager tests passed. A synthetic 704×480 HEVC stream at 3 fps over interleaved RTSP/TCP produced independently decodable HEVC clips. Manager accepted a synthetic HEVC MP4, returned the original bytes on download and produced a JPEG preview and H.264 playback copy. The tested Chromium installation used automatic H.264 conversion for HEVC. The browser test also forced the unsupported-codec branch and compared the downloaded file with the original.

The 90-second trial with this build recovered all 60 queued clips. The archive contained 68 verified clips. Four final clips remained locally queued at shutdown.

## Scope

These checks cover capture, local persistence, loopback HTTP, recovery and decoding. They do not cover WAN performance, public deployment, off-site TLS infrastructure, long-term clock drift, hardware power loss, filesystem failure, production retention or a merged Frigate timeline. No browser playback or production capacity claim follows from a successful decode.
