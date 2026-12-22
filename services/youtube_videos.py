"""Parse the public uploads playlist as an RSS fallback (not a supported Data API)."""
import re

from feedparser import FeedParserDict

from services.youtube_posts import page_data, text_value, walk

MAX_VIDEOS = 30


class VideosUnavailable(ValueError):
    pass


def uploads_url(channel_id):
    # Also request with Accept-Language: ja; otherwise titles come back auto-translated.
    return f"https://www.youtube.com/playlist?list=UU{channel_id[2:]}&hl=ja"


def parse_uploads_page(html, channel_id):
    """回傳新到舊的影片，欄位與 RSS entry 相容；結構不明就丟錯，不當成空列表。"""
    try:
        data = page_data(html)
    except ValueError:
        raise VideosUnavailable("YouTube 上傳清單無法讀取，可能是同意頁、存取限制或格式變更") from None
    videos = {}
    for node in walk(data.get("contents", {})):
        if "lockupViewModel" in node:
            item = node["lockupViewModel"]
            if item.get("contentType") != "LOCKUP_CONTENT_TYPE_VIDEO":
                continue
            video_id = item.get("contentId", "")
            title = item.get("metadata", {}).get("lockupMetadataViewModel", {}).get("title", {}).get("content", "")
        elif "playlistVideoRenderer" in node:
            item = node["playlistVideoRenderer"]
            video_id, title = item.get("videoId", ""), text_value(item.get("title"))
        else:
            continue
        owners = {child["browseId"] for child in walk(item) if str(child.get("browseId", "")).startswith("UC")}
        if not re.fullmatch(r"[A-Za-z0-9_-]{11}", video_id) or not title or channel_id not in owners:
            continue
        videos.setdefault(video_id, FeedParserDict(id=f"yt:video:{video_id}", title=title, link=f"https://www.youtube.com/watch?v={video_id}", published=""))
        if len(videos) >= MAX_VIDEOS:
            break
    if not videos:
        raise VideosUnavailable("YouTube 上傳清單沒有可辨識的影片，未更新通知基準")
    return list(videos.values())
