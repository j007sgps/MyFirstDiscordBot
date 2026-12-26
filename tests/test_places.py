import asyncio
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import cogs.food as module
from cogs.ai_chat import AIChat
from cogs.food import Food, PublicPollView
from config import DEFAULT_SETTINGS
from services.food_function import FIND_RESTAURANTS
from services.memory import MemoryStore
from services.places import DAILY_LIMIT, FIELD_MASK, PlacesError, PlacesUsage, place_line, search_places

PLACE = {"displayName": {"text": "らぁ麺 [本店]"}, "googleMapsUri": "https://maps.google.com/?cid=1", "rating": 4.3, "userRatingCount": 3667, "currentOpeningHours": {"openNow": True}, "priceRange": {"startPrice": {"currencyCode": "JPY", "units": "1000"}, "endPrice": {"currencyCode": "JPY", "units": "2000"}}}
ARGS = {"query": "新宿 ラーメン", "language": "ja", "place": "新宿", "craving": "拉麵", "opening": "出發啦！"}


def session(status=200, data=None):
    response = SimpleNamespace(status=status, json=AsyncMock(return_value=data or {}))
    class Context:
        async def __aenter__(self):
            return response
        async def __aexit__(self, *args):
            pass
    return SimpleNamespace(post=Mock(return_value=Context()), close=AsyncMock())


class PlacesServiceTests(unittest.IsolatedAsyncioTestCase):
    async def test_request_and_closed_or_incomplete_places_filtered(self):
        client = session(data={"places": [PLACE, {**PLACE, "businessStatus": "CLOSED_PERMANENTLY"}, {**PLACE, "googleMapsUri": ""}]})
        self.assertEqual(await search_places(client, "key", "新宿 ラーメン", "xx"), [PLACE])
        call = client.post.call_args.kwargs
        self.assertEqual(call["json"], {"textQuery": "新宿 ラーメン", "languageCode": "ja", "pageSize": 5, "openNow": True})
        self.assertEqual(call["headers"]["X-Goog-FieldMask"], FIELD_MASK)
        client_future = session(data={"places": [PLACE]})
        await search_places(client_future, "key", "新宿 ラーメン", "ja", open_now=False)
        self.assertEqual(client_future.post.call_args.kwargs["json"], {"textQuery": "新宿 ラーメン", "languageCode": "ja", "pageSize": 5})
        with self.assertRaises(PlacesError) as caught:
            await search_places(session(status=403), "secret-key", "q", "ja")
        self.assertNotIn("secret-key", str(caught.exception))

    def test_line_formatting_and_missing_fields(self):
        self.assertEqual(place_line(PLACE), "**[らぁ麺 \\[本店\\]](https://maps.google.com/?cid=1)**\n⭐ 4.3（3,667 則）｜¥1,000–2,000｜🟢 營業中")
        self.assertIn("⭐ 4.0（", place_line({**PLACE, "rating": 4}))
        self.assertEqual(place_line({key: PLACE[key] for key in ("displayName", "googleMapsUri")}), "**[らぁ麺 \\[本店\\]](https://maps.google.com/?cid=1)**")

    def test_daily_limit_survives_restart_and_resets(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "state.db"
            for _ in range(DAILY_LIMIT):
                PlacesUsage(path).reserve(1_000_000)
            with self.assertRaises(ValueError):
                PlacesUsage(path).reserve(1_000_000)
            PlacesUsage(path).reserve(1_000_000 + 86400)


class ChatSearchTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        root = Path(self.directory.name)
        self.user = SimpleNamespace(id=99)
        self.cogs = {}
        bot = SimpleNamespace(user=self.user, get_cog=self.cogs.get, get_channel=lambda _: None, get_user=lambda _: None, add_view=Mock())
        self.food = Food(bot)
        self.food.places_key, self.food.session = "key", object()
        self.food.public_view = PublicPollView(self.food)
        self.food.usage = PlacesUsage(root / "state.db")
        with patch("cogs.ai_chat.MemoryStore", return_value=MemoryStore(root / "chat.db")), patch("cogs.ai_chat.os.getenv", return_value=None):
            self.ai = AIChat(bot)
        self.addAsyncCleanup(self.ai.cog_unload)
        self.ai.send_chunked_reply = AsyncMock()
        self.ai.get_persona_for_channel = lambda _: ("persona", "")
        self.cogs["Food"] = self.food

    def answer(self, args=ARGS):
        return SimpleNamespace(text=None, function_calls=[SimpleNamespace(name="find_restaurants", args=args)])

    def message(self):
        class Typing:
            async def __aenter__(self):
                pass
            async def __aexit__(self, *args):
                pass
        return SimpleNamespace(author=SimpleNamespace(id=10, display_name="name", bot=False), mentions=[self.user], mention_everyone=False, role_mentions=[], content="<@99> 我人在新宿想吃拉麵", attachments=[], channel=SimpleNamespace(id=1, typing=Typing), reply=AsyncMock())

    async def test_mention_posts_public_list_and_memory_has_no_places_content(self):
        self.ai.generate = AsyncMock(return_value=self.answer())
        message = self.message()
        with patch.object(module, "search_places", AsyncMock(return_value=[PLACE])) as search:
            await self.ai.on_message(message)
        self.assertEqual(self.ai.generate.call_args.kwargs["functions"], [FIND_RESTAURANTS])
        self.assertIn("open_now", FIND_RESTAURANTS.parameters_json_schema["required"])
        self.assertEqual(search.call_args.args[2:], ("新宿 ラーメン", "ja"))
        self.assertEqual(search.call_args.kwargs, {"open_now": True})
        call = message.reply.call_args
        self.assertEqual(call.args[0], "出發啦！")
        self.assertTrue(call.kwargs["embed"].description.startswith("**Google Maps**"))
        self.assertIn("らぁ麺", call.kwargs["embed"].description)
        self.assertIsInstance(call.kwargs["view"], PublicPollView)
        self.assertFalse(call.kwargs["allowed_mentions"].users)
        stored = str(self.ai.get_memory_with_ids(1, 10))
        self.assertIn("出發啦", stored)
        self.assertNotIn("らぁ麺", stored)
        self.assertNotIn("maps.google", stored)

    async def test_failures_reply_plainly_without_list_or_memory(self):
        cases = [([], None), (None, PlacesError("Places API HTTP 500")), (None, asyncio.TimeoutError())]
        for result, error in cases:
            self.food.last_places.clear()
            self.ai.send_chunked_reply.reset_mock()
            self.ai.generate = AsyncMock(return_value=self.answer())
            message = self.message()
            with patch.object(module, "search_places", AsyncMock(return_value=result, side_effect=error)), patch.object(module.log, "exception"):
                await self.ai.on_message(message)
            message.reply.assert_not_awaited()
            self.ai.send_chunked_reply.assert_awaited_once()
        self.assertEqual(self.ai.get_memory_with_ids(1, 10), [])

    async def test_cooldown_and_blank_query_never_call_api(self):
        with patch.object(module, "search_places", AsyncMock(return_value=[PLACE])) as search:
            with self.assertRaises(ValueError):
                await self.food.find_for_chat(1, {**ARGS, "query": " "})
            await self.food.find_for_chat(1, ARGS)
            with self.assertRaises(ValueError):
                await self.food.find_for_chat(1, ARGS)
            await self.food.find_for_chat(2, ARGS)
        self.assertEqual(search.await_count, 2)

    async def test_open_now_false_string_and_empty_messages_without_retry(self):
        with patch.object(module, "search_places", AsyncMock(return_value=[PLACE])) as search:
            await self.food.find_for_chat(1, {**ARGS, "open_now": False})
            self.assertEqual(search.call_args.kwargs, {"open_now": False})
            await self.food.find_for_chat(2, {**ARGS, "open_now": "false"})
            self.assertEqual(search.call_args.kwargs, {"open_now": False})
            await self.food.find_for_chat(3, {**ARGS, "open_now": True})
            self.assertEqual(search.call_args.kwargs, {"open_now": True})
        self.assertEqual(search.await_count, 3)

        with patch.object(module, "search_places", AsyncMock(return_value=[])) as search:
            with self.assertRaises(ValueError) as open_err:
                await self.food.find_for_chat(4, {**ARGS, "open_now": True})
            self.assertIn("正在營業", str(open_err.exception))
            with self.assertRaises(ValueError) as any_err:
                await self.food.find_for_chat(5, {**ARGS, "open_now": False})
            self.assertNotIn("正在營業", str(any_err.exception))
        self.assertEqual(search.await_count, 2)

    async def test_without_places_key_chat_is_unchanged(self):
        self.food.places_key = ""
        self.ai.generate = AsyncMock(return_value=SimpleNamespace(text="hi"))
        await self.ai.on_message(self.message())
        self.assertEqual(self.ai.generate.call_args.kwargs, {})
        self.assertEqual(self.ai.send_chunked_reply.call_args.args[1], "hi")

    async def test_public_button_is_persistent_and_opens_blank_form(self):
        view = PublicPollView(self.food)
        self.assertTrue(view.is_persistent())
        interaction = SimpleNamespace(response=SimpleNamespace(send_modal=AsyncMock()))
        await view.children[0].callback(interaction)
        self.assertIsNone(interaction.response.send_modal.call_args.args[0].options.default)

    async def test_generate_combines_function_and_search_and_accepts_call_without_text(self):
        call = AsyncMock(return_value=self.answer())
        self.ai.client = SimpleNamespace(aio=SimpleNamespace(models=SimpleNamespace(generate_content=call), aclose=AsyncMock()), close=lambda: None)
        for search in (True, False):
            with patch("cogs.ai_chat.load_settings", return_value={**DEFAULT_SETTINGS, "ai_search_enabled": search}):
                await self.ai.generate("p", "m", functions=[FIND_RESTAURANTS])
            config = call.call_args.kwargs["config"]
            self.assertEqual(len(config.tools), 2 if search else 1)
            self.assertEqual(bool(config.tool_config), search)
            self.assertTrue(config.automatic_function_calling.disable)
