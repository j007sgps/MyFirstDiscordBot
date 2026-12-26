import asyncio
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from cogs.ai_chat import AIChat, SUMMARY_INSTRUCTION, format_jst_timestamp
from config import DEFAULT_SETTINGS
from services.memory import MemoryStore
from services.messages import split_message


class Typing:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        pass


class AITests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        memory = MemoryStore(Path(self.directory.name) / "chat.db")
        self.user = SimpleNamespace(id=99)
        self.bot = SimpleNamespace(user=self.user, get_channel=lambda _: None, get_user=lambda _: None, get_cog=lambda _: None)
        with patch("cogs.ai_chat.MemoryStore", return_value=memory), patch("cogs.ai_chat.os.getenv", return_value=None):
            self.cog = AIChat(self.bot)
        self.cog.send_chunked_reply = AsyncMock()
        self.addAsyncCleanup(self.cog.cog_unload)

    def message(self, text="<@!99> hello", author_bot=False, attachments=None):
        return SimpleNamespace(author=SimpleNamespace(id=10, display_name="name", bot=author_bot), mentions=[self.user], mention_everyone=False, role_mentions=[], content=text, attachments=attachments or [], channel=SimpleNamespace(id=1, typing=Typing))

    async def test_mention_format_bot_filter_failed_and_empty_turns(self):
        self.cog.generate = AsyncMock(return_value=SimpleNamespace(text="reply"))
        self.cog.get_persona_for_channel = lambda _: ("persona", "")
        await self.cog.on_message(self.message())
        prompt = self.cog.generate.call_args.args[1][0]
        self.assertIn("hello", prompt)
        self.assertNotIn("<@!99>", prompt)
        self.assertEqual([row[2] for row in self.cog.memory.recent(1)], ["hello", "reply"])
        self.cog.generate.reset_mock()
        await self.cog.on_message(self.message(author_bot=True))
        await self.cog.on_message(self.message("<@99>"))
        self.cog.generate.assert_not_awaited()
        self.cog.generate.side_effect = RuntimeError("failed")
        with self.assertLogs("cogs.ai_chat", level="ERROR"):
            await self.cog.on_message(self.message())
        self.assertEqual(len(self.cog.memory.recent(1)), 2)

    async def test_only_non_image_attachment_never_reaches_model(self):
        self.cog.generate = AsyncMock()
        await self.cog.on_message(self.message("<@99>", attachments=[SimpleNamespace(content_type="application/pdf", size=1)]))
        self.cog.generate.assert_not_awaited()
        self.assertEqual(self.cog.memory.recent(1), [])

    async def test_same_channel_turns_remain_ordered_while_generation_is_async(self):
        active = 0
        maximum = 0
        async def generate(*args, **kwargs):
            nonlocal active, maximum
            active += 1
            maximum = max(maximum, active)
            await asyncio.sleep(0.01)
            active -= 1
            return SimpleNamespace(text="reply")
        self.cog.generate = generate
        self.cog.get_persona_for_channel = lambda _: ("persona", "")
        await asyncio.gather(self.cog.on_message(self.message("<@99> first")), self.cog.on_message(self.message("<@99> second")))
        self.assertEqual(maximum, 1)
        self.assertEqual([row[2] for row in self.cog.memory.recent(1)], ["first", "reply", "second", "reply"])

    async def test_summary_failure_retains_all_rows_and_recovery_catches_up(self):
        for index in range(85):
            self.cog.memory.add(1, 10, f"turn {index}")
        self.cog.generate = AsyncMock(side_effect=RuntimeError("offline"))
        with self.assertLogs("cogs.ai_chat", level="ERROR"):
            await self.cog.compress_memory(1)
        self.assertEqual(len(self.cog.memory.recent(1, 100)), 85)
        self.cog.generate = AsyncMock(return_value=SimpleNamespace(text="summary"))
        await self.cog.compress_memory(1)
        self.assertEqual([row[2] for row in self.cog.memory.recent(1, 100)], [f"turn {index}" for index in range(60, 85)])
        self.assertEqual(self.cog.generate.await_count, 2)
        for call in self.cog.generate.call_args_list:
            self.assertEqual(call.args[0], SUMMARY_INSTRUCTION)
            self.assertFalse(call.kwargs["enable_search"])

    async def test_actual_generate_uses_async_sdk_search_switch_and_empty_guard(self):
        model_call = AsyncMock(return_value=SimpleNamespace(text="answer"))
        self.cog.client = SimpleNamespace(aio=SimpleNamespace(models=SimpleNamespace(generate_content=model_call), aclose=AsyncMock()), close=lambda: None)
        settings = DEFAULT_SETTINGS.copy()
        with patch("cogs.ai_chat.load_settings", return_value=settings):
            await self.cog.generate("persona", "message")
            self.assertEqual(model_call.call_args.kwargs["model"], "gemini-helium")
            self.assertIsNone(model_call.call_args.kwargs["config"].tools)
            self.assertEqual(model_call.call_args.kwargs["config"].thinking_config.thinking_level.value, "LOW")
            settings["ai_search_enabled"] = True
            await self.cog.generate("persona", "message")
            self.assertEqual(len(model_call.call_args.kwargs["config"].tools), 1)
            model_call.return_value = SimpleNamespace(text=None)
            with self.assertRaises(ValueError):
                await self.cog.generate("persona", "message")

    async def test_display_name_persists_in_db_after_cache_miss(self):
        self.cog.generate = AsyncMock(return_value=SimpleNamespace(text="reply"))
        self.cog.get_persona_for_channel = lambda _: ("persona", "")
        await self.cog.on_message(self.message("<@99> 安安"))
        # Simulate restart where guild/user caches are empty.
        self.cog.bot.get_channel = lambda _: None
        self.cog.bot.get_user = lambda _: None
        self.assertEqual(self.cog.resolve_display_name(1, 10), "name")
        line = self.cog.format_history_lines(1, self.cog.memory.recent(1))
        self.assertIn("[name / ID:10]: 安安", line)
        self.assertIn("[Bot / ID:99]: reply", line)

    async def test_compression_does_not_block_chat_or_clear_and_aborts_stale_commit(self):
        for index in range(30):
            self.cog.memory.add(1, 10, f"turn {index}")
        started = asyncio.Event()
        release = asyncio.Event()

        async def slow_generate(instruction, contents, enable_search=True):
            if instruction == SUMMARY_INSTRUCTION:
                started.set()
                await release.wait()
                return SimpleNamespace(text="stale summary")
            return SimpleNamespace(text="live reply")

        self.cog.generate = slow_generate
        self.cog.get_persona_for_channel = lambda _: ("persona", "")
        comp_task = asyncio.create_task(self.cog.compress_memory(1))
        await started.wait()
        # Chat must complete even while compression is awaiting Gemini API.
        await asyncio.wait_for(self.cog.on_message(self.message("<@99> 同時聊天")), timeout=1.0)
        self.assertEqual(self.cog.memory.recent(1)[-1][2], "live reply")
        # Clear must also complete immediately and invalidate the in-flight summary commit.
        await asyncio.wait_for(self.cog.clear_channel_memory(1), timeout=1.0)
        release.set()
        await comp_task
        self.assertEqual(self.cog.memory.summary(1), "")
        self.assertEqual(self.cog.memory.recent(1), [])

    async def test_image_mime_normalization_and_unsupported_image_rejection(self):
        self.cog.generate = AsyncMock(return_value=SimpleNamespace(text="nice pic"))
        self.cog.get_persona_for_channel = lambda _: ("persona", "")
        png = SimpleNamespace(content_type="image/png; charset=binary", size=4, read=AsyncMock(return_value=b"\x89PNG"))
        await self.cog.on_message(self.message("<@99> 看這張", attachments=[png]))
        parts = self.cog.generate.call_args.args[1]
        self.assertEqual(parts[1].inline_data.mime_type, "image/png")

        self.cog.generate.reset_mock()
        for bad_mime in ("image/gif", "image/svg+xml"):
            bad = SimpleNamespace(content_type=bad_mime, size=4, read=AsyncMock(return_value=b"data"))
            await self.cog.on_message(self.message("<@99> 看動圖", attachments=[bad]))
        self.cog.generate.assert_not_awaited()

    async def test_jst_timestamps_included_in_chat_prompt_and_formatting(self):
        self.assertEqual(format_jst_timestamp("2026-12-23 03:18:07"), "2026-12-23 12:18")
        self.assertEqual(format_jst_timestamp(None), "")
        self.assertEqual(format_jst_timestamp("invalid"), "")
        with self.cog.memory.connect() as conn:
            conn.execute("INSERT INTO history(channel_id, user_id, message, timestamp) VALUES (1, 10, 'old shibuya', '2026-12-23 03:18:07')")
            conn.execute("INSERT INTO history(channel_id, user_id, message, timestamp) VALUES (1, NULL, 'legacy line', '2026-12-22 01:00:00')")
        ts_rows = self.cog.memory.recent_with_timestamps(1)
        formatted = self.cog.format_history_lines(1, ts_rows)
        self.assertIn("[2026-12-23 12:18] [使用者10 / ID:10]: old shibuya", formatted)
        self.assertIn("[2026-12-22 10:00] legacy line", formatted)
        plain = self.cog.format_history_lines(1, self.cog.memory.recent(1))
        self.assertNotIn("[2026-12-23 12:18]", plain)
        self.cog.generate = AsyncMock(return_value=SimpleNamespace(text="reply"))
        self.cog.get_persona_for_channel = lambda _: ("persona", "")
        await self.cog.on_message(self.message("<@99> 我也要吃便當"))
        prompt = self.cog.generate.call_args.args[1][0]
        self.assertIn("【現在時間】", prompt)
        self.assertIn("JST", prompt)
        self.assertIn("【近期對話（日本時間）】", prompt)
        self.assertIn("[2026-12-23 12:18] [使用者10 / ID:10]: old shibuya", prompt)


class MessageTests(unittest.TestCase):
    def test_long_emoji_and_whitespace_never_overflow_or_hang(self):
        text = "😀" * 3000
        chunks = split_message(text)
        self.assertEqual("".join(chunks), text)
        self.assertTrue(all(len(chunk.encode("utf-16-le")) // 2 <= 1900 for chunk in chunks))
        self.assertEqual(split_message(" " * 4000), ["這次沒有取得可顯示的內容，請稍後再試。"])
        chunks = split_message("\n" + "a" * 5000)
        self.assertEqual("".join(chunks), "a" * 5000)
