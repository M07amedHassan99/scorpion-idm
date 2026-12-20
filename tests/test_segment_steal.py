# -*- coding: utf-8 -*-
"""A helper connection that is refused (e.g. the signed link expired) must not fail a download whose
bytes the original connection already wrote."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "native_app"))
import scorpion_qt as sq  # noqa: E402

_REAL_SLEEP = time.sleep
MB = 1024 * 1024


def _make_engine(folder: Path):
    e = sq.ScorpionNativeEngine.__new__(sq.ScorpionNativeEngine)
    e.settings = {"downloadsRoot": str(folder / "downloads"), "defaultConnections": 2, "maxConcurrent": 4,
                  "globalSpeedLimitKbps": 0, "lang": "en", "userAgent": "Scorpion-Test"}
    e.app_data = str(folder / "appdata")
    e.temp_root = str(folder / "temp")
    e.state_file = str(folder / "state.json")
    e.default_dl_root = str(folder / "downloads")
    e.downloads, e.controllers = {}, {}
    e.lock = threading.RLock()
    e.signals = Mock()
    e.rpc_port, e.rpc_alive, e.last_ext_seen = 0, False, {}
    e.bridge_token = "test-bridge-token"
    e.save_state = Mock()
    return e


class SegmentStealTests(unittest.TestCase):
    def test_range_covered_by_other_parts(self):
        item = {"segments": [
            {"startByte": 0, "currentByte": 600, "endByte": 299},     # shortened, kept writing to 599
            {"startByte": 300, "currentByte": 300, "endByte": 599},   # refused helper, wrote nothing
            {"startByte": 600, "currentByte": 700, "endByte": 999},
        ]}
        covered = sq.ScorpionNativeEngine._segment_range_covered
        self.assertTrue(covered(item, item["segments"][1]))
        self.assertFalse(covered(item, item["segments"][2]))
        item["segments"][2]["endByte"] = 699
        self.assertTrue(covered(item, item["segments"][2]))
        # Gaps are never treated as written
        item["segments"][0]["currentByte"] = 500
        self.assertFalse(covered(item, item["segments"][1]))

    def test_expired_link_on_helper_connection_still_completes(self):
        payload = os.urandom(4 * MB)
        state = {"served": 0}
        lock = threading.Lock()

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                with lock:
                    state["served"] += 1
                    allowed = state["served"] <= 2  # the link "expires" after the first two connections
                if not allowed:
                    self.send_response(403)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                start, end = map(int, self.headers["Range"][6:].split("-"))
                body = payload[start:end + 1]
                self.send_response(206)
                self.send_header("Content-Range", f"bytes {start}-{end}/{len(payload)}")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("ETag", '"v1"')
                self.end_headers()
                step = 64 * 1024
                for i in range(0, len(body), step):
                    self.wfile.write(body[i:i + step])
                    if start:  # the second part streams slowly so the first finishes and helps it
                        _REAL_SLEEP(0.03)

        srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            with tempfile.TemporaryDirectory() as td:
                e = _make_engine(Path(td))
                url = f"http://127.0.0.1:{srv.server_port}/lecture.mp4"
                it = e.add_download({"url": url, "filename": "lecture.bin", "totalSize": len(payload), "connections": 2,
                                     "supportsRange": True, "etag": '"v1"', "startImmediately": False})
                with patch.object(sq.time, "sleep", side_effect=lambda _s: _REAL_SLEEP(0.002)):
                    e.start_download(it["id"])
                    deadline = time.monotonic() + 20
                    while it["status"] in ("downloading", "connecting", "queued") and time.monotonic() < deadline:
                        _REAL_SLEEP(0.02)
                self.assertGreater(state["served"], 2, "the test must exercise a refused helper connection")
                self.assertEqual(it["status"], "completed", it.get("errorMsg"))
                self.assertEqual(Path(it["filePath"]).read_bytes(), payload)
        finally:
            srv.shutdown()
            srv.server_close()


class VideoLinkRefreshTests(unittest.TestCase):
    """The video engine gets fresh links when the old ones are refused, and keeps the bytes it has."""

    def _serve(self, payload, allowed_old):
        counts = {"old": 0, "new": 0}
        lock = threading.Lock()

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                which = "new" if self.path.startswith("/new") else "old"
                with lock:
                    counts[which] += 1
                    refused = which == "old" and counts["old"] > allowed_old
                if refused:
                    self.send_response(403)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                start, end = map(int, self.headers["Range"][6:].split("-"))
                body = payload[start:end + 1]
                self.send_response(206)
                self.send_header("Content-Range", f"bytes {start}-{end}/{len(payload)}")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("ETag", '"same-video"')
                self.end_headers()
                self.wfile.write(body)

        srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        return f"http://127.0.0.1:{srv.server_port}", counts

    def _run(self, folder, base, refresh):
        e = _make_engine(folder)
        item = {"id": "vid1", "connections": 8, "referer": "", "userAgent": "", "acceptLanguage": ""}
        ctrl = {"aborted": False, "last_bytes": 0, "last_time": time.time()}
        reqs = [{"url": base + "/old/v.mp4", "protocol": "https", "format_id": "18", "ext": "mp4",
                 "vcodec": "avc1", "acodec": "mp4a"}]
        out = str(folder / "video_out")
        with patch.object(sq.time, "sleep", side_effect=lambda _s: _REAL_SLEEP(0.002)):
            ok = e._download_video_streams_16ports(item, ctrl, reqs, out, "", False, "best", None, refresh=refresh)
        return ok, item

    def test_refused_links_are_refreshed_and_download_continues(self):
        payload = os.urandom(6 * MB)
        base, counts = self._serve(payload, allowed_old=5)  # the probe and four parts, then refused
        calls = []

        def refresh():
            calls.append(1)
            return [{"format_id": "18", "url": base + "/new/v.mp4"}]

        with tempfile.TemporaryDirectory() as td:
            ok, item = self._run(Path(td), base, refresh)
            self.assertTrue(ok)
            self.assertEqual(len(calls), 1, "one refresh serves every port")
            self.assertGreater(counts["new"], 0)
            self.assertEqual(Path(item["_videoOutput"]).read_bytes(), payload)

    def test_refresh_rejects_a_different_stream(self):
        payload = os.urandom(2 * MB)
        base, _ = self._serve(payload, allowed_old=3)
        with tempfile.TemporaryDirectory() as td:
            ok, item = self._run(Path(td), base, lambda: [{"format_id": "22", "url": base + "/new/v.mp4"}])
            self.assertFalse(ok)
            self.assertTrue(item.get("_staleLinks"), "the fallback must extract fresh links")


if __name__ == "__main__":
    unittest.main()
