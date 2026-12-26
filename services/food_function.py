"""Function declaration that lets chat decide when to look up restaurants."""
from google.genai import types

from services.places import LANGUAGES

FIND_RESTAURANTS = types.FunctionDeclaration(
    name="find_restaurants",
    description=(
        "在頻道公開顯示 Google Maps 店家清單。只有在使用者明確要求推薦、尋找或查詢實際店家／餐廳，而且已確定地點時才呼叫。"
        "地點必須來自這則訊息，或是同一次近期對話（約 2 小時內、同一天）剛提到的地點；"
        "超過數小時或跨天的舊對話地點不可沿用，必須視為不知道地點。"
        "單純閒聊食物、接話喊想吃（例如「我也要吃便當」「好想吃拉麵」）、回憶吃過什麼或問做法時，絕對不要呼叫，直接正常聊天即可。"
        "若使用者明確要你找店但不知道現在地點，也不要呼叫，用角色語氣反問在哪裡。"
        "每次真的要找店都必須重新呼叫，不可只用文字說已經查好，也不可自己列出店名。"),
    parameters_json_schema={
        "type": "object",
        "properties": {
            "query": {"type": "string", "description": "Google Maps 搜尋詞，含地點與想吃的東西，用當地語言；日本用日文，例如「新宿 ラーメン」"},
            "language": {"type": "string", "enum": list(LANGUAGES), "description": "地點當地的語言；日本 ja，台灣 zh-TW，其他地區 en"},
            "place": {"type": "string", "description": "地點，繁體中文，例如 新宿"},
            "craving": {"type": "string", "description": "想吃的東西，繁體中文，例如 拉麵；沒指定填 美食"},
            "opening": {"type": "string", "description": "用你的角色語氣寫一句繁體中文開場白，60 字內，不可提到店名或店家資訊"},
            "open_now": {"type": "boolean", "description": "是否只找現在營業中的店家。現在要吃或沒指定時間時一律填 true；只有使用者明確查明天、改天或未來特定時段才填 false"},
        },
        "required": ["query", "language", "place", "craving", "opening", "open_now"],
    },
)
