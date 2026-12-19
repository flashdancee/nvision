# nvision pilot connector protocol v1

Local lab protocol. JSON uses UTF-8. Base URL example `http://127.0.0.1:8787`. Use HTTPS with certificate validation off loopback. No query secrets, URLs, camera addresses or raw media in JSON. Times are Unix milliseconds UTC. Camera IDs are local to a site and match `[a-z][a-z0-9_-]{0,62}`. One active connector per site for this pilot.

## Claim

`POST /v1/claim` with JSON `{"code":"..."}` from a short-lived single-use code. A successful 200 or 201 returns `{"site_id":"...","token":"..."}`. Store the opaque bearer token privately. It identifies one site. Use `Authorization: Bearer <token>` on the two operations below. Revoke lost credentials and pair again.

## Heartbeat

`POST /v1/heartbeat` with JSON, returning 200 or 204.

~~~json
{"cameras":[{"id":"front","state":"recording","last_capture_ms":1797302465000,"queued_bytes":1400000,"queued_clips":3,"dropped_clips":0}]}
~~~

Send all configured cameras. State is one of `starting`, `recording`, `offline`, `paused`, `error`. Last capture may be null. Queued and dropped counters are nonnegative integers. The server records receive time independently. An upload in progress can still appear in the queue.

## Segment

`PUT /v1/segments/{camera_id}/{start_ms}/{sha256}` with raw MP4 bytes, `Content-Type: video/mp4`, exact `Content-Length` and integer `X-Duration-Ms` (1 to 120000). Lowercase hex SHA-256 of the body. Start is original capture time, independent of upload time. One self-contained video clip per request, up to 64 MiB. Send exactly one video stream encoded as H.264 (AVC) or H.265 (HEVC), without audio or other tracks. Upgrade both components before using HEVC with older H.264-only builds. A heartbeat is not a prerequisite. The server takes site identity only from the token.

201 means committed and 200 means an identical clip was already committed. Only these acknowledge delivery. Conflict at same site/camera/start with different content or duration returns 409. Invalid token returns 401 or 403. Other non-success responses, timeouts and disconnects leave the clip queued subject to local capacity limits. Retry with backoff. The manager must never overwrite another camera's or site's footage. Uploaded files form a separate archive for now.
