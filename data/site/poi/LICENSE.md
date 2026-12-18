# 地圖機能資料（data/site/poi/）授權說明

本資料夾的 POI（店家、車站、醫院、學校等機能點）取自 **OpenStreetMap**，經 Overpass API 查詢後由 eco-data 整理（分格、分類、只留有名稱的點）。

- 原始資料：© OpenStreetMap contributors — https://www.openstreetmap.org/copyright
- 本資料夾是 OpenStreetMap 的**衍生資料庫**，依 **Open Database License（ODbL）1.0** 提供：https://opendatacommons.org/licenses/odbl/1-0/
  - 你可以自由使用、分享、改作；公開使用時須標示「© OpenStreetMap contributors」。
  - 若公開散布改作後的資料庫，須同樣以 ODbL 提供。
- 每筆格式：`[緯度, 經度, 名稱, 大類, 類型, 細分類]`；大類 food 餐飲、daily 日常、transit 交通、health 醫療、culture 文化、other 其他；細分類（超商、停車場、診所牙醫…）的名稱、圖示、顏色在 `index.json` 的 `subs`；類型是 OSM 的標籤值（例如 convenience、bus_stop）。停車場、加油、廁所、ATM 等沒有名稱也收，名稱留空。
- 每格的抓取時間在 `index.json` 的 `tiles`；資料可能過期或不完整（OSM 在台灣的小店收錄不完整），**沒有資料不代表附近沒有**。
- 本資料夾不含任何客戶或個人資料。

---
This folder contains POI data extracted from OpenStreetMap (© OpenStreetMap contributors), made available under the Open Database License (ODbL) 1.0.
