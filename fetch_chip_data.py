import csv
from datetime import datetime, timedelta, timezone
import io
import json
import os
import re
import time
import ddddocr
import requests
import urllib3

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

TWT = timezone(timedelta(hours=8))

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
HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
        " (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
    )
}

ocr = ddddocr.DdddOcr(show_ad=False)


def load_existing_data():
  if os.path.exists(DATA_PATH):
    try:
      with open(DATA_PATH, "r", encoding="utf-8") as f:
        return json.load(f)
    except Exception:
      pass
  return {"stocks": {}}


def fetch_twse_ohlcv(stock_id: str, months: int = 4):
  """證交所 (TWSE) 官方個股日成交資訊接口"""
  records = {}
  now = datetime.now(TWT)
  for m in range(months - 1, -1, -1):
    dt = now.replace(day=1) - timedelta(days=m * 28)
    date_param = dt.strftime("%Y%m01")
    url = f"https://www.twse.com.tw/exchangeReport/STOCK_DAY?response=json&date={date_param}&stockNo={stock_id}"
    try:
      res = requests.get(
          url, headers=HEADERS, timeout=15, verify=False
      ).json()
      if res.get("stat") == "OK":
        for row in res.get("data", []):
          if "--" in row[3]:
            continue
          y, mo, d = row[0].split("/")
          d_str = f"{int(y) + 1911}-{mo}-{d}"
          records[d_str] = {
              "date": d_str,
              "open": float(row[3].replace(",", "")),
              "high": float(row[4].replace(",", "")),
              "low": float(row[5].replace(",", "")),
              "close": float(row[6].replace(",", "")),
              "volume": round(int(row[1].replace(",", "")) / 1000),
          }
    except Exception as e:
      print(f"[{stock_id}] TWSE OHLCV 錯誤: {e}")
    time.sleep(1.5)
  return sorted(records.values(), key=lambda x: x["date"])[-KEEP_DAYS:]


def fetch_tpex_ohlcv(stock_id: str, months: int = 4):
  """櫃買中心 (TPEx) 官方個股日成交資訊接口"""
  records = {}
  now = datetime.now(TWT)
  for m in range(months - 1, -1, -1):
    dt = now.replace(day=1) - timedelta(days=m * 28)
    roc_y = dt.year - 1911
    date_param = f"{roc_y}/{dt.strftime('%m')}/01"
    url = f"https://www.tpex.org.tw/web/stock/aftertrading/daily_trading_info/st43_result.php?l=zh-tw&d={date_param}&stkno={stock_id}"
    try:
      res = requests.get(
          url, headers=HEADERS, timeout=15, verify=False
      ).json()
      for row in res.get("aaData", []):
        if "--" in row[3]:
          continue
        y, mo, d = row[0].split("/")
        d_str = f"{int(y) + 1911}-{mo}-{d}"
        records[d_str] = {
            "date": d_str,
            "open": float(row[3].replace(",", "")),
            "high": float(row[4].replace(",", "")),
            "low": float(row[5].replace(",", "")),
            "close": float(row[6].replace(",", "")),
            "volume": round(int(row[1].replace(",", ""))),
        }
    except Exception as e:
      print(f"[{stock_id}] TPEx OHLCV 錯誤: {e}")
    time.sleep(1.5)
  return sorted(records.values(), key=lambda x: x["date"])[-KEEP_DAYS:]


def fetch_twse_official_broker_csv(stock_id: str, max_retries: int = 5):
  """證交所官方「券商分點買賣日報表查詢系統」(bsr.twse.com.tw) CSV 下載"""
  base_url = "https://bsr.twse.com.tw/single/"
  sess = requests.Session()
  sess.headers.update(HEADERS)

  for attempt in range(max_retries):
    try:
      r_page = sess.get(base_url, timeout=15, verify=False)
      html = r_page.text

      m_vs = re.search(r'id="__VIEWSTATE"\s+value="([^"]+)"', html)
      m_vsg = re.search(r'id="__VIEWSTATEGENERATOR"\s+value="([^"]+)"', html)
      m_ev = re.search(r'id="__EVENTVALIDATION"\s+value="([^"]+)"', html)
      m_cap = re.search(r'src="(CaptchaImage\.aspx\?guid=[^"]+)"', html)

      if not (m_vs and m_ev and m_cap):
        time.sleep(2)
        continue

      cap_url = base_url + m_cap.group(1)
      img_bytes = sess.get(cap_url, timeout=15, verify=False).content
      captcha_code = ocr.classification(img_bytes).strip().upper()

      payload = {
          "__VIEWSTATE": m_vs.group(1),
          "__VIEWSTATEGENERATOR": m_vsg.group(1) if m_vsg else "",
          "__EVENTVALIDATION": m_ev.group(1),
          "RadioButton_Normal": "RadioButton_Normal",
          "TextBox_Stkno": stock_id,
          "CaptchaControl1": captcha_code,
          "btnOK": "查詢",
      }

      r_post = sess.post(base_url, data=payload, timeout=15, verify=False)
      if "HyperLink_DownloadCSV" not in r_post.text:
        time.sleep(1.5)
        continue

      # 取得官方 CSV 下載連結並下載
      r_csv = sess.get(
          base_url + "download.aspx", timeout=15, verify=False
      )
      csv_text = r_csv.content.decode("big5", errors="ignore")

      # 解析官方 CSV 欄位（序號,券商,價格,買進股數,賣出股數 || 序號,券商,價格,買進股數,賣出股數）
      day_map = {}
      reader = csv.reader(io.StringIO(csv_text))
      for row in reader:
        # 每一列左右共有兩組分點成交明細
        pairs = [(row[1:5] if len(row) >= 5 else []), (row[7:11] if len(row) >= 11 else [])]
        for p in pairs:
          if len(p) == 4 and p[2].isdigit() and p[3].isdigit():
            # 券商欄位格式通常為 "9268 凱基台北"，保留完整名稱或去除代碼
            raw_broker = p[0].strip()
            b_name = re.sub(r"^[0-9A-Za-z]{4}\s*", "", raw_broker) or raw_broker
            buy_shares = int(p[2])
            sell_shares = int(p[3])
            if b_name not in day_map:
              day_map[b_name] = {"buy_sh": 0, "sell_sh": 0}
            day_map[b_name]["buy_sh"] += buy_shares
            day_map[b_name]["sell_sh"] += sell_shares

      # 彙總各分點總股數後再換算為「張」(除以 1000 四捨五入)，避免零股加總誤差
      result_map = {}
      for b_name, sh in day_map.items():
        b_lots = round(sh["buy_sh"] / 1000)
        s_lots = round(sh["sell_sh"] / 1000)
        if b_lots > 0 or s_lots > 0:
          result_map[b_name] = {"buy": b_lots, "sell": s_lots}

      if result_map:
        return result_map
    except Exception as e:
      print(f"[{stock_id}] TWSE 分點 CSV 第 {attempt + 1} 次嘗試異常: {e}")
    time.sleep(2)
  return {}


def fetch_tpex_official_broker_csv(stock_id: str, target_date_str: str):
  """櫃買中心 (TPEx) 官方券商分點買賣日報表 CSV 接口"""
  # target_date_str 格式為 YYYY-MM-DD，轉為民國年 YYY/MM/DD
  y, mo, d = target_date_str.split("-")
  roc_date = f"{int(y) - 1911}/{mo}/{d}"
  url = f"https://www.tpex.org.tw/web/stock/aftertrading/broker_trading/download_ALLCSV.php?curstk={stock_id}&stk_date={roc_date}"
  try:
    res = requests.get(url, headers=HEADERS, timeout=15, verify=False)
    if res.status_code != 200 or len(res.content) < 100:
      return {}
    csv_text = res.content.decode("big5", errors="ignore")
    day_map = {}
    reader = csv.reader(io.StringIO(csv_text))
    for row in reader:
      pairs = [(row[1:5] if len(row) >= 5 else []), (row[7:11] if len(row) >= 11 else [])]
      for p in pairs:
        if len(p) == 4 and p[2].replace(",", "").isdigit() and p[3].replace(",", "").isdigit():
          raw_broker = p[0].strip()
          b_name = re.sub(r"^[0-9A-Za-z]{4}\s*", "", raw_broker) or raw_broker
          buy_sh = int(p[2].replace(",", ""))
          sell_sh = int(p[3].replace(",", ""))
          if b_name not in day_map:
            day_map[b_name] = {"buy_sh": 0, "sell_sh": 0}
          day_map[b_name]["buy_sh"] += buy_sh
          day_map[b_name]["sell_sh"] += sell_sh

    result_map = {}
    for b_name, sh in day_map.items():
      b_lots = round(sh["buy_sh"] / 1000)
      s_lots = round(sh["sell_sh"] / 1000)
      if b_lots > 0 or s_lots > 0:
        result_map[b_name] = {"buy": b_lots, "sell": s_lots}
    return result_map
  except Exception as e:
    print(f"[{stock_id}] TPEx 分點 CSV 異常: {e}")
    return {}


def build_payload():
  existing = load_existing_data()
  stocks_out = existing.get("stocks", {})
  now_twt = datetime.now(TWT)

  for code, meta in WATCHLIST.items():
    market = meta["market"]
    print(f"正在從官方接口更新 {code} {meta['name']} ({market})...")
    prev_stock = stocks_out.get(code, {})

    ohlcv = (
        fetch_twse_ohlcv(code, months=4)
        if market == "上市"
        else fetch_tpex_ohlcv(code, months=4)
    )
    if not ohlcv:
      ohlcv = prev_stock.get("ohlcv", [])
    if not ohlcv:
      continue

    latest_trade_date = ohlcv[-1]["date"]
    valid_dates = {x["date"] for x in ohlcv}
    broker_daily = {
        d: b
        for d, b in prev_stock.get("brokerDaily", {}).items()
        if d in valid_dates
    }

    if market == "上市":
      day_map = fetch_twse_official_broker_csv(code)
    else:
      day_map = fetch_tpex_official_broker_csv(code, latest_trade_date)

    if day_map:
      broker_daily[latest_trade_date] = day_map
      print(f"  -> 成功取得官方 {latest_trade_date} 分點資料 ({len(day_map)} 家分點)")
    else:
      print(f"  -> {latest_trade_date} 尚未取得新分點資料（保留既有快取）")

    stocks_out[code] = {
        "name": meta["name"],
        "market": market,
        "ohlcv": ohlcv,
        "brokerDaily": broker_daily,
    }
    time.sleep(1.5)

  output = {
      "updated_at": now_twt.strftime("%Y-%m-%d %H:%M:%S TWT"),
      "source": "TWSE 臺灣證券交易所 & TPEx 櫃買中心官方接口",
      "stocks": stocks_out,
  }

  os.makedirs("data", exist_ok=True)
  with open(DATA_PATH, "w", encoding="utf-8") as f:
    json.dump(output, f, ensure_ascii=False, separators=(",", ":"))
  print("官方資料更新完成！")


if __name__ == "__main__":
  build_payload()