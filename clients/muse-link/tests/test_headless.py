"""Headless Noise worker backend: fallback semantics (default off)."""

import json
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import daemon  # noqa: E402


def wait_for(predicate, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.02)
    return False


class FakeRunner:
    """Injectable runner: mode decides the worker outcome."""

    def __init__(self, mode):
        self.mode = mode
        self.calls = []

    def run(self, job, channel, text, on_delta):
        self.calls.append((channel.chat_id, text))
        if self.mode == "pre_send":
            raise daemon.HeadlessError(
                "pre_send", "core missing", "core_missing")
        if self.mode == "post_send":
            on_delta("partial")
            raise daemon.HeadlessError(
                "post_send", "reply timeout", "reply_timeout")
        on_delta("你")
        on_delta("好")
        return "你好"


class HeadlessBridgeTest(unittest.TestCase):
    def make_bridge(self, runner):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        home = Path(tmp.name)
        (home / "channels.json").write_text(json.dumps({
            "version": 1,
            "channels": {"side-1": {
                "kind": "side_chat", "title": "支线",
                "chat_id": "chat-123", "account_id": "acct-1",
                "state": "active"}},
        }), encoding="utf-8")
        bridge = daemon.FileBridge(home, headless_runner=runner)
        return bridge, home

    def prompt(self, bridge, frames):
        bridge.handle_prompt(
            {"type": "prompt", "session": "s1", "id": "job-1",
             "text": "hello", "channel_id": "side-1"},
            frames.append)

    def test_chat_id_never_on_wire(self):
        bridge, _ = self.make_bridge(FakeRunner("ok"))
        public = bridge.public_channels()
        self.assertEqual(public, [{"channel_id": "side-1",
                                   "kind": "side_chat",
                                   "title": "支线"}])
        self.assertNotIn("chat-123", json.dumps(public))

    def test_headless_done_streams_delta(self):
        runner = FakeRunner("ok")
        bridge, home = self.make_bridge(runner)
        frames = []
        self.prompt(bridge, frames)
        self.assertTrue(wait_for(
            lambda: any(f["type"] == "done" for f in frames)))
        self.assertEqual(runner.calls, [("chat-123", "hello")])
        deltas = [f["text"] for f in frames if f["type"] == "delta"]
        self.assertEqual(deltas, ["你", "好"])
        done = [f for f in frames if f["type"] == "done"][0]
        self.assertEqual(done["text"], "你好")
        self.assertEqual(done["channel_id"], "side-1")
        # No hook inbox record was written.
        self.assertEqual(
            list((home / "channels" / "side-1" / "inbox").glob("*.json")),
            [])
        self.assertNotIn("job-1", bridge.jobs)

    def test_pre_send_failure_falls_back_to_hook(self):
        bridge, home = self.make_bridge(FakeRunner("pre_send"))
        frames = []
        self.prompt(bridge, frames)
        inbox = home / "channels" / "side-1" / "inbox"
        self.assertTrue(wait_for(lambda: list(inbox.glob("*.json"))))
        record = json.loads(
            next(inbox.glob("*.json")).read_text(encoding="utf-8"))
        self.assertEqual(record["text"], "hello")
        self.assertEqual(record["channel_id"], "side-1")
        # Job lives on as a hook job; no error frame settled it.
        self.assertIn("job-1", bridge.jobs)
        self.assertFalse(bridge.jobs["job-1"].headless)
        self.assertFalse(any(f["type"] == "error" for f in frames))

    def test_post_send_failure_never_falls_back(self):
        bridge, home = self.make_bridge(FakeRunner("post_send"))
        frames = []
        self.prompt(bridge, frames)
        self.assertTrue(wait_for(
            lambda: any(f["type"] == "error" for f in frames)))
        inbox = home / "channels" / "side-1" / "inbox"
        self.assertEqual(list(inbox.glob("*.json")), [])
        self.assertNotIn("job-1", bridge.jobs)

    def test_default_off_uses_hook(self):
        bridge, home = self.make_bridge(None)
        frames = []
        self.prompt(bridge, frames)
        inbox = home / "channels" / "side-1" / "inbox"
        self.assertEqual(len(list(inbox.glob("*.json"))), 1)

    def test_main_chat_uses_hook_even_when_enabled(self):
        runner = FakeRunner("ok")
        bridge, home = self.make_bridge(runner)
        frames = []
        bridge.handle_prompt(
            {"type": "prompt", "session": "main", "id": "job-2",
             "text": "hi"}, frames.append)
        self.assertEqual(runner.calls, [])
        self.assertEqual(len(list((home / "inbox").glob("*.json"))), 1)

    def test_runner_credential_failure_is_pre_send(self):
        def bad_credential(account_id):
            raise RuntimeError("403 headless 未开启")
        runner = daemon.HeadlessRunner(
            ["node", "worker.mjs"], bad_credential)
        channel = daemon.Channel(channel_id="side-1", chat_id="c1")
        job = daemon.Job(job_id="j", session="s", stem="j")
        with self.assertRaises(daemon.HeadlessError) as caught:
            runner.run(job, channel, "hi", lambda chunk: None)
        self.assertEqual(caught.exception.phase, "pre_send")

    def test_runner_missing_worker_is_pre_send(self):
        runner = daemon.HeadlessRunner(
            ["/nonexistent/worker-binary"],
            lambda account_id: {"cookie": "a=b"})
        channel = daemon.Channel(channel_id="side-1", chat_id="c1")
        job = daemon.Job(job_id="j", session="s", stem="j")
        with self.assertRaises(daemon.HeadlessError) as caught:
            runner.run(job, channel, "hi", lambda chunk: None)
        self.assertEqual(caught.exception.phase, "pre_send")

    def test_config_default_off(self):
        config = daemon.Config(url="wss://example.invalid/api/muse/link",
                               token="t", home=Path("/tmp"), agent="muse")
        self.assertFalse(config.headless_enabled)
        self.assertIsNone(daemon.Daemon._headless_runner(config))


if __name__ == "__main__":
    unittest.main()
