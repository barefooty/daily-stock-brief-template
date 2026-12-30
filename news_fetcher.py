"""
新聞抓取模組
- 支援鉅亨網 JSON API
- 支援標準 RSS
- 抓標題 + 摘要 + 連結
- 提供新聞與個股自動配對
"""

import requests
import feedparser


def _truncate(text: str, max_len: int = 180) -> str:
    """截斷長文，加省略號。"""
    if not text:
        return ""
    text = text.strip().replace("\r", " ").replace("\n", " ").replace("  ", " ")
    if len(text) <= max_len:
        return text
    return text[:max_len].rsplit(" ", 1)[0] + "…"


def fetch_anue_news(url: str, source_name: str, limit: int = 15) -> list:
    """鉅亨網 JSON API 抓新聞。"""
    items = []
    try:
        r = requests.get(url, timeout=10, headers={"User-Agent": "Mozilla/5.0"})
        r.raise_for_status()
        data = r.json()
        news_list = data.get("items", {}).get("data", [])
        for n in news_list[:limit]:
            items.append({
                "source": source_name,
                "title": n.get("title", ""),
                "summary": _truncate(n.get("summary", n.get("intro", "")), 180),
                "link": f"https://news.cnyes.com/news/id/{n.get('newsId', '')}" if n.get("newsId") else "",
                "published": n.get("publishAt", ""),
                "keyword": n.get("keyword", ""),
                "stock": n.get("stock", []) or [],
            })
    except Exception as e:
        items.append({
            "source": source_name,
            "title": f"[抓取失敗] {e}",
            "summary": "",
            "link": "",
            "published": "",
        })
    return items


def fetch_rss(url: str, source_name: str, limit: int = 10) -> list:
    """標準 RSS 抓新聞。"""
    items = []
    try:
        feed = feedparser.parse(url)
        for entry in feed.entries[:limit]:
            items.append({
                "source": source_name,
                "title": entry.get("title", ""),
                "summary": _truncate(entry.get("summary", entry.get("description", "")), 180),
                "link": entry.get("link", ""),
                "published": entry.get("published", ""),
                "keyword": "",
                "stock": [],
            })
    except Exception as e:
        items.append({
            "source": source_name,
            "title": f"[抓取失敗] {e}",
            "summary": "",
            "link": "",
            "published": "",
        })
    return items


def fetch_all_news(config: dict) -> list:
    """從 config 的 news_rss_feeds 抓所有新聞。"""
    items = []
    for feed in config.get("news_rss_feeds", []):
        url = feed["url"]
        name = feed["name"]
        if "api.cnyes.com" in url or "api.anue" in url:
            items.extend(fetch_anue_news(url, name, limit=40))
        else:
            items.extend(fetch_rss(url, name, limit=10))
    return items


def enrich_news_with_stocks(news_items: list, all_stocks: list) -> list:
    """把每則新聞跟個股比對，標記 mentioned_stocks 欄位。"""
    for item in news_items:
        text = f"{item.get('title','')} {item.get('summary','')} {item.get('keyword','')}"
        mentioned = []
        for stock in all_stocks:
            if stock.get("error"):
                continue
            name = stock.get("name", "").strip("*")
            code = stock.get("code", "").split(".")[0]
            if name and len(name) >= 2 and name in text:
                mentioned.append(stock)
            elif code and code in text and len(code) >= 4:
                mentioned.append(stock)
        item["mentioned_stocks"] = mentioned
    return news_items


def aggregate_news_codes(news_items: list, exclude_codes: set, min_reports: int = 2) -> list:
    """聚合新聞裡出現的個股代號（鉅亨 stock 欄位），找出被多則新聞提到、
    且不在使用者既有名單的市場焦點候選。

    回傳 [{'code': '3037', 'count': 3, 'titles': [...]}, ...]，依 count 由多到少。
    """
    from collections import defaultdict
    hit_titles = defaultdict(list)
    for n in news_items:
        for raw in n.get("stock", []) or []:
            code = str(raw).split(".")[0].strip()
            if not code or not code.isdigit() or len(code) < 4:
                continue
            if code in exclude_codes:
                continue
            title = n.get("title", "")
            if title and title not in hit_titles[code]:
                hit_titles[code].append(title)
    out = [
        {"code": c, "count": len(titles), "titles": titles[:3]}
        for c, titles in hit_titles.items()
        if len(titles) >= min_reports
    ]
    return sorted(out, key=lambda x: x["count"], reverse=True)


def find_hot_stocks_with_news(stocks: list, news_items: list, r5_threshold: float = 5.0) -> list:
    """找出有動能且有相關新聞的個股。"""
    hot = []
    for stock in stocks:
        if stock.get("error"):
            continue
        r5 = stock.get("r5") or 0
        change_pct = stock.get("change_pct") or 0
        if abs(r5) < r5_threshold and abs(change_pct) < 3:
            continue
        related = [n for n in news_items if stock in n.get("mentioned_stocks", [])]
        if related:
            stock_copy = dict(stock)
            stock_copy["related_news"] = related[:3]
            hot.append(stock_copy)
    return sorted(hot, key=lambda s: abs(s.get("r5") or 0), reverse=True)
