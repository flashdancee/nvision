"""Outbound v1 requests. Never follow redirects or log response bodies."""
import http.client
import ipaddress
import json
import logging
import threading
from urllib.parse import urlsplit


def endpoint(url):
    parsed = urlsplit(url)
    if (parsed.scheme not in ("http", "https") or not parsed.hostname
            or parsed.username is not None or parsed.path not in ("", "/")
            or any(c in url for c in "?#\\") or not url.isascii()
            or any(ord(c) <= 32 or ord(c) == 127 for c in url)
            or parsed.port == 0):
        raise ValueError("Expected a Manager origin")
    host = parsed.hostname
    if parsed.scheme == "http":
        # Do not resolve DNS names over cleartext, even if named localhost.
        if host == "localhost":
            host = "127.0.0.1"
        if not ipaddress.ip_address(host).is_loopback:
            raise ValueError("HTTPS required")
    return parsed.scheme, host, parsed.port


class Manager:
    def __init__(self, url, token=None):
        self.scheme, self.host, self.port = endpoint(url)
        self.token = token
        self.reconnected = threading.Event()

    def request(self, path, data, clip=None):
        connection = (http.client.HTTPSConnection if self.scheme == "https"
                      else http.client.HTTPConnection)
        client = connection(self.host, self.port, timeout=6)
        headers = {}
        if self.token:
            headers["Authorization"] = "Bearer " + self.token
        if clip:
            headers.update({"Content-Type": "video/mp4", "Content-Length": str(clip.size),
                            "X-Duration-Ms": str(clip.duration)})
        else:
            headers["Content-Type"] = "application/json"
            data = json.dumps(data).encode()
        try:
            client.request("PUT" if clip else "POST", path, data, headers)
            with client.getresponse() as response:
                if path == "/v1/claim" and response.status in (200, 201):
                    return response.status, json.loads(response.read(16385))
                return response.status, None
        except (OSError, http.client.HTTPException, ValueError):
            return 0, None
        finally:
            client.close()

    def claim(self, code):
        status, data = self.request("/v1/claim", {"code": code})
        if (not isinstance(data, dict)
                or not all(isinstance(data.get(k), str) and data[k] for k in ("site_id", "token"))
                or any(not 33 <= ord(c) <= 126 for c in data["token"])):
            raise SystemExit(f"Claim failed ({status or 'connection or response error'})")
        return data["site_id"], data["token"]

    def upload(self, clip):
        path = f"/v1/segments/{clip.camera}/{clip.start}/{clip.digest}"
        with clip.path.open("rb") as media:
            return self.request(path, media, clip)[0]

    def heartbeat(self, spool, stop, seconds):
        failure = None
        while not stop.is_set():
            status, _ = self.request("/v1/heartbeat", {"cameras": spool.snapshot()})
            if status in (200, 204):
                if failure is not None:
                    logging.info("Manager reachable again")
                    self.reconnected.set()
                    failure = None
            elif failure != status:
                logging.warning("Heartbeat failed (%s)", status or "connection error")
                failure = status
            stop.wait(seconds)

    def deliver(self, spool, stop):
        newest = True
        delay = 1
        while not stop.is_set():
            clip = spool.take(newest)
            if clip is None:
                stop.wait(0.2)
                continue
            status = self.upload(clip)
            if status in (200, 201):
                spool.release(True)
                newest = not newest
                delay = 1
            else:
                # A single conflicting clip must not block other cameras.
                conflict = status in (400, 409, 413, 415, 422)
                spool.release(False, 60 if conflict else 0)
                logging.warning("%s upload pending (%s)", clip.camera, status or "connection error")
                if not conflict:
                    # Resume promptly on a recovered heartbeat, even during a long outage.
                    for _ in range(delay * 5):
                        if stop.wait(0.2) or self.reconnected.is_set():
                            break
                    self.reconnected.clear()
                    delay = min(delay * 2, 30)
