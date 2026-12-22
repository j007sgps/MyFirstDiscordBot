import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from google.genai import types

import cogs.food as module
from cogs.ai_chat import AIChat
from cogs.food import Food, FoodView, maps_sources, result_pages
from config import DEFAULT_SETTINGS


def answer(chunks, text="**一蘭**：好吃"):
    return SimpleNamespace(text=text, candidates=[SimpleNamespace(grounding_metadata=types.GroundingMetadata(grounding_chunks=[
        types.GroundingChunk(maps=types.GroundingChunkMaps(title=title, uri=uri)) for title, uri in chunks]))])


class FoodTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.ai = SimpleNamespace(client=object(), get_persona_for_channel=Mock(return_value=("人格", "")), generate=AsyncMock(return_value=answer([("一蘭 - Google Maps", "https://maps.google.com/?cid=1")])))
        self.community = SimpleNamespace(begin=AsyncMock(return_value=True), publish=AsyncMock(), store=SimpleNamespace(create_board=Mock(return_value=7)))
        self.cogs = {"AIChat": self.ai, "Community": self.community}
        self.cog = Food(SimpleNamespace(get_cog=self.cogs.get))

    def interaction(self, user=4):
        return SimpleNamespace(guild_id=1, channel_id=2, user=SimpleNamespace(id=user), response=SimpleNamespace(defer=AsyncMock(), send_modal=AsyncMock(), is_done=Mock(return_value=True)), followup=SimpleNamespace(send=AsyncMock()))

    async def eat(self, interaction, place="新宿", craving="拉麵"):
        await self.cog.eat.callback(self.cog, interaction, place, craving)
        return interaction.followup.send.call_args_list

    async def test_result_is_private_verbatim_and_followed_by_sources(self):
        interaction = self.interaction()
        calls = await self.eat(interaction)
        interaction.response.defer.assert_awaited_once_with(ephemeral=True, thinking=True)
        self.assertEqual(len(calls), 1)
        self.assertTrue(calls[0].kwargs["ephemeral"])
        self.assertIsInstance(calls[0].kwargs["view"], FoodView)
        self.assertEqual(calls[0].kwargs["embed"].description, "**一蘭**：好吃\n\n**Google Maps**\n- [一蘭 - Google Maps](https://maps.google.com/?cid=1)")
        self.assertEqual(self.ai.generate.call_args.kwargs, {"enable_search": False, "enable_maps": True})

    async def test_ungrounded_or_failed_answer_never_shows_shops(self):
        for result in (answer([]), SimpleNamespace(text="**假店**", candidates=None), RuntimeError("secret")):
            self.cog.last_used.clear()
            self.ai.generate.side_effect = [result]
            with patch.object(module.log, "exception"):
                calls = await self.eat(self.interaction())
            self.assertNotIn("embed", calls[0].kwargs)
            self.assertNotIn("假店", calls[0].args[0])
            self.assertNotIn("secret", calls[0].args[0])

    async def test_missing_ai_and_blank_place_do_not_consume_quota(self):
        await self.eat(self.interaction(), place="  ")
        self.cogs["AIChat"] = None
        await self.eat(self.interaction())
        self.assertEqual(self.cog.used_today, 0)
        self.ai.generate.assert_not_awaited()

    async def test_cooldown_is_per_user_and_daily_limit_resets(self):
        await self.eat(self.interaction())
        await self.eat(self.interaction())
        await self.eat(self.interaction(user=5))
        self.assertEqual(self.ai.generate.await_count, 2)
        cog = Food(None)
        for user in range(module.DAILY_LIMIT):
            cog.reserve(user, now=1_000_000)
        with self.assertRaises(ValueError):
            cog.reserve(999, now=1_000_000)
        cog.reserve(999, now=1_000_000 + 86400)
        self.assertEqual(cog.used_today, 1)

    def test_sources_deduplicate_escape_and_pages_never_cut_links(self):
        sources = maps_sources(answer([("A [x]", "https://m/(1)"), ("A [x]", "https://m/(1)"), ("bad", "javascript:1"), ("none", None)]))
        self.assertEqual(sources, [("A [x]", "https://m/(1)")])
        self.assertIn("- [A \\[x\\]](https://m/%281%29)", result_pages("hi", sources)[0])
        many = [("😀" * 40, f"https://m/{index}/" + "x" * 300) for index in range(40)]
        pages = result_pages("😀" * 1900, many)
        self.assertGreater(len(pages), 1)
        self.assertEqual("\n".join(pages).count("- ["), 40)
        for page in pages:
            self.assertLessEqual(len(page.encode("utf-16-le")) // 2, 4096)
            self.assertEqual(page.count("- ["), page.count(")"))

    async def test_poll_modal_starts_without_shops_and_uses_typed_names(self):
        interaction = self.interaction()
        view = FoodView(self.cog, "新" * 100)
        await view.children[0].callback(interaction)
        modal = interaction.response.send_modal.call_args.args[0]
        self.assertIsNone(modal.options.default)
        modal.to_dict()
        modal.question._value, modal.options._value, modal.deadline._value = "吃哪間", "一蘭\n\n 二郎 ", "1小時"
        await modal.on_submit(interaction)
        args = self.community.store.create_board.call_args
        self.assertEqual(args.args[:6], ("poll", 1, 2, 4, "吃哪間", args.args[5]))
        self.assertEqual(args.kwargs["options"], ["一蘭", "二郎"])
        self.community.publish.assert_awaited_once_with(interaction, 7)
        self.community.store.create_board.reset_mock()
        modal.options._value = "只有一間"
        await modal.on_submit(interaction)
        self.community.store.create_board.assert_not_called()

    async def test_real_generate_enables_only_maps_even_when_search_is_on(self):
        call = AsyncMock(return_value=answer([]))
        ai = AIChat.__new__(AIChat)
        ai.client = SimpleNamespace(aio=SimpleNamespace(models=SimpleNamespace(generate_content=call)))
        ai.request_slots = asyncio.Semaphore(1)
        with patch("cogs.ai_chat.load_settings", return_value={**DEFAULT_SETTINGS, "ai_search_enabled": True}):
            await ai.generate("p", "m", enable_search=False, enable_maps=True)
        tools = call.call_args.kwargs["config"].tools
        self.assertEqual(len(tools), 1)
        self.assertIsNotNone(tools[0].google_maps)


if __name__ == "__main__":
    unittest.main()
