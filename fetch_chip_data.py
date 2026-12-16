import json
import os
import time
from datetime import datetime, timedelta, timezone
import requests

# 台灣時間 UTC+8
TWT = timezone(timedelta(hours=8))

# 核心追蹤自選股清單（可隨時增減上市或上櫃代號）
WATCHLIST = {
    "1476": {"name": "儒鴻", "market": "上市"},
    "2330": {"name": "台積電", "market": "上市"},
    "2308": {"name": "台達電", "market": "上市"},
    "2383": {"name": "台光電", "market": "上市"},
    "3017": {"name": "奇鋐", "market": "上市"},
    "3008": {"name": "大立光", "market": "上市"},
    "2327": {"name": "國巨", "market": "上市"},
    "8069": {"name": "元太", "market": "上櫃"},
}

DATA_PATH = "data/chip_data.json"
KEEP_DAYS = 90  # 保留最近 90 個交易日


def load_existing_data():
  if os.path.exists(DATA_PATH):
    try:
      with open(DATA_PATH, "r", encoding="utf-8") as f:
        return json.load(f)
    except Exception:
      pass
  return {"stocks": {}}


def fetch_finmind(dataset: str, stock_id: str, start_date: str, token: str):
  url = "https://api.finmindtrade.com/api/v4/data"
  params = {
      "dataset": dataset,
      "data_id": stock_id,
      "start_date": start_date,
  }
  if token:
    params["token"] = token

  for attempt in range(3):
    try:
      res = requests.get(url, params=params, timeout=25)
      if res.status_code == 200:
        payload = res.json()
        if payload.get("status") == 200:
          return payload.get("data", [])
    except Exception as e:
      print(f"[{stock_id}] {dataset} 第 {attempt + 1} 次重試: {e}")
    time.sleep(2 * (attempt + 1))
  return []


def build_payload():
  token = os.getenv("FINMIND_TOKEN", "")
  existing = load_existing_data()
  stocks_out = existing.get("stocks", {})

  now_twt = datetime.now(TWT)
  # 抓近 14 天增量（若無舊資料則抓 120 天補足連假）
  default_start = (now_twt - timedelta(days=120)).strftime("%Y-%m-%d")
  inc_start = (now_twt - timedelta(days=14)).strftime("%Y-%m-%d")

  for code, meta in WATCHLIST.items():
    prev_stock = stocks_out.get(code, {})
    has_history = len(prev_stock.get("ohlcv", [])) >= 60
    fetch_start = inc_start if has_history else default_start

    print(f"正在更新 {code} {meta['name']} (起始日: {fetch_start})...")
    raw_prices = fetch_finmind("TaiwanStockPrice", code, fetch_start, token)
    time.sleep(0.8)  # 禮貌性間隔，避免觸發 API 速率限制
    raw_brokers = fetch_finmind(
        "TaiwanStockTradingDailyReport", code, fetch_start, token
    )
    time.sleep(0.8)

    if not raw_prices:
      print(f"警告: {code} 未取得新價格資料，保留既有快取。")
      continue

    # 合併日 K 線 (以 date 為鍵值去重並保留最新)
    ohlcv_map = {row["date"]: row for row in prev_stock.get("ohlcv", [])}
    for r in raw_prices:
      ohlcv_map[r["date"]] = {
          "date": r["date"],
          "open": float(r["open"]),
          "high": float(r["max"]),
          "low": float(r["min"]),
          "close": float(r["close"]),
          "volume": round(int(r["Trading_Volume"]) / 1000),
      }
    sorted_ohlcv = sorted(ohlcv_map.values(), key=lambda x: x["date"])[
        -KEEP_DAYS:
    ]
    valid_dates = {x["date"] for x in sorted_ohlcv}

    # 合併券商分點日報
    broker_daily = {
        d: b
        for d, b in prev_stock.get("brokerDaily", {}).items()
        if d in valid_dates
    }
    new_dates = {item["date"] for item in raw_brokers}
    for d in new_dates:
      if d in valid_dates:
        broker_daily[d] = {}

    for item in raw_brokers:
      d = item["date"]
      if d not in valid_dates:
        continue
      b_name = item["securities_trader"]
      buy_lots = round(int(item["buy"]) / 1000)
      sell_lots = round(int(item["sell"]) / 1000)
      if buy_lots == 0 and sell_lots == 0:
        continue
      if b_name not in broker_daily[d]:
        broker_daily[d][b_name] = {"buy": 0, "sell": 0}
      broker_daily[d][b_name]["buy"] += buy_lots
      broker_daily[d][b_name]["sell"] += sell_lots

    stocks_out[code] = {
        "name": meta["name"],
        "market": meta["market"],
        "ohlcv": sorted_ohlcv,
        "brokerDaily": broker_daily,
    }

  output = {
      "updated_at": now_twt.strftime("%Y-%m-%d %H:%M:%S TWT"),
      "schedule": "Daily 05:00 TWT (UTC 21:00)",
      "stocks": stocks_out,
  }

  os.makedirs("data", exist_ok=True)
  with open(DATA_PATH, "w", encoding="utf-8") as f:
    # 使用 separators=(',', ':') 壓縮空白字元，JSON 檔案體積可縮小約 35%~45%
    json.dump(output, f, ensure_ascii=False, separators=(",", ":"))
  print(f"更新完成，已寫入 {DATA_PATH}。")


if __name__ == "__main__":
  build_payload()
