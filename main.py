"""
每日股票晨報主程式（雲端排程分享版）
透過 GitHub Actions 每週一至週五早上自動抓取台美行情、技術指標與新聞，寄出 HTML 晨報。

紀律：只描述公開行情與技術訊號，不下買賣結論。
"""

import os
import json
import sys
from datetime import datetime, timezone, timedelta
from pathlib import Path
import yfinance as yf
import requests

try:
    from dotenv import load_dotenv
    load_dotenv(Path(__file__).parent / ".env")
except ImportError:
    pass

from gmail_sender import send_html_mail
from analyzer import (
    calc_indicators,
    generate_signals,
    rank_by_momentum,
    find_oversold,
    close_to_buy_zone,
)
from news_fetcher import (
    fetch_all_news,
    enrich_news_with_stocks,
    find_hot_stocks_with_news,
    aggregate_news_codes,
)
from earnings_fetcher import fetch_upcoming_earnings


CONFIG_PATH = Path(__file__).parent / "config.json"


def load_config() -> dict:
    with open(CONFIG_PATH, "r", encoding="utf-8") as f:
        return json.load(f)


def taipei_now() -> datetime:
    return datetime.now(timezone(timedelta(hours=8)))


# ============================================================
# 抓資料（近 30 日歷史）
# ============================================================

FINMIND_URL = "https://api.finmindtrade.com/api/v4/data"


def _finmind_start() -> str:
    """抓約 75 個日曆日（約 50 交易日），足夠算 20 日指標。"""
    return (taipei_now() - timedelta(days=75)).strftime("%Y-%m-%d")


def _fetch_history_finmind(code: str) -> tuple:
    """FinMind：乾淨的 JSON API，支援台股個股(.TW/.TWO)、加權(^TWII)與美股。"""
    try:
        is_tw = code.endswith(".TW") or code.endswith(".TWO")
        if code == "^TWII":
            dataset, data_id = "TaiwanStockPrice", "TAIEX"
        elif is_tw:
            dataset, data_id = "TaiwanStockPrice", code.rsplit(".", 1)[0]
        else:
            dataset, data_id = "USStockPrice", code
        params = {"dataset": dataset, "data_id": data_id, "start_date": _finmind_start()}
        token = os.environ.get("FINMIND_TOKEN", "").strip()
        if token:
            params["token"] = token
        r = requests.get(
            FINMIND_URL,
            params=params,
            timeout=25,
            headers={"User-Agent": "Mozilla/5.0"},
        )
        rows = r.json().get("data", [])
        if not rows:
            return None, None
        prices, volumes = [], []
        for row in rows:
            c = row.get("close", row.get("Close"))
            v = row.get("Trading_Volume", row.get("Volume", 0))
            if c is None:
                continue
            try:
                c = float(c)
            except (TypeError, ValueError):
                continue
            if c <= 0:
                continue
            prices.append(c)
            try:
                volumes.append(int(float(v)) if v else 0)
            except (TypeError, ValueError):
                volumes.append(0)
        return (prices, volumes) if prices else (None, None)
    except Exception:
        return None, None


def _fetch_history_yfinance(code: str) -> tuple:
    """Yahoo Finance 備援資料源。"""
    import math
    ticker = yf.Ticker(code)
    hist = ticker.history(period="2mo", interval="1d")
    if hist.empty:
        return None, None
    prices, volumes = [], []
    for close, vol in zip(hist["Close"].tolist(), hist["Volume"].tolist()):
        try:
            c = float(close)
            v = float(vol) if vol == vol else 0
            if math.isnan(c) or c <= 0:
                continue
            prices.append(c)
            volumes.append(int(v) if v > 0 else 0)
        except (ValueError, TypeError):
            continue
    return (prices, volumes) if prices else (None, None)


def _fetch_history_twstock(code: str) -> tuple:
    """台股 twstock 備援資料源。"""
    try:
        import twstock
        stock_num = code.rsplit(".", 1)[0]
        s = twstock.Stock(stock_num)
        if not s.price:
            return None, None
        prices = [float(p) for p in s.price[-40:]]
        volumes = [int(v) if v > 0 else 0 for v in s.capacity[-40:]]
        return prices, volumes
    except Exception:
        return None, None


def fetch_stock_data(code: str, meta: dict = None) -> dict:
    """抓單一標的近 30 日資料、計算指標並產出訊號。"""
    prices, volumes = None, None
    is_tw = code.endswith(".TW") or code.endswith(".TWO")

    prices, volumes = _fetch_history_finmind(code)

    if not prices or len(prices) < 2:
        if is_tw:
            prices, volumes = _fetch_history_twstock(code)
            if not prices or len(prices) < 21:
                try:
                    prices, volumes = _fetch_history_yfinance(code)
                except Exception:
                    pass
        else:
            try:
                prices, volumes = _fetch_history_yfinance(code)
            except Exception:
                pass

    if not prices or len(prices) < 2:
        return {"code": code, "error": "無資料", **(meta or {})}

    ind = calc_indicators(prices, volumes)
    if "error" in ind:
        return {"code": code, "error": ind["error"], **(meta or {})}

    signals = generate_signals(ind)
    result = {"code": code, "signals": signals, **ind}
    if meta:
        result.update(meta)
    return result


def fetch_all(config: dict) -> dict:
    """抓取設定檔內所有分類標的。"""
    print("  抓大盤指數...")
    indices = [fetch_stock_data(i["code"], i) for i in config.get("market_indices", [])]

    print("  抓美股大股...")
    us_ai = [fetch_stock_data(s["code"], s) for s in config.get("us_ai_stocks", [])]

    holdings_cfg = config.get("holdings", [])
    print(f"  抓持股 {len(holdings_cfg)} 支...")
    holdings = [fetch_stock_data(s["code"], s) for s in holdings_cfg]

    sold_cfg = config.get("sold_but_watching", [])
    print(f"  抓已賣仍關注 {len(sold_cfg)} 支...")
    sold = [fetch_stock_data(s["code"], s) for s in sold_cfg]

    watching_cfg = config.get("watching_not_owned", [])
    print(f"  抓關注清單 {len(watching_cfg)} 支...")
    watching = [fetch_stock_data(s["code"], s) for s in watching_cfg]

    peers_cfg = config.get("peer_reference", [])
    print(f"  抓同類參考股 {len(peers_cfg)} 支...")
    peers = [fetch_stock_data(s["code"], s) for s in peers_cfg]

    return {
        "indices": indices,
        "us_ai": us_ai,
        "holdings": holdings,
        "sold": sold,
        "watching": watching,
        "peers": peers,
    }


def fetch_news_smart(config: dict) -> list:
    return fetch_all_news(config)


def fetch_tx_night() -> dict:
    """台指期（TX）夜盤近月收盤，與前一交易日日盤收盤比較。"""
    from collections import defaultdict
    try:
        params = {"dataset": "TaiwanFuturesDaily", "data_id": "TX", "start_date": _finmind_start()}
        token = os.environ.get("FINMIND_TOKEN", "").strip()
        if token:
            params["token"] = token
        r = requests.get(
            FINMIND_URL,
            params=params,
            timeout=25,
            headers={"User-Agent": "Mozilla/5.0"},
        )
        rows = r.json().get("data", [])
        pure = [
            x for x in rows
            if str(x.get("contract_date", "")).isdigit() and len(str(x["contract_date"])) == 6
        ]
        if not pure:
            return {"error": "無夜盤資料"}
        byd = defaultdict(list)
        for x in pure:
            byd[x["date"]].append(x)
        dates = sorted(byd)

        def near_rows(date):
            near = min(r["contract_date"] for r in byd[date])
            return [r for r in byd[date] if r["contract_date"] == near]

        night = None
        for date in reversed(dates):
            am = [
                r for r in near_rows(date)
                if r.get("trading_session") == "after_market" and r.get("close")
            ]
            if am:
                night = {"date": date, "close": float(am[0]["close"])}
                break
        if not night:
            return {"error": "無夜盤資料"}

        prev = None
        for date in reversed(dates):
            if date >= night["date"]:
                continue
            pos = [
                r for r in near_rows(date)
                if r.get("trading_session") == "position" and r.get("close")
            ]
            if pos:
                prev = {"date": date, "close": float(pos[0]["close"])}
                break

        diff = round(night["close"] - prev["close"], 1) if prev else None
        diff_pct = round(diff / prev["close"] * 100, 2) if prev and prev["close"] else None
        return {
            "night_close": night["close"],
            "night_date": night["date"],
            "prev_close": prev["close"] if prev else None,
            "prev_date": prev["date"] if prev else None,
            "diff": diff,
            "diff_pct": diff_pct,
        }
    except Exception:
        return {"error": "夜盤抓取失敗"}


def _find_stock(stocks: list, code: str) -> dict:
    for s in stocks:
        if s.get("code") == code:
            return s
    return None


def fetch_institutional_net3(code: str) -> int:
    """三大法人近 3 個交易日合計買賣超（股），正值代表買超。"""
    is_tw = code.endswith(".TW") or code.endswith(".TWO")
    if not is_tw or code == "^TWII":
        return None
    try:
        params = {
            "dataset": "TaiwanStockInstitutionalInvestorsBuySell",
            "data_id": code.rsplit(".", 1)[0],
            "start_date": _finmind_start(),
        }
        token = os.environ.get("FINMIND_TOKEN", "").strip()
        if token:
            params["token"] = token
        r = requests.get(
            FINMIND_URL,
            params=params,
            timeout=25,
            headers={"User-Agent": "Mozilla/5.0"},
        )
        rows = r.json().get("data", [])
        if not rows:
            return None
        dates = sorted({row["date"] for row in rows})[-3:]
        net = 0
        for row in rows:
            if row.get("date") in dates:
                net += (row.get("buy", 0) or 0) - (row.get("sell", 0) or 0)
        return int(net)
    except Exception:
        return None


ENTRY_RULES = {
    "days_above_ma20_min": 3,
    "rsi_lo": 45,
    "rsi_hi": 70,
}


def _entry_signal(s: dict) -> dict:
    """評估單一標的是否符合止跌確認條件。"""
    if s.get("error"):
        return {"eligible": False, "conds": [], "n_core": 0, "core_total": 0}
    rsi = s.get("rsi")
    conds = [
        ("站回月線連3日", (s.get("days_above_ma20", 0) >= ENTRY_RULES["days_above_ma20_min"]), True),
        ("月線走平/翻揚", bool(s.get("ma20_rising")), True),
        ("價漲量增", bool(s.get("vol_price_up")), True),
        ("法人近3日買超", (s.get("inst_net3") is not None and s.get("inst_net3") > 0), True),
        ("不破前低", bool(s.get("hold_prevlow")), False),
        (
            f"RSI {ENTRY_RULES['rsi_lo']}~{ENTRY_RULES['rsi_hi']}",
            (rsi is not None and ENTRY_RULES["rsi_lo"] <= rsi <= ENTRY_RULES["rsi_hi"]),
            False,
        ),
    ]
    core = [c for c in conds if c[2]]
    n_core = sum(1 for _, ok, _ in core if ok)
    return {"eligible": True, "conds": conds, "n_core": n_core, "core_total": len(core)}


# ============================================================
# HTML 產出
# ============================================================

def _color(pct: float) -> str:
    """台股慣例：紅漲綠跌。"""
    if pct > 0:
        return "#c0392b"
    if pct < 0:
        return "#27ae60"
    return "#7f8c8d"


def _arrow(pct: float) -> str:
    if pct > 0:
        return "▲"
    if pct < 0:
        return "▼"
    return "─"


def _fmt_pct(pct):
    if pct is None:
        return "—"
    return f"{pct:+.2f}%"


def _stock_display_code(code: str) -> str:
    return code.split(".")[0]


def render_stock_row(stock: dict) -> str:
    if stock.get("error"):
        return (
            f'<tr><td>{_stock_display_code(stock["code"])}</td>'
            f'<td>{stock.get("name","")}</td>'
            f'<td colspan="6" style="color:#999">抓取失敗：{stock["error"]}</td></tr>'
        )
    pct = stock.get("change_pct", 0)
    r5 = stock.get("r5")
    r20 = stock.get("r20")
    rsi = stock.get("rsi")
    signals_html = "<br>".join(stock.get("signals", [])) or "<span style='color:#bbb'>—</span>"
    return (
        f'<tr>'
        f'<td style="font-weight:bold">{_stock_display_code(stock["code"])}</td>'
        f'<td>{stock.get("name","")}</td>'
        f'<td style="text-align:right">{stock.get("close","")}</td>'
        f'<td style="text-align:right;color:{_color(pct)};font-weight:bold">{_arrow(pct)} {abs(pct):.2f}%</td>'
        f'<td style="text-align:right;color:{_color(r5 or 0)}">{_fmt_pct(r5)}</td>'
        f'<td style="text-align:right;color:{_color(r20 or 0)}">{_fmt_pct(r20)}</td>'
        f'<td style="text-align:right">{rsi if rsi is not None else "—"}</td>'
        f'<td style="font-size:.85em;line-height:1.5">{signals_html}</td>'
        f'</tr>'
    )


TABLE_HEAD = """<thead>
<tr style="background:#EAF3F1">
  <th style="text-align:left;padding:6px">代號</th>
  <th style="text-align:left;padding:6px">名稱</th>
  <th style="text-align:right;padding:6px">昨收</th>
  <th style="text-align:right;padding:6px">今日</th>
  <th style="text-align:right;padding:6px">5日</th>
  <th style="text-align:right;padding:6px">20日</th>
  <th style="text-align:right;padding:6px">RSI</th>
  <th style="text-align:left;padding:6px;min-width:220px">訊號</th>
</tr>
</thead>"""


def render_table(stocks: list) -> str:
    if not stocks:
        return '<div style="color:#7f8c8d;font-size:.9rem">目前清單空白，可在 config.json 新增標的。</div>'
    rows = "".join(render_stock_row(s) for s in stocks)
    return f'<table style="width:100%;border-collapse:collapse;font-size:.9rem">{TABLE_HEAD}<tbody>{rows}</tbody></table>'


HOLD_HEAD = """<thead>
<tr style="background:#EAF3F1">
  <th style="text-align:left;padding:6px">代號</th>
  <th style="text-align:left;padding:6px">名稱</th>
  <th style="text-align:right;padding:6px">現價</th>
  <th style="text-align:right;padding:6px">今日</th>
  <th style="text-align:right;padding:6px">均成本</th>
  <th style="text-align:right;padding:6px">損益%</th>
  <th style="text-align:right;padding:6px">損益$</th>
  <th style="text-align:right;padding:6px">RSI</th>
  <th style="text-align:left;padding:6px;min-width:180px">訊號</th>
</tr>
</thead>"""


def render_holdings_table(holdings: list) -> str:
    if not holdings:
        return '<div style="color:#7f8c8d;font-size:.9rem">目前未設定持股，可在 config.json 的 holdings 區塊新增。</div>'
    rows = []
    for s in holdings:
        if s.get("error"):
            rows.append(
                f'<tr><td>{_stock_display_code(s["code"])}</td><td>{s.get("name","")}</td>'
                f'<td colspan="7" style="color:#999">抓取失敗：{s["error"]}</td></tr>'
            )
            continue
        pct = s.get("change_pct", 0)
        close = s.get("close")
        cost = s.get("avg_cost")
        sh = s.get("shares")
        rsi = s.get("rsi")
        if cost and close:
            plpct = (close - cost) / cost * 100
            plamt = (close - cost) * sh if sh else None
            pl_pct_html = f'<span style="color:{_color(plpct)};font-weight:bold">{plpct:+.1f}%</span>'
            pl_amt_html = f'<span style="color:{_color(plpct)}">{plamt:+,.0f}</span>' if plamt is not None else "—"
            cost_html = f'{cost:,.1f}'
        else:
            pl_pct_html = pl_amt_html = cost_html = "—"
        signals_html = "<br>".join(s.get("signals", [])) or "<span style='color:#bbb'>—</span>"
        rows.append(
            f'<tr>'
            f'<td style="font-weight:bold">{_stock_display_code(s["code"])}</td>'
            f'<td>{s.get("name","")}</td>'
            f'<td style="text-align:right">{close if close is not None else ""}</td>'
            f'<td style="text-align:right;color:{_color(pct)}">{_arrow(pct)} {abs(pct):.2f}%</td>'
            f'<td style="text-align:right">{cost_html}</td>'
            f'<td style="text-align:right">{pl_pct_html}</td>'
            f'<td style="text-align:right">{pl_amt_html}</td>'
            f'<td style="text-align:right">{rsi if rsi is not None else "—"}</td>'
            f'<td style="font-size:.85em;line-height:1.5">{signals_html}</td>'
            f'</tr>'
        )
    return f'<table style="width:100%;border-collapse:collapse;font-size:.9rem">{HOLD_HEAD}<tbody>{"".join(rows)}</tbody></table>'


def _render_concentration(holdings: list) -> str:
    items = []
    total_val = total_cost = 0
    for s in holdings:
        if s.get("error"):
            continue
        sh = s.get("shares")
        close = s.get("close")
        cost = s.get("avg_cost")
        if not sh or close is None:
            continue
        val = sh * close
        items.append((s.get("name", ""), val))
        total_val += val
        if cost:
            total_cost += sh * cost
    if not items or total_val <= 0:
        return ""
    items.sort(key=lambda x: x[1], reverse=True)
    top_name, top_val = items[0]
    top_w = top_val / total_val * 100
    bars = []
    for name, val in items:
        w = val / total_val * 100
        warn = w > 25 and len(items) > 2
        color = "#c0392b" if warn else "#1F6E63"
        bars.append(
            f'<div style="margin:3px 0;font-size:.85rem">'
            f'<span style="display:inline-block;width:82px">{name}</span>'
            f'<span style="display:inline-block;height:10px;width:{max(w*2,2):.0f}px;background:{color};'
            f'border-radius:3px;vertical-align:middle"></span> '
            f'<span style="color:{color}">{w:.0f}%</span>{"　⚠偏重" if warn else ""}</div>'
        )
    pl = total_val - total_cost
    pl_html = f'<span style="color:{_color(pl)};font-weight:bold">{pl:+,.0f} 元（{pl/total_cost*100:+.1f}%）</span>' if total_cost else ""
    warn_line = ""
    if top_w > 25 and len(items) > 2:
        warn_line = (
            f'<div style="color:#c0392b;font-size:.85rem;margin-top:6px">'
            f'⚠ <b>{top_name}</b> 佔持股 {top_w:.0f}%，單一個股超過 25% 時，單檔波動會明顯影響整體損益。</div>'
        )
    return f'''
    <section style="background:#fff;border:1px solid #E4DCCB;border-radius:10px;padding:16px;margin-bottom:20px">
      <h2 style="color:#1F6E63;font-size:1.1rem;margin:0 0 10px">📊 部位集中度 ＆ 未實現損益</h2>
      <div style="margin-bottom:8px">目前持股未實現損益：{pl_html}</div>
      {"".join(bars)}
      {warn_line}
    </section>
    '''


def _render_discipline(holdings: list) -> str:
    if not holdings:
        return ""
    tips, deep, hot = [], [], []
    for s in holdings:
        if s.get("error"):
            continue
        name = s.get("name", "")
        close = s.get("close")
        cost = s.get("avg_cost")
        rsi = s.get("rsi")
        if cost and close:
            plpct = (close - cost) / cost * 100
            if plpct <= -20:
                deep.append(f'{name} {plpct:+.0f}%')
        if rsi is not None and rsi >= 70:
            hot.append(f'{name} {rsi:.0f}')
    if deep:
        tips.append(f'🔴 對成本跌超過 20%：{"、".join(deep)}。檢視原先的停損規劃，避免在趨勢轉弱時盲目攤平。')
    if hot:
        tips.append(f'⚠ RSI 超買：{"、".join(hot)}。短線偏熱，想加碼先觀察回檔再說。')
    if not tips:
        tips.append('🟢 目前持股沒有觸發超買或大幅虧損警示，照原本的紀律節奏執行即可。')
    lis = "".join(f'<li style="margin:4px 0">{t}</li>' for t in tips)
    return f'''
    <section style="background:#FEF9F0;border:1px solid #E8C59E;border-radius:10px;padding:16px;margin-bottom:20px">
      <h2 style="color:#B5651D;font-size:1.1rem;margin:0 0 10px">🧭 風險與紀律檢查</h2>
      <ul style="margin:0;padding-left:20px">{lis}</ul>
    </section>
    '''


def _render_sell_triggers(holdings: list) -> str:
    if not holdings:
        return ""
    fired, below = [], []
    for s in holdings:
        if s.get("error"):
            continue
        if "ETF" in (s.get("category") or "").upper():
            continue
        name = s.get("name", "")
        close = s.get("close")
        ma20 = s.get("ma20")
        rsi = s.get("rsi")
        cost = s.get("avg_cost")
        stop = s.get("stop_loss")
        plpct = ((close - cost) / cost * 100) if (cost and close) else None
        tri = []
        if stop and close and close < stop:
            tri.append(f'🔴 <b>跌破預設停損線 {stop}</b>（現價 {close:.0f}），請依原先計畫檢視。')
        elif close and ma20 and close < ma20:
            below.append(f'{name} {close:.0f}／{ma20:.0f}' + (f'（對成本 {plpct:+.0f}%）' if plpct is not None else ''))
        if rsi is not None and rsi >= 70:
            gap = ((close - ma20) / ma20 * 100) if (close and ma20) else 0
            gap_txt = f"、乖離月線 +{gap:.0f}%" if gap > 15 else ""
            if plpct is not None and plpct > 3:
                tri.append(f'🟠 RSI {rsi:.0f} 過熱{gap_txt}，帳面有獲利，可評估移動停利保護戰果。')
            else:
                tri.append(f'🟠 RSI {rsi:.0f} 過熱{gap_txt}，短線拉高，想加碼先忍耐。')
        if tri:
            pl_txt = f'（對成本 {plpct:+.0f}%）' if plpct is not None else ''
            lis = "".join(f'<li style="margin:2px 0">{t}</li>' for t in tri)
            fired.append(
                f'<div style="margin:8px 0"><b>{name}</b> {pl_txt}'
                f'<ul style="margin:3px 0 0 20px;font-size:.92em">{lis}</ul></div>'
            )
    if below:
        fired.append(
            f'<div style="margin:8px 0">🟡 <b>跌破月線（{len(below)} 檔，以月線為參考線）</b>'
            f'<div style="font-size:.92em;margin:3px 0 0 20px">現價／月線：{"、".join(below)}</div></div>'
        )
    if fired:
        body = "".join(fired)
    else:
        body = '<div style="color:#1F6E63">🟢 今日個股持股無賣方觸發訊號（ETF 定期定額標的未計入短線賣訊）。</div>'
    note = '📌 在 config.json 的個股加上 "stop_loss": 價格，跌破時就會自動標紅提醒。僅為規則觸發，不構成買賣指令。'
    return f'''
    <section style="background:#fff;border:1px solid #DFB3B1;border-radius:10px;padding:16px;margin-bottom:20px">
      <h2 style="color:#C0504D;font-size:1.1rem;margin:0 0 10px">🚦 賣方訊號（停損／停利提醒）</h2>
      {body}
      <div style="font-size:.82rem;color:#7f8c8d;margin-top:8px">{note}</div>
    </section>
    '''


def load_observation() -> str:
    """選配：若使用者有放 observation.html 或設 OBSERVATION_HTML 環境變數，才顯示觀察區塊。"""
    env_val = os.environ.get("OBSERVATION_HTML", "").strip()
    if env_val:
        return env_val
    obs_file = Path(__file__).parent / "observation.html"
    if obs_file.exists():
        content = obs_file.read_text(encoding="utf-8").strip()
        if content:
            return content
    return ""


def _render_observation() -> str:
    """沒有觀察文字時直接隱藏，不顯示空白佔位框。"""
    obs = load_observation()
    if not obs:
        return ""
    return f'''
    <section style="background:#FEF9F0;border:1px solid #E8C59E;border-radius:10px;padding:18px 20px;margin-bottom:20px">
      <h2 style="color:#B5651D;font-size:1.15rem;margin:0 0 10px">📝 今日觀察</h2>
      <div style="font-size:.96rem;line-height:1.8;color:#2C4A46">{obs}</div>
    </section>
    '''


def _render_buy_reasons(holdings: list) -> str:
    """有填寫當初買入理由時才顯示。"""
    filled = [(h.get("name", ""), h.get("buy_reason", "").strip()) for h in holdings if h.get("buy_reason", "").strip()]
    if not filled:
        return ""
    items = "".join([f'<li><strong>{name}</strong>：{reason}</li>' for name, reason in filled])
    return f'''
    <div style="background:#EAF3F1;border:1px solid #B7D4CE;padding:10px 14px;margin-top:12px;border-radius:8px;font-size:.9em">
      <strong style="color:#1F6E63">💭 當初買入理由備忘</strong>
      <ul style="margin:6px 0 0 20px">{items}</ul>
    </div>
    '''


def render_market_line(indices: list) -> str:
    parts = []
    for idx in indices:
        if idx.get("error"):
            parts.append(f'{idx.get("name","")}：資料失敗')
        else:
            pct = idx.get("change_pct", 0)
            parts.append(
                f'<strong>{idx.get("name","")}</strong> {idx.get("close","")} '
                f'<span style="color:{_color(pct)}">{_arrow(pct)} {pct:+.2f}%</span>'
            )
    return " ｜ ".join(parts)


def _data_status_banner(data: dict) -> str:
    groups = ["indices", "us_ai", "holdings", "sold", "watching", "peers"]
    all_stocks, failed = [], []
    for g in groups:
        for s in data.get(g, []):
            all_stocks.append(s)
            if s.get("error"):
                failed.append(f'{s.get("name","")}({_stock_display_code(s.get("code",""))})')
    total = len(all_stocks)
    ok = total - len(failed)
    if total == 0:
        return ""
    if not failed:
        return (
            '<div style="background:#E7F0EC;border:1px solid #B7D4CE;border-radius:10px;'
            'padding:10px 16px;margin-bottom:16px;font-size:.9rem;color:#1F6E63">'
            f'✅ 今日資料完整：{ok}/{total} 檔全數抓到（資料源以 FinMind 為主）</div>'
        )
    fail_ratio = len(failed) / total
    if fail_ratio >= 0.5:
        bg, bd, fg, icon, lead = "#F7E4E3", "#DFB3B1", "#c0392b", "🔴", "今日資料大量失敗，內容僅供參考"
    else:
        bg, bd, fg, icon, lead = "#FBF0DD", "#E8C59E", "#B5651D", "⚠️", "今日有部分資料沒抓到"
    return (
        f'<div style="background:{bg};border:1px solid {bd};border-radius:10px;'
        f'padding:12px 16px;margin-bottom:16px;font-size:.9rem;color:{fg}">'
        f'<strong>{icon} {lead}</strong>（成功 {ok}/{total} 檔）。'
        f'沒抓到的多半是連線暫時異常，這些格子請以券商 App 為準：'
        f'<br><span style="font-size:.86rem">{("、".join(failed))}</span></div>'
    )


def _render_entry_scan(watch_stocks: list) -> str:
    cand, near = [], []
    for s in watch_stocks:
        sig = _entry_signal(s)
        if not sig["eligible"]:
            continue
        if sig["n_core"] == sig["core_total"]:
            cand.append((s, sig))
        elif sig["n_core"] == sig["core_total"] - 1:
            near.append((s, sig))

    def _row(s, sig, tag):
        conds_html = "　".join(
            f'<span style="color:{"#1F6E63" if ok else "#c0392b"}">{"✔" if ok else "✘"}{n}</span>'
            for n, ok, _core in sig["conds"]
        )
        bd = "#B7D4CE" if tag == "候選" else "#E8C59E"
        fg = "#1F6E63" if tag == "候選" else "#B5651D"
        return (
            f'<div style="margin:6px 0;padding:8px 12px;background:#F8FBFA;border:1px solid {bd};border-radius:8px">'
            f'<b>{s.get("name","")}（{_stock_display_code(s["code"])}）</b> '
            f'<span style="color:{fg};font-weight:bold">{tag}</span>'
            f'<div style="font-size:.85em;margin-top:3px">{conds_html}</div></div>'
        )

    if cand or near:
        body = ""
        if cand:
            body += "".join(_row(s, sig, "候選") for s, sig in cand)
        if near:
            body += '<div style="font-size:.85rem;color:#7f8c8d;margin-top:6px">差一步（接近候選）：</div>'
            body += "".join(_row(s, sig, "接近") for s, sig in near)
    else:
        body = '<div style="color:#7f8c8d">今天沒有符合止跌確認條件的關注股，多數日子本來就是等待訊號。</div>'

    return f'''
    <section style="background:#fff;border:1px solid #C7D6EF;border-radius:10px;padding:16px;margin-bottom:20px">
      <h2 style="color:#33518A;font-size:1.1rem;margin:0 0 6px">🎯 關注清單：止跌確認掃描</h2>
      <div style="font-size:.8rem;color:#7f8c8d;margin-bottom:8px">
        條件：站回月線連3日＋月線走平/翻揚＋價漲量增＋法人近3日買超（核心4項全中為候選；加分項：不破前低、RSI 45~70）。僅為客觀篩選，不構成買賣指令。</div>
      {body}
    </section>
    '''


def _render_today_action(holdings: list) -> str:
    if not holdings:
        return ""
    lines, stopped, hot, deep, calm = [], [], [], [], []
    need_action = False
    for s in holdings:
        if s.get("error"):
            continue
        name = s.get("name", "")
        close = s.get("close")
        cost = s.get("avg_cost")
        rsi = s.get("rsi")
        stop = s.get("stop_loss")
        plpct = ((close - cost) / cost * 100) if (close and cost) else None

        if stop and close and close < stop:
            stopped.append(f'{name}（現價 {close:.0f} < 停損 {stop}）')
            need_action = True
        elif rsi is not None and rsi >= 70:
            hot.append(f'{name} RSI {rsi:.0f}')
            need_action = True
        elif plpct is not None and plpct <= -20:
            deep.append(f'{name} {plpct:+.0f}%')
            need_action = True
        else:
            calm.append(name)

    if stopped:
        lines.append(f'🔴 <b>跌破停損線，請依原計畫檢視</b>：{"、".join(stopped)}')
    if hot:
        lines.append(f'⚠ <b>RSI 偏熱，留意追高風險</b>：{"、".join(hot)}')
    if deep:
        lines.append(f'🔴 <b>對成本跌超過 20%，留意風險控管</b>：{"、".join(deep)}')
    if calm:
        lines.append(f'🟢 <b>未觸發特殊警示</b>（維持原計畫觀察）：{"、".join(calm)}')

    verdict = (
        '⚠ 今天有幾項持股觸發提醒，請參考下方重點。'
        if need_action
        else '✅ 今天持股沒有觸發異常警示，維持原本節奏即可。'
    )
    lis = "".join(f'<li style="margin:4px 0">{x}</li>' for x in lines)
    return f'''
    <section style="background:#EAF3F1;border:1px solid #8ABBB2;border-radius:10px;padding:16px;margin-bottom:20px">
      <h2 style="color:#1F6E63;font-size:1.15rem;margin:0 0 6px">🎯 今日持股快覽</h2>
      <div style="font-weight:bold;margin-bottom:8px">{verdict}</div>
      <ul style="margin:0;padding-left:20px">{lis}</ul>
      <div style="font-size:.8rem;color:#7f8c8d;margin-top:8px">以上僅依預設規則整理當日數據，不是買賣指令。</div>
    </section>
    '''


def _render_preopen(data: dict) -> str:
    tx = data.get("tx_night", {}) or {}
    sox = _find_stock(data.get("indices", []), "^SOX")
    nasdaq = _find_stock(data.get("indices", []), "^IXIC")
    tsm = _find_stock(data.get("us_ai", []), "TSM")

    if tx.get("error") or tx.get("night_close") is None:
        tx_html = '<div style="font-size:1.05rem;color:#7f8c8d">🌙 台指期夜盤：資料失敗（以券商夜盤報價為準）</div>'
        wind = ""
    else:
        diff = tx.get("diff")
        c = _color(diff or 0)
        base = f'（較前一交易日日盤 {_arrow(diff)} {abs(diff):.0f} 點）' if diff is not None else ""
        tx_html = (
            f'<div style="font-size:1.15rem;font-weight:bold">🌙 台指期夜盤 '
            f'<span style="color:{c}">{tx["night_close"]:,.0f}</span>'
            f'<span style="color:{c};font-size:.92rem;font-weight:normal"> {base}</span></div>'
        )
        if diff is None:
            wind = ""
        elif diff > 80:
            wind = "夜盤偏多，開盤前氣氛偏暖。"
        elif diff < -80:
            wind = "夜盤偏弱，開盤前留意開低。"
        else:
            wind = "夜盤變化不大，開盤前氣氛平淡。"

    def _mini(s, label):
        if not s or s.get("error"):
            return f'<span style="color:#7f8c8d">{label} —</span>'
        pct = s.get("change_pct", 0)
        return f'{label} <span style="color:{_color(pct)}">{_arrow(pct)} {abs(pct):.2f}%</span>'

    minis = " ｜ ".join([_mini(sox, "費半"), _mini(nasdaq, "NASDAQ"), _mini(tsm, "台積電ADR")])
    wind_html = f'<div style="margin-top:8px;color:#33518A;font-size:.95rem">📍 {wind}</div>' if wind else ""
    return f'''
    <section style="background:#EEF3FC;border:1px solid #C7D6EF;border-radius:10px;padding:16px;margin-bottom:20px">
      <h2 style="color:#33518A;font-size:1.1rem;margin:0 0 10px">🌙 夜盤 / 開盤前（隔夜美股風向）</h2>
      {tx_html}
      <div style="margin-top:10px;font-size:.95rem">隔夜美股：{minis}</div>
      {wind_html}
      <div style="font-size:.8rem;color:#7f8c8d;margin-top:8px">台指期夜盤反映隔夜美股，是開盤前最直接的風向；費半與台積電 ADR 反映半導體氣氛。</div>
    </section>
    '''


def _render_chain_map(config: dict, data: dict) -> str:
    chain = config.get("chain_map", [])
    if not chain:
        return ""
    lookup = {}
    for grp in ("holdings", "watching", "sold", "peers"):
        for s in data.get(grp, []):
            if not s.get("error"):
                lookup.setdefault(s["code"].split(".")[0], s)
    held = {s["code"].split(".")[0] for s in config.get("holdings", [])}

    def seg_light(r5):
        return "🔴" if r5 >= 10 else ("🟡" if r5 >= 3 else "🟢")

    seg_rows = []
    seg_heat = []
    for seg in chain:
        members = [lookup[c] for c in seg["codes"] if c in lookup]
        if not members:
            continue
        leaders = set(seg.get("leaders", []))
        r5s = [m.get("r5") or 0 for m in members]
        rsis = [m.get("rsi") for m in members if m.get("rsi") is not None]
        avg_r5 = sum(r5s) / len(r5s)
        avg_rsi = (sum(rsis) / len(rsis)) if rsis else 0
        seg_heat.append((seg["segment"], avg_r5, avg_rsi))
        members_sorted = sorted(
            members,
            key=lambda m: (m["code"].split(".")[0] not in leaders, -(m.get("r5") or 0)),
        )
        chips = []
        for m in members_sorted:
            bare = m["code"].split(".")[0]
            star = "★" if bare in leaders else ""
            tick = "✔" if bare in held else ""
            rsi = m.get("rsi")
            rsi_txt = f"{rsi:.0f}" if rsi is not None else "-"
            chips.append(
                f'<span style="display:inline-block;margin:2px 8px 2px 0;white-space:nowrap">'
                f'<b>{star}{m.get("name","")}</b>{tick} '
                f'<span style="color:{_color(m.get("change_pct",0))}">{_fmt_pct(m.get("change_pct"))}</span>'
                f'<span style="color:#7f8c8d">/5日 {_fmt_pct(m.get("r5"))} RSI{rsi_txt}</span>'
                f'</span>'
            )
        seg_rows.append(
            f'<tr style="border-bottom:1px solid #EEE">'
            f'<td style="padding:6px 8px;white-space:nowrap;font-weight:bold;vertical-align:top">'
            f'{seg_light(avg_r5)} {seg["segment"]}'
            f'<div style="font-size:.78em;color:#7f8c8d;font-weight:normal">5日均 {_fmt_pct(avg_r5)}</div></td>'
            f'<td style="padding:6px 8px;font-size:.9em">{"".join(chips)}</td>'
            f'</tr>'
        )

    if not seg_rows:
        return ""

    hot = sorted(seg_heat, key=lambda x: x[1], reverse=True)[:3]
    hot_txt = "、".join(f'{s}({_fmt_pct(r)})' for s, r, _ in hot)
    early = [x for x in seg_heat if x[1] > 0 and x[2] and x[2] < 50]
    early = sorted(early, key=lambda x: x[2])[:2]
    early_txt = "、".join(f'{s}(RSI{rsi:.0f})' for s, _, rsi in early) or "（今日無明顯剛啟動族群）"

    return f'''
    <section style="background:#fff;border:1px solid #E4DCCB;border-radius:10px;padding:16px;margin-bottom:20px">
      <h2 style="color:#1F6E63;font-size:1.15rem;margin:0 0 6px">🗺️ 產業輪動地圖</h2>
      <div style="background:#F8FBFA;border-radius:6px;padding:8px 12px;margin-bottom:10px;font-size:.9rem">
        <div>🔥 <b>資金熱區（近5日最強）</b>：{hot_txt}</div>
        <div>🌱 <b>剛啟動觀察（翻正且 RSI &lt; 50）</b>：{early_txt}</div>
        <div style="font-size:.8em;color:#7f8c8d;margin-top:4px">★代表股 ✔持有中｜🔴熱(5日均≥10%) 🟡溫 🟢冷｜僅彙整行情，不生成買賣訊號。</div>
      </div>
      <table style="width:100%;border-collapse:collapse">{"".join(seg_rows)}</table>
    </section>
    '''


def _column(title: str, sub: str, inner: str) -> str:
    return (
        '<div style="display:inline-block;vertical-align:top;width:100%;max-width:590px;'
        'text-align:left;font-size:16px;"><div style="padding:0 8px">'
        f'<div style="border-bottom:2px solid #1F6E63;padding:2px 2px 6px;margin-bottom:14px">'
        f'<span style="color:#1F6E63;font-size:1.15rem;font-weight:bold">{title}</span>'
        f'<span style="color:#7f8c8d;font-size:.82rem;margin-left:8px">{sub}</span></div>'
        f'{inner}</div></div>'
    )


def generate_html(config: dict, data: dict, news: list) -> str:
    now = taipei_now()
    date_str = now.strftime("%Y-%m-%d")
    weekday_zh = ["一", "二", "三", "四", "五", "六", "日"][now.weekday()]
    report_title = config.get("sender_name", "每日股票晨報")

    market_html = render_market_line(data["indices"])

    all_tw = data["holdings"] + data["sold"] + data["watching"] + data.get("peers", [])
    valid_tw = [s for s in all_tw if not s.get("error")]

    top_momentum = rank_by_momentum(valid_tw, metric="r5", top_n=5)
    top_html = "".join([
        f'<li><strong>{s["name"]}（{_stock_display_code(s["code"])}）</strong> '
        f'<span style="color:{_color(s.get("r5",0))}">5日 {_fmt_pct(s.get("r5"))}</span>'
        f'　20日 {_fmt_pct(s.get("r20"))}　'
        f'<span style="color:#7f8c8d;font-size:.9em">{s.get("category","")}</span>'
        f'<br><span style="font-size:.88em;color:#556">{" ｜ ".join(s.get("signals",[])) or "無明顯訊號"}</span></li>'
        for s in top_momentum[:5]
    ]) or "<li>今日無明顯強勢股</li>"

    oversold = find_oversold(valid_tw, rsi_max=35)
    oversold_html = "".join([
        f'<li><strong>{s["name"]}（{_stock_display_code(s["code"])}）</strong> '
        f'RSI {s.get("rsi")}，5日 {_fmt_pct(s.get("r5"))}，20日 {_fmt_pct(s.get("r20"))}'
        f'<br><span style="font-size:.88em;color:#556">{" ｜ ".join(s.get("signals",[])) or ""}</span></li>'
        for s in oversold[:6]
    ]) or "<li style='color:#7f8c8d'>今日無 RSI &lt; 35 的股票（沒有明顯超賣）</li>"

    sold_alerts = []
    for s in data["sold"]:
        if s.get("error"):
            continue
        if close_to_buy_zone(s, retracement_target=-10):
            sold_alerts.append(
                f'<li><strong>{s["name"]}</strong> 20日累計 {_fmt_pct(s.get("r20"))}'
                f'　→ <span style="color:#B5651D;font-weight:bold">已回檔至觀察區</span>'
                f'　{" ｜ ".join(s.get("signals",[])) or ""}</li>'
            )
    sold_alerts_html = ""
    if sold_alerts:
        sold_alerts_html = f"""
        <div style="background:#FFF5E6;border:1px solid #E8C59E;padding:12px 16px;margin:16px 0;border-radius:8px">
          <strong style="color:#B5651D">🔔 已賣標的回檔提醒</strong>
          <ul style="margin:6px 0 0 20px">{''.join(sold_alerts)}</ul>
        </div>
        """

    news_items = []
    for n in news[:8]:
        summary_html = (
            f'<br><span style="color:#556;font-size:.9em;line-height:1.5">{n["summary"]}</span>'
            if n.get("summary") else ""
        )
        news_items.append(
            f'<li style="margin-bottom:10px">'
            f'<a href="{n["link"]}" style="color:#1F6E63;font-weight:bold">{n["title"]}</a> '
            f'<span style="color:#999;font-size:.85em">{n["source"]}</span>'
            f'{summary_html}'
            f'</li>'
        )
    news_html = "".join(news_items) or "<li>今日無新聞抓取結果</li>"

    hot_with_news = data.get("hot_with_news", [])
    hot_news_html = ""
    if hot_with_news:
        rows = []
        for s in hot_with_news[:5]:
            related = s.get("related_news", [])
            news_lines = "".join([
                f'<li style="margin:3px 0"><a href="{n["link"]}" style="color:#1F6E63">{n["title"]}</a></li>'
                for n in related[:3]
            ])
            r5 = s.get("r5", 0)
            rows.append(
                f'<div style="background:#FDF3E8;border:1px solid #E8C59E;padding:10px 14px;margin:8px 0;border-radius:8px">'
                f'<strong style="font-size:1.05rem">{s["name"]}（{_stock_display_code(s["code"])}）</strong>'
                f'<span style="color:{_color(r5)};margin-left:8px">5日 {_fmt_pct(r5)}</span>'
                f'<span style="color:#7f8c8d;margin-left:8px">{s.get("category","")}</span>'
                f'<div style="font-size:.9em;color:#556;margin-top:4px">{" ｜ ".join(s.get("signals",[])) or "動能明顯"}</div>'
                f'<ul style="margin:6px 0 0 20px;font-size:.9em">{news_lines}</ul>'
                f'</div>'
            )
        hot_news_html = f'''
        <section style="background:#fff;border:1px solid #E4DCCB;border-radius:10px;padding:16px;margin-bottom:20px">
          <h2 style="color:#B5651D;font-size:1.15rem;margin:0 0 10px">🔥 有動能又有新聞話題的個股</h2>
          <div style="font-size:.85rem;color:#7f8c8d;margin-bottom:8px">從持股與關注清單中，自動抓出 5 日漲跌超過 5% 且有相關報導的個股</div>
          {"".join(rows)}
        </section>
        '''

    hot_radar = data.get("hot_radar", [])
    radar_html = ""
    if hot_radar:
        cards = []
        for s in hot_radar:
            chg = s.get("change_pct", 0)
            titles = s.get("news_titles", [])
            title_lines = "".join([f'<li style="margin:3px 0;color:#556">{t}</li>' for t in titles[:2]])
            cards.append(
                f'<div style="background:#FFF3F0;border:1px solid #DFB3B1;padding:10px 14px;margin:8px 0;border-radius:8px">'
                f'<strong style="font-size:1.05rem">{s["name"]}（{_stock_display_code(s["code"])}）</strong>'
                f'<span style="color:{_color(chg)};margin-left:8px;font-weight:bold">今日 {_fmt_pct(chg)}</span>'
                f'<span style="color:#7f8c8d;margin-left:8px">RSI {s.get("rsi","-")}｜{s.get("news_count",0)} 則新聞提到</span>'
                f'<ul style="margin:6px 0 0 20px;font-size:.88em">{title_lines}</ul>'
                f'</div>'
            )
        radar_html = f'''
        <section style="background:#fff;border:1px solid #DFB3B1;border-radius:10px;padding:16px;margin-bottom:20px">
          <h2 style="color:#C0504D;font-size:1.15rem;margin:0 0 6px">🛰️ 市場焦點雷達（名單外強勢股）</h2>
          <div style="font-size:.85rem;color:#7f8c8d;margin-bottom:8px">從今日台股新聞自動抓出：被 2 則以上報導且當日漲逾 5%、但不在你清單內的個股。題材股波動大，僅供掌握盤面話題。</div>
          {"".join(cards)}
        </section>
        '''

    earnings = data.get("earnings", [])
    earnings_html = ""
    if earnings:
        rows = "".join([
            f'<tr>'
            f'<td style="padding:6px;font-weight:bold">{e["date_zh"]}</td>'
            f'<td style="padding:6px">{e["code"]} {e["name"]}</td>'
            f'<td style="padding:6px;color:{_color(-e["days_until"])}">還有 {e["days_until"]} 天</td>'
            f'</tr>'
            for e in earnings[:10]
        ])
        earnings_html = f'''
        <section style="background:#fff;border:1px solid #E4DCCB;border-radius:10px;padding:16px;margin-bottom:20px">
          <h2 style="color:#1F6E63;font-size:1.15rem;margin:0 0 10px">📅 近 7 日法說會（追蹤標的）</h2>
          <table style="width:100%;border-collapse:collapse;font-size:.9rem">
            <thead><tr style="background:#EAF3F1">
              <th style="text-align:left;padding:6px">日期</th>
              <th style="text-align:left;padding:6px">代號名稱</th>
              <th style="text-align:left;padding:6px">倒數</th>
            </tr></thead>
            <tbody>{rows}</tbody>
          </table>
        </section>
        '''

    left_blocks = "".join([
        _render_sell_triggers(data["holdings"]),
        _render_discipline(data["holdings"]),
        _render_concentration(data["holdings"]),
        sold_alerts_html,
        (
            f'''<section style="background:#fff;border:1px solid #E4DCCB;border-radius:10px;padding:16px;margin-bottom:20px">
    <h2 style="color:#1F6E63;font-size:1.1rem;margin:0 0 10px">📤 已賣仍關注（{len(data["sold"])} 支）</h2>
    {render_table(data["sold"])}
  </section>'''
            if data["sold"] else ""
        ),
    ])
    if not left_blocks.strip():
        left_blocks = '''
        <section style="background:#fff;border:1px solid #E4DCCB;border-radius:10px;padding:16px;margin-bottom:20px;color:#7f8c8d;font-size:.92rem">
          目前尚未設定持股。若要追蹤帳面損益與賣方訊號，打開倉庫的 <b>config.json</b> 在 <code>holdings</code> 填入持股即可。
        </section>
        '''

    right_blocks = "".join([
        radar_html,
        hot_news_html,
        earnings_html,
        f'''<section style="background:#fff;border:1px solid #E4DCCB;border-radius:10px;padding:16px;margin-bottom:20px">
    <h2 style="color:#1F6E63;font-size:1.1rem;margin:0 0 10px">🏆 清單內強勢股 TOP 5（5日累計漲幅）</h2>
    <ul style="margin:0;padding-left:20px">{top_html}</ul>
  </section>''',
        f'''<section style="background:#fff;border:1px solid #E4DCCB;border-radius:10px;padding:16px;margin-bottom:20px">
    <h2 style="color:#1F6E63;font-size:1.1rem;margin:0 0 10px">💎 短線超賣觀察（RSI &lt; 35）</h2>
    <ul style="margin:0;padding-left:20px">{oversold_html}</ul>
  </section>''',
        _render_entry_scan(data.get("sold", []) + data.get("watching", [])),
    ])

    holdings_detail_html = (
        f'''
  <section style="background:#fff;border:1px solid #E4DCCB;border-radius:10px;padding:16px;margin-bottom:20px">
    <h2 style="color:#1F6E63;font-size:1.1rem;margin:0 0 10px">⭐ 目前持有｜對成本損益</h2>
    {render_holdings_table(data["holdings"])}
    {_render_buy_reasons(data["holdings"])}
  </section>'''
        if data["holdings"] else ""
    )

    return f"""<!DOCTYPE html>
<html lang="zh-Hant"><head><meta charset="UTF-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>{report_title} {date_str}</title></head>
<body style="font-family:'Microsoft JhengHei',system-ui,sans-serif;background:#FBF7EF;color:#2C4A46;line-height:1.7;padding:20px;margin:0">
<div style="max-width:1180px;margin:0 auto">

  <header style="border-bottom:2px solid #1F6E63;padding-bottom:12px;margin-bottom:20px">
    <div style="color:#E8833A;font-size:.8rem;letter-spacing:.15em;font-weight:bold">DAILY STOCK BRIEF · 盤前自動晨報</div>
    <h1 style="color:#1F6E63;margin:.2em 0">📈 {report_title}</h1>
    <div style="color:#7f8c8d;font-size:.9rem">{date_str}（週{weekday_zh}）｜產出於 {now.strftime('%H:%M')} (Asia/Taipei)</div>
  </header>

  {_data_status_banner(data)}

  {_render_preopen(data)}

  <section style="background:#fff;border:1px solid #E4DCCB;border-radius:10px;padding:16px;margin-bottom:20px">
    <h2 style="color:#1F6E63;font-size:1.1rem;margin:0 0 10px">📊 大盤一句話</h2>
    <div style="font-size:1rem">{market_html}</div>
  </section>

  {_render_observation()}

  {_render_today_action(data["holdings"])}

  <div style="font-size:0;text-align:center;margin:0 -8px">
    {_column("💼 我的持股", "賣方訊號、紀律、集中度", left_blocks)}
    {_column("🛰️ 市場觀察", "雷達、動能話題、強勢與超賣", right_blocks)}
  </div>

  <div style="color:#7f8c8d;font-size:.85rem;letter-spacing:.1em;font-weight:bold;margin:6px 0 10px">📋 明細表</div>

  {holdings_detail_html}

  <section style="background:#fff;border:1px solid #E4DCCB;border-radius:10px;padding:16px;margin-bottom:20px">
    <h2 style="color:#1F6E63;font-size:1.1rem;margin:0 0 10px">👀 關注清單</h2>
    {render_table(data["watching"])}
  </section>

  {_render_chain_map(config, data)}

  <section style="background:#fff;border:1px solid #E4DCCB;border-radius:10px;padding:16px;margin-bottom:20px">
    <h2 style="color:#1F6E63;font-size:1.1rem;margin:0 0 10px">🌐 美股科技大股對照</h2>
    {render_table(data["us_ai"])}
  </section>

  <section style="background:#fff;border:1px solid #E4DCCB;border-radius:10px;padding:16px;margin-bottom:20px">
    <h2 style="color:#1F6E63;font-size:1.1rem;margin:0 0 10px">📚 延伸閱讀</h2>
    <ul style="margin:0;padding-left:20px">{news_html}</ul>
  </section>

  <footer style="border-top:1px dashed #E4DCCB;padding-top:12px;font-size:.8rem;color:#7f8c8d;margin-top:20px">
    ⚠️ 本報告只整理公開行情與技術指標，<strong>不構成任何買賣建議</strong>，所有投資決策請自行判斷。<br>
    📖 <strong>訊號怎麼看</strong>：🔥/📈 動能轉強｜📉/⚠️ 走弱｜💎 超賣觀察｜⚠️ RSI 超買注意｜📊 量能放大<br>
    💰 資料來源：FinMind / Yahoo Finance / twstock / 鉅亨網｜Made by Chrissy Liu
  </footer>
</div>
</body></html>"""


# ============================================================
# 主流程
# ============================================================

def _cache_path() -> Path:
    return Path(__file__).parent / "out" / f"cache_{taipei_now().strftime('%Y%m%d')}.json"


def _resolve_tw_code(bare_code: str) -> tuple:
    name = bare_code
    suffix = ".TW"
    try:
        import twstock
        info = twstock.codes.get(bare_code)
        if info:
            name = info.name or bare_code
            suffix = ".TWO" if info.market == "上櫃" else ".TW"
    except Exception:
        pass
    return bare_code + suffix, name


def find_hot_radar_stocks(config: dict, news_items: list) -> list:
    """市場焦點雷達：找出名單外、被多則新聞提到且當日強勢的個股。"""
    cfg = config.get("hot_stock_radar", {})
    if not cfg.get("enabled", False):
        return []
    min_reports = cfg.get("min_reports", 2)
    min_change = cfg.get("min_change_pct", 5.0)

    known = set()
    for grp in ("holdings", "sold_but_watching", "watching_not_owned", "peer_reference"):
        for s in config.get(grp, []):
            known.add(str(s["code"]).split(".")[0])

    candidates = aggregate_news_codes(news_items, exclude_codes=known, min_reports=min_reports)
    hot = []
    for c in candidates[:15]:
        full_code, name = _resolve_tw_code(c["code"])
        sd = fetch_stock_data(full_code, {"name": name, "category": "市場焦點(名單外)"})
        if sd.get("error"):
            continue
        chg = sd.get("change_pct") or 0
        if chg < min_change:
            continue
        sd["news_count"] = c["count"]
        sd["news_titles"] = c["titles"]
        hot.append(sd)
    hot.sort(key=lambda s: s.get("change_pct") or 0, reverse=True)
    return hot[:5]


def gather_data(config: dict) -> tuple:
    data = fetch_all(config)
    print("抓價 + 算指標 OK")

    inst_n = 0
    for grp in ("holdings", "sold", "watching"):
        for s in data.get(grp, []):
            if not s.get("error"):
                s["inst_net3"] = fetch_institutional_net3(s["code"])
                if s["inst_net3"] is not None:
                    inst_n += 1
    print(f"法人買賣超 OK：{inst_n} 支有資料")

    news = fetch_news_smart(config)
    print(f"抓新聞 OK：{len(news)} 條")

    all_stocks = data["holdings"] + data["sold"] + data["watching"]
    news = enrich_news_with_stocks(news, all_stocks)
    data["hot_with_news"] = find_hot_stocks_with_news(all_stocks, news, r5_threshold=5.0)
    print(f"新聞聯動：{len(data['hot_with_news'])} 支動能個股有相關新聞")

    try:
        data["hot_radar"] = find_hot_radar_stocks(config, news)
        print(f"市場焦點雷達：名單外強勢股 {len(data['hot_radar'])} 支")
    except Exception as e:
        print(f"市場焦點雷達失敗：{e}")
        data["hot_radar"] = []

    all_codes = [s["code"] for s in all_stocks]
    try:
        data["earnings"] = fetch_upcoming_earnings(days_ahead=7, stock_codes=all_codes)
    except Exception as e:
        print(f"法說會抓取失敗：{e}")
        data["earnings"] = []
    print(f"法說會：近 7 日有 {len(data['earnings'])} 場涉及追蹤標的")

    data["tx_night"] = fetch_tx_night()
    if data["tx_night"].get("error"):
        print(f"台指期夜盤：{data['tx_night']['error']}")
    else:
        print(f"台指期夜盤 OK：{data['tx_night'].get('night_close')}（夜盤 {data['tx_night'].get('diff')} 點）")
    return data, news


def main():
    print(f"[{taipei_now().isoformat()}] 開始產出每日股票晨報")
    config = load_config()
    print(
        f"讀 config OK：持有 {len(config.get('holdings', []))} 支、"
        f"關注 {len(config.get('watching_not_owned', []))} 支"
    )

    dry = "--dry-run" in sys.argv
    force_fresh = "--fresh" in sys.argv
    cache = _cache_path()

    data = news = None
    if not dry and not force_fresh and cache.exists():
        try:
            cached = json.loads(cache.read_text(encoding="utf-8"))
            data, news = cached["data"], cached["news"]
            print(f"沿用今早資料快取 {cache.name}")
        except Exception as e:
            print(f"快取讀取失敗（改重抓）：{e}")
            data = news = None

    if data is None:
        data, news = gather_data(config)
        try:
            cache.parent.mkdir(exist_ok=True)
            cache.write_text(json.dumps({"data": data, "news": news}, ensure_ascii=False), encoding="utf-8")
            print(f"資料寫入快取 {cache.name}")
        except Exception as e:
            print(f"快取寫入失敗（不影響本次）：{e}")

    html = generate_html(config, data, news)
    print(f"產出 HTML OK：{len(html):,} 字元")

    if dry:
        out_path = Path(__file__).parent / "out" / f"brief_{taipei_now().strftime('%Y%m%d_%H%M%S')}.html"
        out_path.parent.mkdir(exist_ok=True)
        out_path.write_text(html, encoding="utf-8")
        print(f"[DRY RUN] 寫入 {out_path}")
        return

    report_title = config.get("sender_name", "每日股票晨報")
    subject = f"📈 {report_title} {taipei_now().strftime('%Y-%m-%d')}"
    recipient = (
        os.environ.get("RECIPIENT_EMAIL", "").strip()
        or config.get("recipient", "").strip()
        or os.environ.get("GMAIL_ADDRESS", "").strip()
    )
    msg_id = send_html_mail(
        to=recipient,
        subject=subject,
        html_body=html,
        sender_name=report_title,
        cc=[] if "--no-cc" in sys.argv else config.get("cc", []),
    )
    print(f"寄信成功：{msg_id}")


if __name__ == "__main__":
    main()
