"""
法說會日期抓取
資料來源：公開資訊觀測站 mops.twse.com.tw 的法說會查詢
"""

import requests
from datetime import datetime, timedelta
from typing import Optional


def _minguo_to_taipei(minguo_date: str) -> Optional[datetime]:
    """民國年格式轉西元 datetime。例：'115/09/05' -> 2026-09-05"""
    try:
        parts = minguo_date.split("/")
        if len(parts) != 3:
            return None
        year = int(parts[0]) + 1911
        month = int(parts[1])
        day = int(parts[2])
        return datetime(year, month, day)
    except Exception:
        return None


def fetch_upcoming_earnings(days_ahead: int = 7, stock_codes: list = None) -> list:
    """抓未來 N 天內的法說會資訊。"""
    events = []
    today = datetime.now()
    end_date = today + timedelta(days=days_ahead)

    payload = {
        "encodeURIComponent": 1,
        "step": "1",
        "firstin": "1",
        "off": "1",
        "TYPEK": "sii",
        "year": today.year - 1911,
        "month": today.month,
    }

    stock_code_set = set(c.split(".")[0] for c in (stock_codes or []))

    for typek in ["sii", "otc"]:
        try:
            payload["TYPEK"] = typek
            r = requests.post(
                "https://mops.twse.com.tw/mops/web/ajax_t100sb02_1",
                data=payload,
                timeout=15,
                headers={"User-Agent": "Mozilla/5.0"},
            )
            if r.status_code != 200:
                continue
            events.extend(_parse_mops_html(r.text, stock_code_set, today, end_date))
        except Exception:
            continue

    return sorted(events, key=lambda e: e["date"])


def _parse_mops_html(html: str, stock_code_set: set, today: datetime, end_date: datetime) -> list:
    """從 MOPS 回傳的 HTML 表格抽出法說會日期。"""
    import re
    events = []
    row_pattern = re.compile(r"<tr[^>]*>(.*?)</tr>", re.DOTALL)
    cell_pattern = re.compile(r"<td[^>]*>(.*?)</td>", re.DOTALL)

    for row_match in row_pattern.finditer(html):
        row_html = row_match.group(1)
        cells = [re.sub(r"<[^>]+>", "", c).strip() for c in cell_pattern.findall(row_html)]
        if len(cells) < 4:
            continue
        code = None
        name = None
        date_str = None
        for cell in cells:
            if re.match(r"^\d{4}$", cell):
                code = cell
            elif "/" in cell and cell.count("/") == 2:
                date_str = cell

        if not code or not date_str:
            continue
        if stock_code_set and code not in stock_code_set:
            continue
        event_date = _minguo_to_taipei(date_str)
        if not event_date or event_date < today or event_date > end_date:
            continue

        try:
            code_idx = cells.index(code)
            name = cells[code_idx + 1] if code_idx + 1 < len(cells) else ""
        except ValueError:
            name = ""

        events.append({
            "code": code,
            "name": name,
            "date": event_date.strftime("%Y-%m-%d"),
            "date_zh": event_date.strftime("%m/%d") + f"（週{['一','二','三','四','五','六','日'][event_date.weekday()]}）",
            "days_until": (event_date.date() - today.date()).days,
            "raw_cells": cells,
        })

    return events
