"""Function declaration that lets chat decide when to look up restaurants."""
from google.genai import types

from services.places import LANGUAGES

FIND_RESTAURANTS = types.FunctionDeclaration(
    name="find_restaurants",
    description=(
        "在頻道公開顯示 Google Maps 店家清單。使用者現在想找地方吃喝、要你推薦或查詢實際店家，而且已知道地點時呼叫；"
        "地點可從近期對話得知。每次要找店都必須重新呼叫，不可只用文字說已經查好，也不可自己列出店名。"
        "只是閒聊食物、回憶吃過什麼或問做法時不要呼叫。不知道地點時不要呼叫，用角色語氣反問在哪裡。"),
    parameters_json_schema={
        "type": "object",
        "properties": {
            "query": {"type": "string", "description": "Google Maps 搜尋詞，含地點與想吃的東西，用當地語言；日本用日文，例如「新宿 ラーメン」"},
            "language": {"type": "string", "enum": list(LANGUAGES), "description": "地點當地的語言；日本 ja，台灣 zh-TW，其他地區 en"},
            "place": {"type": "string", "description": "地點，繁體中文，例如 新宿"},
            "craving": {"type": "string", "description": "想吃的東西，繁體中文，例如 拉麵；沒指定填 美食"},
            "opening": {"type": "string", "description": "用你的角色語氣寫一句繁體中文開場白，60 字內，不可提到店名或店家資訊"},
        },
        "required": ["query", "language", "place", "craving", "opening"],
    },
)
