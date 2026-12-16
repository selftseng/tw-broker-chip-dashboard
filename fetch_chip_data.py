from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
import json
import os
import re
import time
import requests
import urllib3

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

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
KEEP_DAYS = 90
BACKFILL_BROKER_DAYS = 10  # 首次執行或資料不足時，自動回溯補齊最近 10 個交易日分點

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
        " (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
    )
}


def load_existing_data():
  if os.path.exists(DATA_PATH):
    try:
      with open(DATA_PATH, "r", encoding="utf-8") as f:
        return json.load(f)
    except Exception:
      pass
  return {"stocks": {}}


def get_target_months(has_history: bool):
  """已有歷史資料時僅抓近 1~2 個月增量，首次建立時抓近 4 個月"""
  now = datetime.now(TWT)
  count = 2 if (has_history and now.day <= 7) else (1 if has_history else 4)
  months = []
  y, m = now.year, now.month
  for _ in range(count):
    months.append((y, m))
    m -= 1
    if m == 0:
      m = 12
      y -= 1
  return list(reversed(months))


def fetch_official_ohlcv(stock_id: str, market: str, prev_ohlcv: list):
  records = {row["date"]: row for row in prev_ohlcv}
  target_months = get_target_months(len(prev_ohlcv) >= 45)

  for y, m in target_months:
    if market == "上市":
      date_param = f"{y}{m:02d}01"
      url = f"https://www.twse.com.tw/exchangeReport/STOCK_DAY?response=json&date={date_param}&stockNo={stock_id}"
      try:
        res = requests.get(
            url, headers=HEADERS, timeout=10, verify=False
        ).json()
        if res.get("stat") == "OK":
          for row in res.get("data", []):
            if "--" in row[3]:
              continue
            ry, rmo, rd = row[0].split("/")
            d_str = f"{int(ry) + 1911}-{rmo}-{rd}"
            records[d_str] = {
                "date": d_str,
                "open": float(row[3].replace(",", "")),
                "high": float(row[4].replace(",", "")),
                "low": float(row[5].replace(",", "")),
                "close": float(row[6].replace(",", "")),
                "volume": round(int(row[1].replace(",", "")) / 1000),
            }
      except Exception as e:
        print(f"[{stock_id}] TWSE 抓取異常: {e}")
    else:
      roc_y = y - 1911
      date_param = f"{roc_y}/{m:02d}/01"
      url = f"https://www.tpex.org.tw/web/stock/aftertrading/daily_trading_info/st43_result.php?l=zh-tw&d={date_param}&stkno={stock_id}"
      try:
        res = requests.get(
            url, headers=HEADERS, timeout=10, verify=False
        ).json()
        for row in res.get("aaData", []):
          if "--" in row[3]:
            continue
          ry, rmo, rd = row[0].split("/")
          d_str = f"{int(ry) + 1911}-{rmo}-{rd}"
          records[d_str] = {
              "date": d_str,
              "open": float(row[3].replace(",", "")),
              "high": float(row[4].replace(",", "")),
              "low": float(row[5].replace(",", "")),
              "close": float(row[6].replace(",", "")),
              "volume": round(int(row[1].replace(",", ""))),
          }
      except Exception as e:
        print(f"[{stock_id}] TPEx 抓取異常: {e}")

  return sorted(records.values(), key=lambda x: x["date"])[-KEEP_DAYS:]


def parse_broker_table_html(html: str):
  """從 HTML 中解析左右兩側買超/賣超 Top 15 分點明細"""
  day_map = {}
  for r in re.findall(r"<tr[^>]*>(.*?)</tr>", html, re.S):
    cols = [
        re.sub(r"<[^>]+>|&nbsp;|\s+", "", c).replace(",", "")
        for c in re.findall(r"<td[^>]*>(.*?)</td>", r, re.S)
    ]
    if len(cols) >= 10:
      # 左側買超 Top 15: [券商, 買進, 賣出, 買賣超, 佔比]
      if cols[0] and cols[1].isdigit() and cols[2].isdigit():
        day_map[cols[0]] = {"buy": int(cols[1]), "sell": int(cols[2])}
      # 右側賣超 Top 15: [券商, 買進, 賣出, 買賣超, 佔比]
      if cols[5] and cols[6].isdigit() and cols[7].isdigit():
        day_map[cols[5]] = {"buy": int(cols[6]), "sell": int(cols[7])}
  return day_map


def fetch_broker_for_date(stock_id: str, target_date: str):
  """指定單一交易日 (YYYY-MM-DD) 抓取該日券商買賣超 Top 15"""
  dt = datetime.strptime(target_date, "%Y-%m-%d")
  # 網站區間參數格式為 YYYY-M-D（不補零）
  d_param = f"{dt.year}-{dt.month}-{dt.day}"
  url = f"https://fubon-ebrokerdj.fbs.com.tw/z/zc/zco/zco.djhtm?a={stock_id}&e={d_param}&f={d_param}"
  try:
    res = requests.get(url, headers=HEADERS, timeout=10, verify=False)
    html = res.content.decode("big5", errors="ignore")
    return parse_broker_table_html(html)
  except Exception as e:
    print(f"[{stock_id}] {target_date} 分點抓取異常: {e}")
    return {}


def process_single_stock(code: str, meta: dict, prev_stock: dict):
  market = meta["market"]
  ohlcv = fetch_official_ohlcv(code, market, prev_stock.get("ohlcv", []))
  if not ohlcv:
    return code, prev_stock

  valid_dates = [x["date"] for x in ohlcv]
  valid_set = set(valid_dates)

  # 保留有效期內的既有分點紀錄
  broker_daily = {
      d: b
      for d, b in prev_stock.get("brokerDaily", {}).items()
      if d in valid_set and len(b) > 0
  }

  # 若現在台灣時間早於 18:30，今日分點尚未公布，從已完成結算的交易日往回取 10 天
  now_twt = datetime.now(TWT)
  today_str = now_twt.strftime("%Y-%m-%d")
  settled_dates = [
      d
      for d in valid_dates
      if d < today_str
      or (d == today_str and (now_twt.hour > 18 or (now_twt.hour == 18 and now_twt.minute >= 30)))
  ]

  recent_target_dates = settled_dates[-BACKFILL_BROKER_DAYS:]
  missing_dates = [d for d in recent_target_dates if d not in broker_daily]

  fetched_count = 0
  for target_d in missing_dates:
    day_map = fetch_broker_for_date(code, target_d)
    if day_map:
      broker_daily[target_d] = day_map
      fetched_count += 1
    time.sleep(0.35)

  print(
      f"[{code} {meta['name']}] 日K {len(ohlcv)}筆 | 本次補齊 {fetched_count} 日分點"
      f" (累計 {len(broker_daily)} 日)"
  )

  return code, {
      "name": meta["name"],
      "market": market,
      "ohlcv": ohlcv,
      "brokerDaily": broker_daily,
  }


def build_payload():
  start_ts = datetime.now()
  existing = load_existing_data()
  stocks_out = existing.get("stocks", {})
  now_twt = datetime.now(TWT)

  with ThreadPoolExecutor(max_workers=3) as executor:
    futures = [
        executor.submit(
            process_single_stock, code, meta, stocks_out.get(code, {})
        )
        for code, meta in WATCHLIST.items()
    ]
    for fut in as_completed(futures):
      code, stock_data = fut.result()
      if stock_data:
        stocks_out[code] = stock_data

  output = {
      "updated_at": now_twt.strftime("%Y-%m-%d %H:%M:%S TWT"),
      "schedule": "Daily 05:00 TWT (UTC 21:00)",
      "stocks": stocks_out,
  }

  os.makedirs("data", exist_ok=True)
  with open(DATA_PATH, "w", encoding="utf-8") as f:
    json.dump(output, f, ensure_ascii=False, separators=(",", ":"))

  elapsed = (datetime.now() - start_ts).total_seconds()
  print(f"全部完成！總耗時: {elapsed:.1f} 秒")


if __name__ == "__main__":
  build_payload()
