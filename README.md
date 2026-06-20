# 要吃什麼？餐廳隨機抽取網站

[![Deploy to Render](https://render.com/images/deploy-to-render-button.svg)](https://render.com/deploy?repo=https://github.com/jay940106happy/restaurant)

這個專案是我做的一個簡單小網站，主要是解決「不知道今天要吃什麼」的問題。使用者可以選擇縣市和地區，或是使用目前定位，系統會從餐廳資料裡面隨機抽出一間店，並顯示地址、電話、營業時間和地圖位置。

## 專案功能

- 可以依照「縣市 / 地區」抽餐廳
- 可以用目前定位，設定附近幾公里內抽餐廳
- 抽到的店家會顯示在地圖上
- 可以連到 Google 地圖查看店家位置
- 如果資料有提供，也會顯示電話、營業時間、網站和 OSM 來源
- 餐廳資料使用 OpenStreetMap / Overpass API 取得

## 使用技術

- Python
- FastAPI
- Uvicorn
- Vue 3
- Leaflet 地圖
- OpenStreetMap 資料
- NumPy / SciPy（用來輔助處理附近位置和區域資料）

## 專案結構

```text
餐廳/
├── app.py                 # 後端 API 和網頁伺服器
├── get_data.py            # 抓取 OpenStreetMap 餐廳資料的程式
├── frontend/
│   ├── index.html         # 前端頁面
│   ├── main.js            # 前端互動邏輯
│   └── styles.css         # 樣式
├── data/
│   ├── taiwan_all.geojson # 合併後的全台餐廳資料
│   ├── counties/          # 各縣市 GeoJSON
│   ├── raw/               # 原始 Overpass 回傳資料
│   └── manifest.json      # 資料抓取摘要
└── README.md
```

## 安裝方式

先確認電腦有安裝 Python，然後在專案資料夾執行：

```bash
pip install fastapi "uvicorn[standard]" numpy scipy requests
```

## 執行網站

在專案資料夾執行：

```bash
python -m uvicorn app:app --host 127.0.0.1 --port 8000 --reload
```

執行成功後，打開瀏覽器進入：

```text
http://127.0.0.1:8000
```

## 部署到 Render

這個專案已經有放 `render.yaml`，所以可以直接用 Render 部署。

1. 到 GitHub 專案首頁按 README 上方的 `Deploy to Render` 按鈕
2. 登入 Render，並授權讀取這個 GitHub repo
3. 確認 Blueprint 內容後按下部署
4. 部署完成後，Render 會給一個 `onrender.com` 網址

部署設定大概是：

```text
Build Command: pip install -r requirements.txt
Start Command: uvicorn app:app --host 0.0.0.0 --port $PORT
Health Check: /api/health
```

## 更新餐廳資料

如果想重新抓 OpenStreetMap 的餐廳資料，可以執行：

```bash
python get_data.py --skip-existing --max-retries 8 --sleep 2 --endpoint-sleep 0.8
```

這個指令會依照各縣市抓資料，並把結果整理到 `data/` 資料夾。如果資料已經存在，`--skip-existing` 會先跳過，避免每次都重新抓全部資料。

## API 簡單說明

| 路徑 | 方法 | 功能 |
| --- | --- | --- |
| `/` | GET | 顯示前端頁面 |
| `/api/meta` | GET | 取得地區、預設座標、半徑限制等資料 |
| `/api/restaurants` | GET | 查詢餐廳清單 |
| `/api/draw` | POST | 隨機抽出一間餐廳 |
| `/api/health` | GET | 檢查後端是否正常 |
