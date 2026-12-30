"""
股票分析引擎：從近 30 日歷史算出技術指標與訊號

技術指標：
- 5 日累計報酬（近期動能）
- 20 日累計報酬（月線趨勢）
- 5 日 / 20 日移動平均線（趨勢方向）
- RSI 14（相對強弱：>70 超買、<30 超賣）
- 成交量比（相對 20 日均量）

紀律：只描述訊號、不下買賣結論
"""

from typing import Optional


def calc_rsi(prices: list, period: int = 14) -> Optional[float]:
    """RSI 14 相對強弱指標。回傳 0-100，None 表示資料不足。"""
    if len(prices) < period + 1:
        return None
    gains, losses = [], []
    for i in range(1, len(prices)):
        diff = prices[i] - prices[i - 1]
        gains.append(max(diff, 0))
        losses.append(max(-diff, 0))
    avg_gain = sum(gains[-period:]) / period
    avg_loss = sum(losses[-period:]) / period
    if avg_loss == 0:
        return 100.0
    rs = avg_gain / avg_loss
    return 100 - (100 / (1 + rs))


def calc_indicators(prices: list, volumes: list) -> dict:
    """從價格與成交量陣列算出所有技術指標。"""
    if not prices or len(prices) < 2:
        return {"error": "資料不足"}

    close = prices[-1]
    prev_close = prices[-2]
    change = close - prev_close
    change_pct = (change / prev_close * 100) if prev_close else 0

    r5 = ((close - prices[-6]) / prices[-6] * 100) if len(prices) >= 6 else None
    r20 = ((close - prices[-21]) / prices[-21] * 100) if len(prices) >= 21 else None

    ma5 = sum(prices[-5:]) / 5 if len(prices) >= 5 else None
    ma20 = sum(prices[-20:]) / 20 if len(prices) >= 20 else None

    rsi = calc_rsi(prices, 14)

    avg_vol_20 = sum(volumes[-20:]) / 20 if len(volumes) >= 20 and sum(volumes[-20:]) > 0 else 0
    vol_ratio = (volumes[-1] / avg_vol_20) if avg_vol_20 else 1.0

    def _ma20_at(j):
        """j 天前的 20 日均價（j=0 為今日）。"""
        end = len(prices) - j
        return sum(prices[end - 20:end]) / 20 if end - 20 >= 0 else None

    days_above_ma20 = 0
    for j in range(0, 5):
        m = _ma20_at(j)
        if m is None:
            break
        if prices[len(prices) - 1 - j] >= m:
            days_above_ma20 += 1
        else:
            break

    ma20_now, ma20_5ago = _ma20_at(0), _ma20_at(4)
    ma20_rising = (ma20_now is not None and ma20_5ago is not None and ma20_now >= ma20_5ago)
    hold_prevlow = (prices[-1] > min(prices[-11:-1])) if len(prices) >= 11 else None
    vol_price_up = (change_pct > 0 and vol_ratio >= 1.1)

    return {
        "close": round(close, 2),
        "prev_close": round(prev_close, 2),
        "change": round(change, 2),
        "change_pct": round(change_pct, 2),
        "r5": round(r5, 2) if r5 is not None else None,
        "r20": round(r20, 2) if r20 is not None else None,
        "ma5": round(ma5, 2) if ma5 else None,
        "ma20": round(ma20, 2) if ma20 else None,
        "rsi": round(rsi, 1) if rsi is not None else None,
        "vol_ratio": round(vol_ratio, 2),
        "volume": int(volumes[-1]) if volumes else 0,
        "days_above_ma20": days_above_ma20,
        "ma20_rising": ma20_rising,
        "hold_prevlow": hold_prevlow,
        "vol_price_up": vol_price_up,
    }


def generate_signals(ind: dict) -> list:
    """從指標產出訊號短句清單，不下買賣結論。"""
    signals = []
    close = ind.get("close")
    r5 = ind.get("r5")
    r20 = ind.get("r20")
    ma20 = ind.get("ma20")
    rsi = ind.get("rsi")
    vol_ratio = ind.get("vol_ratio", 1.0)
    change_pct = ind.get("change_pct", 0)

    if r5 is not None:
        if r5 > 10:
            signals.append(f"🔥 5日累漲 {r5:+.1f}%，動能強")
        elif r5 > 5:
            signals.append(f"📈 5日累漲 {r5:+.1f}%，轉強")
        elif r5 < -10:
            signals.append(f"📉 5日累跌 {r5:.1f}%，弱勢")
        elif r5 < -5:
            signals.append(f"⚠️ 5日累跌 {r5:.1f}%，走弱")

    if r20 is not None and abs(r20) >= 10:
        emoji = "🚀" if r20 > 0 else "⛅"
        signals.append(f"{emoji} 20日 {r20:+.1f}%")

    if close and ma20:
        gap_ma20 = (close - ma20) / ma20 * 100
        if gap_ma20 > 5:
            signals.append(f"📈 站上 20日線 (價${close}, 線${ma20}, 高出 {gap_ma20:.1f}%)")
        elif gap_ma20 < -5:
            signals.append(f"📉 跌破 20日線 (價${close}, 線${ma20}, 低於 {gap_ma20:.1f}%)")

    if rsi is not None:
        if rsi > 75:
            signals.append(f"⚠️ RSI {rsi:.0f} 嚴重超買")
        elif rsi > 70:
            signals.append(f"⚠️ RSI {rsi:.0f} 超買區")
        elif rsi < 25:
            signals.append(f"💎 RSI {rsi:.0f} 嚴重超賣，觀察反彈")
        elif rsi < 30:
            signals.append(f"💎 RSI {rsi:.0f} 超賣區")

    if vol_ratio >= 2.5:
        direction = "推升" if change_pct > 0 else "殺盤" if change_pct < 0 else "換手"
        signals.append(f"📊 量能爆增 {vol_ratio:.1f}x（{direction}）")
    elif vol_ratio >= 1.8 and change_pct > 1:
        signals.append(f"📊 放量上攻 {vol_ratio:.1f}x")

    return signals


def rank_by_momentum(stocks: list, metric: str = "r5", top_n: int = 3) -> list:
    """依動能排序（近期漲幅最強）。"""
    valid = [s for s in stocks if s.get(metric) is not None and not s.get("error")]
    return sorted(valid, key=lambda s: s.get(metric, -999), reverse=True)[:top_n]


def find_oversold(stocks: list, rsi_max: float = 35) -> list:
    """找 RSI 超賣的標的。"""
    return [s for s in stocks if s.get("rsi") is not None and s.get("rsi") < rsi_max]


def category_avg(stocks: list, category_key: str = "category") -> dict:
    """依類別算平均近期報酬。"""
    from collections import defaultdict
    groups = defaultdict(list)
    for s in stocks:
        cat = s.get(category_key)
        r5 = s.get("r5")
        if cat and r5 is not None:
            groups[cat].append(r5)
    return {
        cat: {
            "avg_r5": round(sum(vals) / len(vals), 2),
            "count": len(vals),
            "best": round(max(vals), 2),
            "worst": round(min(vals), 2),
        }
        for cat, vals in groups.items()
    }


def close_to_buy_zone(sold_stock: dict, retracement_target: float = -15) -> bool:
    """已賣但關注的股票，20 日累計跌超過門檻就標記接近觀察區。"""
    r20 = sold_stock.get("r20")
    if r20 is None:
        return False
    return r20 <= retracement_target
