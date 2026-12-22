import json
import logging
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import aiohttp
from aiohttp import web

from cogs.youtube import YouTubeTracker
from config import DEFAULT_SETTINGS
from services.logs import BACKUPS, build_log_handler
from services.notification_state import NotificationState
from services.youtube_videos import VideosUnavailable, parse_uploads_page

CHANNEL = DEFAULT_SETTINGS["youtube_channel_id"]


def vid(number):
    return f"video{number:06d}"


def lockup(number, owner=CHANNEL, kind="LOCKUP_CONTENT_TYPE_VIDEO"):
    return {"lockupViewModel": {"contentId": vid(number), "contentType": kind, "metadata": {"lockupMetadataViewModel": {"title": {"content": f"影片{number}"}, "image": {"browseEndpoint": {"browseId": owner}}}}}}


def page(items):
    return "<script>var ytInitialData = " + json.dumps({"contents": items}) + ";</script>"


def http_error(status=503):
    return aiohttp.ClientResponseError(None, (), status=status, message="down")


class ParserTests(unittest.TestCase):
    def test_order_duplicates_foreign_and_non_video_items(self):
        legacy = {"playlistVideoRenderer": {"videoId": vid(1), "title": {"runs": [{"text": "舊版"}]}, "shortBylineText": {"browseId": CHANNEL}}}
        items = parse_uploads_page(page([lockup(3), lockup(3), lockup(9, "UCother"), lockup(8, kind="LOCKUP_CONTENT_TYPE_PLAYLIST"), legacy]), CHANNEL)
        self.assertEqual([item.id for item in items], ["yt:video:" + vid(3), "yt:video:" + vid(1)])
        self.assertEqual(items[0].link, "https://www.youtube.com/watch?v=" + vid(3))
        self.assertEqual(items[0].get("title"), "影片3")

    def test_unknown_layout_is_an_error_not_an_empty_list(self):
        for html in ("consent", "ytInitialData = broken", page([]), page([lockup(1, "UCother")])):
            with self.subTest(html=html), self.assertRaises(VideosUnavailable):
                parse_uploads_page(html, CHANNEL)


class FallbackTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        state = NotificationState(Path(self.directory.name) / "state.db")
        with patch("cogs.youtube.NotificationState", return_value=state):
            self.cog = YouTubeTracker(SimpleNamespace())
        self.settings = {**DEFAULT_SETTINGS, "youtube_posts_enabled": False}
        patcher = patch("cogs.youtube.load_settings", return_value=self.settings)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.cog.send_notification = AsyncMock()

    def source(self, numbers, rss=None):
        async def fetch(url, maximum, language=None):
            if "feeds/videos.xml" in url:
                raise rss or http_error()
            self.assertEqual(language, "ja")  # original, not auto-translated, titles
            return page([lockup(number) for number in numbers]).encode()
        self.cog.fetch_bytes = fetch

    def seed(self, numbers):
        self.cog.state.prepare(CHANNEL, "videos", [SimpleNamespace(id="yt:video:" + vid(n)) for n in numbers])

    async def check(self):
        with self.assertLogs("cogs.youtube", level="WARNING") as logs:
            result = await self.cog.check_latest_video_once()
        return result, logs

    async def test_only_videos_above_newest_known_are_sent_oldest_first(self):
        self.seed([5, 4])
        self.source([7, 6, 5, 4, 3, 2, 1])
        result, _ = await self.check()
        self.assertEqual(result["sent"], 2)
        self.assertEqual([call.args[1].id for call in self.cog.send_notification.call_args_list], ["yt:video:" + vid(6), "yt:video:" + vid(7)])
        self.assertEqual(self.cog.health["videos"]["error"], "")
        self.assertEqual((await self.cog.check_latest_video_once())["sent"], 0)

    async def test_no_known_anchor_sends_nothing_and_reports(self):
        self.seed([50])
        self.source([7, 6])
        result, _ = await self.check()
        self.assertIn("error", result)
        self.cog.send_notification.assert_not_awaited()

    async def test_cold_start_on_fallback_only_creates_baseline(self):
        self.source([2, 1])
        result, _ = await self.check()
        self.assertEqual(result["sent"], 0)
        self.assertEqual(len(self.cog.state.known_ids(CHANNEL, "videos")), 2)

    async def test_healthy_rss_never_uses_fallback(self):
        rss = '<feed xmlns="http://www.w3.org/2005/Atom"><entry><id>yt:video:a</id><title>t</title><link href="https://y/a"/><published>2026-12-22T00:00:00Z</published></entry></feed>'
        self.cog.fetch_bytes = AsyncMock(return_value=rss.encode())
        feed = await self.cog.parse_feed()
        self.assertFalse(feed.get("fallback"))
        self.cog.fetch_bytes.assert_awaited_once()

    async def test_repeated_failures_log_one_traceback_and_new_error_logs_again(self):
        self.cog.fetch_bytes = AsyncMock(side_effect=http_error())
        with self.assertLogs("cogs.youtube", level="WARNING") as logs:
            for _ in range(24):
                await self.cog.check_latest_video_once()
        self.assertEqual(sum(record.exc_info is not None for record in logs.records), 1)
        self.assertLessEqual(len(logs.records), 4)
        self.assertEqual(self.cog.health["videos"]["failures"], 24)
        self.cog.fetch_bytes.side_effect = http_error(404)
        _, logs = await self.check()
        self.assertTrue(any(record.exc_info for record in logs.records))

    async def test_large_response_header_is_accepted(self):
        async def handler(request):
            return web.Response(text="ok", headers={"X-Big": "x" * 20000})
        app = web.Application()
        app.router.add_get("/", handler)
        runner = web.AppRunner(app)
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        try:
            with patch.object(self.cog.check_new_video, "start"):
                await self.cog.cog_load()
            port = site._server.sockets[0].getsockname()[1]
            self.assertEqual(await self.cog.fetch_bytes(f"http://127.0.0.1:{port}/", 100), b"ok")
        finally:
            await self.cog.session.close()
            await runner.cleanup()


class LogTests(unittest.TestCase):
    def test_log_files_are_bounded_and_utf8(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "logs"
            handler = build_log_handler(target)
            handler.maxBytes = 200
            for index in range(100):
                handler.emit(logging.LogRecord("x", 20, "", 0, f"拉麵 {index}", None, None))
            handler.close()
            self.assertLessEqual(len(list(target.iterdir())), BACKUPS + 1)
            self.assertIn("拉麵 99", (target / "bot.log").read_text(encoding="utf-8"))
