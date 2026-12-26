"""Google Places Text Search for publicly shown restaurant lists.

Maps Platform 條款不允許儲存店名／評分或用 Places 內容再創作：店家資料只由程式
直接排版，不交給 AI、不寫入 DB、聊天記憶或日誌。DB 只記每日查詢次數。
"""
import sqlite3
import time
from contextlib import closing
from datetime import datetime

import aiohttp

from config import BOT_STATE_DB_PATH
from services.time_input import JST

SEARCH_URL = "https://places.googleapis.com/v1/places:searchText"
# rating／priceRange／currentOpeningHours 屬 Enterprise SKU；加欄位前先查價格。
FIELD_MASK = ",".join("places." + name for name in (
    "displayName", "googleMapsUri", "businessStatus", "rating", "userRatingCount",
    "priceRange", "currentOpeningHours.openNow", "attributions"))
LANGUAGES = ("ja", "zh-TW", "ko", "en")
MAX_RESULTS = 5
DAILY_LIMIT = 30  # 31 天最多 930 次，低於每月 1,000 次免費量。


class PlacesError(RuntimeError):
    """訊息不含金鑰或回應內容。"""


class PlacesUsage:
    def __init__(self, path=BOT_STATE_DB_PATH):
        self.path = path
        with closing(sqlite3.connect(self.path, timeout=5)) as conn, conn:
            conn.execute("CREATE TABLE IF NOT EXISTS places_usage (day TEXT PRIMARY KEY, count INTEGER NOT NULL)")

    def reserve(self, now=None):
        day = datetime.fromtimestamp(time.time() if now is None else now, JST).date().isoformat()
        with closing(sqlite3.connect(self.path, timeout=5)) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute("INSERT OR IGNORE INTO places_usage(day, count) VALUES (?, 0)", (day,))
            if not conn.execute("UPDATE places_usage SET count=count+1 WHERE day=? AND count<?", (day, DAILY_LIMIT)).rowcount:
                raise ValueError("今天的公開找店額度用完了，日本時間午夜後再來，或先用 `/吃什麼`。")


async def search_places(session, key, query, language, *, open_now=True):
    body = {"textQuery": query[:200], "languageCode": language if language in LANGUAGES else "ja", "pageSize": MAX_RESULTS}
    if open_now:
        body["openNow"] = True
    async with session.post(SEARCH_URL, json=body, headers={"X-Goog-Api-Key": key, "X-Goog-FieldMask": FIELD_MASK}) as response:
        if response.status != 200:
            raise PlacesError(f"Places API HTTP {response.status}")
        data = await response.json()
    return [place for place in data.get("places", []) if place.get("displayName", {}).get("text") and place.get("googleMapsUri", "").startswith("https://") and place.get("businessStatus", "OPERATIONAL") == "OPERATIONAL"][:MAX_RESULTS]


def price_text(price):
    start, end = price.get("startPrice", {}), price.get("endPrice", {})
    code = start.get("currencyCode") or end.get("currencyCode")
    if not code:
        return ""
    symbol = {"JPY": "¥", "TWD": "NT$", "KRW": "₩", "USD": "US$"}.get(code, code + " ")
    low = f"{int(start.get('units', 0)):,}"
    return f"{symbol}{low}–{int(end['units']):,}" if "units" in end else f"{symbol}{low} 起"


def place_line(place):
    # Escape characters that would break the masked link or its formatting.
    name = "".join("\\" + char if char in "\\[]*_~`|" else char for char in " ".join(place["displayName"]["text"].split()))
    uri = place["googleMapsUri"].replace("(", "%28").replace(")", "%29").replace(" ", "%20")
    details = []
    if "rating" in place:
        details.append(f"⭐ {place['rating']:.1f}（{place.get('userRatingCount', 0):,} 則）")
    if price := price_text(place.get("priceRange", {})):
        details.append(price)
    if "openNow" in place.get("currentOpeningHours", {}):
        details.append("🟢 營業中" if place["currentOpeningHours"]["openNow"] else "🔴 休息中")
    providers = [item["provider"] for item in place.get("attributions", []) if item.get("provider")]
    if providers:
        details.append("資料：" + "、".join(providers))
    return f"**[{name}]({uri})**" + ("\n" + "｜".join(details) if details else "")
