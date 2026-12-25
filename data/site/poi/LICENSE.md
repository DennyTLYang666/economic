# 地圖機能資料（data/site/poi/）授權說明

本資料夾的 POI（店家、車站、醫院、學校等機能點）取自 **OpenStreetMap**，經 Overpass API 查詢後由 eco-data 整理（分格、分類、只留有名稱的點）。

- 原始資料：© OpenStreetMap contributors — https://www.openstreetmap.org/copyright
- 本資料夾是 OpenStreetMap 的**衍生資料庫**，依 **Open Database License（ODbL）1.0** 提供：https://opendatacommons.org/licenses/odbl/1-0/
  - 你可以自由使用、分享、改作；公開使用時須標示「© OpenStreetMap contributors」。
  - 若公開散布改作後的資料庫，須同樣以 ODbL 提供。
- 每筆格式：`[緯度, 經度, 名稱, 大類, 類型, 中類, 來源, 小類, 屬性]`（來源空字串＝OSM；小類、情境定義在 `index.json` 的 `taxonomy`；屬性有「~」＝分類依名稱推測，外帶、座位等沒標＝未知）；大類 food 餐飲、daily 日常、transit 交通、health 醫療、culture 文化、other 其他；細分類（超商、停車場、診所牙醫…）的名稱、圖示、顏色在 `index.json` 的 `subs`；類型是 OSM 的標籤值（例如 convenience、bus_stop）。停車場、加油、廁所、ATM 等沒有名稱也收，名稱留空。
- 第 10 欄（有才有）：`{"w": 店家網站（OSM website／contact:website）, "q": 品牌 Wikidata ID（OSM brand:wikidata）, "d": 診療科別, "h": 看診時段（21 碼，星期一到日 × 上午、下午、晚上，1＝看診）, "t": 電話, "o": 營業時間}`；地圖卡的「官方品牌」只在 q 和 `taxonomy.brands[].qid` 相同時顯示，品牌官網取自 Wikidata P856。
- **餐飲補充**（第 7 欄有值的列）：OSM 沒收錄的在地餐飲，來自政府開放資料，依「政府資料開放授權條款－第 1 版」（https://data.gov.tw/license）使用，已和 OSM 去重（同名或名稱相近、距離近＝同一家，只顯示 OSM 那筆）：
  - `tour`：交通部觀光署 觀光資訊資料庫（餐飲）。
  - `fda`：衛生福利部食品藥物管理署 食品業者登錄資料集（餐飲場所）；地址以桃園市門牌位置坐標轉座標，只收比對到門牌的。**名稱是登記名稱，可能和招牌不同**。
  - `nhi`：衛生福利部中央健康保險署 健保特約醫事機構（診所、藥局）：機構名稱、診療科別、固定看診時段、電話；已去掉合約到期的，位置由門牌資料比對。**只有健保特約的，自費診所不在內；看診時段以診所公告為準**。
  - `mkt`：經濟部商業發展署 全國傳統市集名冊（位置由門牌資料比對；地址不完整的沒有放）。
  - `tyc`：桃園市政府 停車率（路外、路邊）。
  - `manual`：eco-data 手動補充（`config/poi_extra.json`）。
  - 每格 `index.json` 的 `x` 是補充點筆數；格子只有補充點、沒有 `at`＝OSM 還沒抓過。
  - `h` 是這格內容的識別碼：`h` 變了＝內容變了（筆數相同也看得出來），沒變就不用重抓。
- `l_<ix>_<iy>.js`（座標 → 里、鄰）由各縣市政府「門牌位置坐標」資料整理，`sch_<縣市>.js`（國中小學區）由各縣市教育局（處）公告的學區表整理，依政府資料開放授權條款使用或引用公告內容；**實際入學以學校與教育局公告為準**。
- 每格的抓取時間在 `index.json` 的 `tiles`；資料可能過期或不完整（OSM 在台灣的小店收錄不完整），**沒有資料不代表附近沒有**。
- 本資料夾不含任何客戶或個人資料。

---
This folder contains POI data extracted from OpenStreetMap (© OpenStreetMap contributors), made available under the Open Database License (ODbL) 1.0.
Rows with a 7th field are food places added from Taiwan government open data (Tourism Administration; Food and Drug Administration), Open Government Data License v1.0.
