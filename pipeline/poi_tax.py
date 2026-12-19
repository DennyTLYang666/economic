# -*- coding: utf-8 -*-
"""地圖機能的大／中／小分類與情境（Denny 2026-12-19：餐飲要分更細、要有情境；大分類可全開／全關）。

層級：大類 cat（6 個，沿用舊的 food/daily/…）→ 中類 sub（poi.SUBS，畫面的分類鈕）→ 小類 cls（這裡的 CLS）。
每筆 POI 的第 8 欄＝小類 id、第 9 欄＝屬性（逗號分隔的代碼，見 ATTRS）；中類一律＝小類的上層（poi.to_poi 會對齊）。

判讀原則（和不動產判讀一樣分「事實」與「推測」）：
  - 依 OSM 標籤（amenity/shop/cuisine/healthcare…）分的＝標註；只靠名稱關鍵字分的＝推測，屬性帶「~」（料理別靠名稱推的帶「c~」）。
  - 外帶／內用、座位、24 小時、素食只在 OSM 有標時才記；沒標＝未知，畫面不可當成「沒有」或「不行」。
  - 補充來源（觀光署、食藥署）只有名稱，一律是推測。
情境（SCENARIOS）：一組小類＋（可選）屬性條件；畫面按情境鈕就只顯示符合的點。
"""
import re

# ---------- 小類：(id, 名稱, 圖示, 中類) ；順序＝畫面順序 ----------
CLS = [
    # 餐飲／吃飯（餐廳）
    ("bento", "便當自助餐", "🍱", "meal"), ("rice", "飯類（滷肉飯、燴飯、丼飯）", "🍚", "meal"), ("casual", "小吃店、食堂", "🥢", "meal"),
    ("stirfry", "中式合菜熱炒", "🥘", "meal"), ("hotpot", "火鍋", "🍲", "meal"), ("bbq", "燒烤鐵板燒", "🍖", "meal"),
    ("buffet", "吃到飽", "🍽️", "meal"), ("steak", "牛排西餐", "🥩", "meal"), ("intl", "異國料理（日韓泰越…）", "🍣", "meal"),
    ("seafood", "海鮮", "🦐", "meal"), ("veg", "素食", "🥬", "meal"), ("meal_other", "其他餐廳", "🍴", "meal"),
    # 麵食
    ("noodle", "麵店（牛肉麵、拉麵、麵線）", "🍜", "noodle"), ("dumpling", "水餃鍋貼包子", "🥟", "noodle"),
    # 早餐
    ("breakfast", "早餐店", "🍳", "breakfast"), ("brunch", "早午餐", "🥞", "breakfast"),
    # 速食
    ("burger", "漢堡炸雞", "🍔", "fastfood"), ("pizza", "披薩", "🍕", "fastfood"), ("fastfood_other", "其他速食", "🌭", "fastfood"),
    # 點心（多半外帶）
    ("fried", "鹹酥雞、炸物", "🍗", "snack"), ("oldsnack", "古早味點心（雙胞胎、甜甜圈、雞蛋糕）", "🍩", "snack"),
    ("savory", "鹹點滷味（蔥油餅、臭豆腐）", "🧆", "snack"), ("snack_other", "其他點心熟食", "🥡", "snack"),
    # 飲料
    ("tea", "手搖飲", "🧋", "drink"), ("juice", "果汁", "🥤", "drink"), ("drink_other", "其他飲料", "🥛", "drink"),
    # 咖啡茶館（可坐）
    ("coffee", "咖啡廳", "☕", "cafe"), ("teahouse", "茶館茶行", "🍵", "cafe"),
    # 甜點烘焙
    ("bakery", "麵包店", "🥐", "sweet"), ("cake", "蛋糕甜點", "🍰", "sweet"), ("icecream", "冰品豆花", "🍧", "sweet"),
    # 伴手禮
    ("gift", "伴手禮名產", "🎁", "gift"), ("confectionery", "糕餅舖（鳳梨酥、喜餅）", "🥮", "gift"),
    # 酒吧
    ("bar", "酒吧居酒屋", "🍺", "bar"),
    # 日常
    ("c711", "7-ELEVEN", "🏪", "conv"), ("cfamily", "全家", "🏪", "conv"), ("chilife", "萊爾富", "🏪", "conv"), ("cok", "OK 超商", "🏪", "conv"),
    ("conv_other", "其他超商", "🏪", "conv"),
    ("supermarket", "超市", "🛒", "market"), ("hyper", "量販店", "🛍️", "market"), ("mall", "百貨商場", "🏬", "market"),
    ("trad", "傳統市場", "🧺", "market"), ("fresh", "蔬果肉舖", "🥕", "market"),
    ("clothes", "服飾鞋包", "👕", "shop"), ("elec", "3C 電器", "📱", "shop"), ("home", "家居五金", "🔨", "shop"), ("books", "書店文具", "📚", "shop"),
    ("pet", "寵物用品", "🐾", "shop"), ("sports", "運動戶外", "⚽", "shop"), ("variety", "生活雜貨", "🧴", "shop"), ("shop_other", "其他商店", "🛍️", "shop"),
    ("hair", "美髮美容按摩", "💇", "service"), ("laundry", "洗衣", "🧺", "service"), ("parcel", "取貨物流", "📦", "service"),
    ("phone", "通訊行", "📶", "service"), ("optician", "眼鏡行", "👓", "service"), ("vet", "動物醫院", "🐶", "service"),
    ("funeral", "禮儀殯葬", "🕯️", "service"), ("service_other", "其他服務", "🧾", "service"),
    ("bank", "銀行", "🏦", "bank"), ("atm", "ATM", "💳", "bank"), ("post", "郵局", "📮", "bank"),
    ("carrepair", "汽車保養維修", "🔧", "car"), ("motoshop", "機車行", "🛵", "car"), ("wash", "洗車", "🚿", "car"), ("rental", "租車計程車", "🚕", "car"),
    ("cardeal", "汽車展售", "🚗", "car"),
    # 交通
    ("train", "火車站", "🚆", "rail"), ("hsr", "高鐵站", "🚄", "rail"), ("mrt", "捷運機場線", "🚇", "rail"),
    ("stop", "公車站牌", "🚏", "bus"), ("terminal", "轉運站", "🚌", "bus"),
    ("carpark", "停車場", "🅿️", "parking"), ("motopark", "機車停車", "🛵", "moto"),
    ("gas", "加油站", "⛽", "fuel"), ("ev", "充電站", "🔌", "fuel"), ("ubike", "公共自行車", "🚲", "bike"),
    # 醫療
    ("hospital", "醫院", "🏥", "hospital"),
    ("general", "一般診所", "🩺", "clinic"), ("dental", "牙醫", "🦷", "clinic"), ("tcm", "中醫", "🌿", "clinic"), ("rehab", "復健物理治療", "🦽", "clinic"),
    ("pharmacy", "藥局", "💊", "pharmacy"), ("drugstore", "藥妝店", "🧴", "pharmacy"),
    ("elder", "長照護理", "👵", "care"), ("child", "托嬰托育", "🍼", "care"), ("social", "社福機構", "🤝", "care"),
    # 學校、機關
    ("kinder", "幼兒園", "🧸", "school"), ("primary", "國小", "🏫", "school"), ("junior", "國中", "🏫", "school"), ("senior", "高中職", "🏫", "school"),
    ("univ", "大專院校", "🎓", "school"), ("school_other", "其他學校", "🏫", "school"),
    ("cram", "補習班", "✏️", "tutor"), ("lang", "語言補習", "🔤", "tutor"), ("art", "才藝（音樂、舞蹈、美術）", "🎹", "tutor"), ("drive", "駕訓班", "🚘", "tutor"),
    ("office", "公所市府機關", "🏛️", "gov"), ("police", "派出所", "👮", "gov"), ("fire", "消防隊", "🚒", "gov"), ("court", "法院", "⚖️", "gov"),
    ("community", "活動中心", "🏘️", "gov"), ("library", "圖書館", "📖", "gov"),
    ("toilet", "廁所", "🚻", "toilet"),
    # 休閒文化
    ("temple", "宮廟寺院", "⛩️", "worship"), ("shrine", "土地公廟", "🏮", "worship"), ("church", "教會教堂", "⛪", "worship"), ("worship_other", "其他宗教場所", "🛐", "worship"),
    ("park", "公園綠地", "🌳", "park"), ("playground", "兒童遊戲場", "🛝", "park"), ("gym", "健身運動中心", "🏋️", "park"), ("pool", "游泳池", "🏊", "park"),
    ("stadium", "體育場", "🏟️", "park"),
    ("sight", "景點", "📸", "sight"), ("museum", "博物館美術館", "🏛️", "sight"), ("culture", "劇場影城藝文", "🎭", "sight"), ("camp", "露營野餐", "🏕️", "sight"),
    ("hotel", "飯店旅館", "🏨", "stay"), ("bnb", "民宿", "🏡", "stay"), ("motel", "汽車旅館", "🏩", "stay"),
    ("other", "其他", "📍", "other"),
]
CLS_INFO = {c[0]: c for c in CLS}
CLS_OF_SUB = {}
for _c in CLS:
    CLS_OF_SUB.setdefault(_c[3], []).append(_c[0])
FOOD_SUBS = ["meal", "noodle", "breakfast", "fastfood", "snack", "drink", "cafe", "sweet", "gift", "bar"]
FOOD_CLS = [c[0] for c in CLS if c[3] in FOOD_SUBS]
# 「其他」小類：分不出來時用（每個中類都要有一個預設）
DEFAULT_CLS = {"meal": "meal_other", "noodle": "noodle", "breakfast": "breakfast", "fastfood": "fastfood_other", "snack": "snack_other",
               "drink": "drink_other", "cafe": "coffee", "sweet": "cake", "gift": "gift", "bar": "bar",
               "conv": "conv_other", "market": "supermarket", "shop": "shop_other", "service": "service_other", "bank": "bank", "car": "carrepair",
               "rail": "train", "bus": "stop", "parking": "carpark", "moto": "motopark", "fuel": "gas", "bike": "ubike",
               "hospital": "hospital", "clinic": "general", "pharmacy": "pharmacy", "care": "social",
               "school": "school_other", "tutor": "cram", "gov": "office", "toilet": "toilet",
               "worship": "worship_other", "park": "park", "sight": "sight", "stay": "hotel", "other": "other"}

# ---------- 屬性代碼（第 9 欄，逗號分隔） ----------
ATTRS = {
    "~": "分類是依名稱推測（不是 OSM 標註）",
    "to": "只外帶（OSM 標註）", "ty": "可外帶（OSM 標註）", "tn": "不外帶（OSM 標註）",
    "si": "有室內座位（OSM 標註）", "sn": "沒有室內座位（OSM 標註）", "so": "有戶外座位（OSM 標註）",
    "h24": "24 小時（OSM 標註）", "vg": "素食（OSM 標註或名稱）", "br": "連鎖品牌（OSM 標註）",
    "tw": "台式", "cn": "中式", "hk": "港式", "jp": "日式", "kr": "韓式", "sea": "東南亞", "in": "印度", "west": "西式", "us": "美式",
    "c~": "料理別是依名稱推測",
}
CUISINES = ["tw", "cn", "hk", "jp", "kr", "sea", "in", "west", "us"]

# ---------- 情境：(id, 名稱, 圖示, 群組, 小類, 需要任一屬性, 排除屬性, 說明) ----------
_MEALISH = [c for c in FOOD_CLS if CLS_INFO[c][3] in ("meal", "noodle", "breakfast", "fastfood")]
_CONV = CLS_OF_SUB["conv"]
SCENARIOS = [
    ("togo", "訂飲料帶了就走", "🥤", "吃喝", ["tea", "juice", "drink_other", "coffee"], [], ["tn"], "手搖飲多半只外帶；咖啡廳能不能外帶看 OSM 標註，沒標＝未知。"),
    ("sit", "坐下來喝東西、談事情", "☕", "吃喝", ["coffee", "teahouse", "cake"], [], ["to", "sn"],
     "依類型推測可內用（咖啡廳、茶館、甜點店）；標了「只外帶」的不列。座位、安靜程度以現場為準。"),
    ("buffet", "吃到飽", "🍽️", "吃喝", ["buffet"], [], [], "多半靠名稱判斷（推測）。"),
    ("rice", "想吃飯", "🍚", "吃喝", ["bento", "rice", "casual", "stirfry"], [], [], ""),
    ("noodles", "想吃麵", "🍜", "吃喝", ["noodle", "dumpling"], [], [], ""),
    ("snack", "買點心（鹹酥雞、雙胞胎…）", "🍢", "吃喝", ["fried", "oldsnack", "savory", "snack_other", "bakery", "icecream"], [], [], ""),
    ("souvenir", "買伴手禮", "🎁", "吃喝", ["gift", "confectionery"], [], [], "伴手禮店、糕餅舖；麵包店、蛋糕店到「甜點烘焙」看。"),
    ("cheap", "平日午晚餐、經濟實惠", "💰", "吃喝", ["bento", "rice", "casual", "noodle", "dumpling"], [], [],
     "依類型推測（便當、自助餐、小吃、麵店），沒有價格資料。"),
    ("morning", "吃早餐", "🍳", "吃喝", ["breakfast", "brunch"], [], [], ""),
    ("treat", "聚餐請客", "🥂", "吃喝", ["stirfry", "hotpot", "bbq", "buffet", "steak", "seafood", "intl"], [], [], ""),
    ("vegan", "素食", "🥬", "吃喝", FOOD_CLS, ["vg"], [], "OSM 標了素食、或名稱有素食／蔬食的。"),
    ("allday", "24 小時", "🌙", "吃喝", FOOD_CLS + _CONV, ["h24"], [], "只列 OSM 有標 24 小時的；沒標不代表沒開。"),
    ("c_tw", "台式", "🇹🇼", "料理", _MEALISH, ["tw"], [], "料理別：OSM 標註或名稱推測；沒標的不會列出（未知）。"),
    ("c_cn", "中式、港式", "🥟", "料理", _MEALISH, ["cn", "hk"], [], ""),
    ("c_jp", "日式", "🍣", "料理", _MEALISH, ["jp"], [], ""),
    ("c_kr", "韓式", "🇰🇷", "料理", _MEALISH, ["kr"], [], ""),
    ("c_sea", "東南亞、印度", "🍛", "料理", _MEALISH, ["sea", "in"], [], ""),
    ("c_west", "西式、美式", "🍝", "料理", _MEALISH, ["west", "us"], [], ""),
    ("daily", "買日用品", "🧴", "生活", _CONV + ["supermarket", "hyper", "drugstore", "variety"], [], [], ""),
    ("groceries", "買菜", "🥕", "生活", ["trad", "fresh", "supermarket", "hyper"], [], [], ""),
    ("errand", "寄件取件、繳費", "📦", "生活", _CONV + ["post", "parcel"], [], [], ""),
    ("cash", "領錢", "💵", "生活", ["atm", "bank", "post"] + _CONV, [], [], "超商多半有 ATM（推測）。"),
    ("gov", "洽公", "🏛️", "生活", ["office", "police", "court", "post", "community"], [], [], ""),
    ("park_car", "找停車位", "🅿️", "交通", ["carpark", "motopark"], [], [], ""),
    ("refuel", "加油、充電", "⛽", "交通", ["gas", "ev"], [], [], ""),
    ("ride", "搭車", "🚉", "交通", ["train", "hsr", "mrt", "terminal", "ubike"], [], [], "公車站牌很多，要看請到分類打開。"),
    ("carcare", "保養洗車", "🔧", "交通", ["carrepair", "motoshop", "wash"], [], [], ""),
    ("doctor", "看醫生、拿藥", "🩺", "醫療", ["hospital", "general", "dental", "tcm", "rehab", "pharmacy"], [], [], ""),
    ("kids", "帶小孩", "🧒", "醫療", ["playground", "park", "kinder", "child", "art"], [], [], ""),
    ("elders", "長輩照護", "👵", "醫療", ["elder", "hospital", "rehab", "pharmacy", "social"], [], [], ""),
    ("toilet", "找廁所", "🚻", "生活", ["toilet"], [], [], "只有 OSM 標了公廁的；超商、加油站的廁所沒收。"),
    ("exercise", "運動散步", "🏃", "休閒", ["park", "gym", "pool", "stadium"], [], [], ""),
    ("pray", "拜拜", "⛩️", "休閒", ["temple", "shrine", "worship_other"], [], [], ""),
    ("fun", "景點、看展、看電影", "📸", "休閒", ["sight", "museum", "culture", "camp"], [], [], ""),
    ("sleep", "住宿", "🏨", "休閒", ["hotel", "bnb", "motel"], [], [], ""),
]

# ---------- 名稱關鍵字 ----------
def _rx(s):
    return re.compile(s, re.I)


# 強關鍵字：名稱寫明了就以名稱為準（例：日式吃到飽 → 吃到飽）
STRONG = [
    ("stirfry", _rx(r"茶餐廳|港式飲茶|飲茶樓")),
    ("buffet", _rx(r"吃到飽|buffet|饗食天堂|饗饗|旭集|欣葉自助|漢來海港|島語")),
    ("fried", _rx(r"鹹酥雞|鹽酥雞|雞排|炸物|炸雞(?!.*(肯德基|麥當勞))|甘梅薯|炸彈蔥油餅")),
    ("oldsnack", _rx(r"雙胞胎|甜甜圈|雞蛋糕|地瓜球|車輪餅|紅豆餅|麻花捲|芝麻球|鯛魚燒|QQ球|donut|mister ?donut|多拿滋")),
    ("savory", _rx(r"蔥油餅|蔥抓餅|章魚燒|臭豆腐|滷味|胡椒餅|潤餅|肉圓|大腸包小腸|烤玉米|蚵仔煎|碗粿|米糕|割包|刈包|鹽水雞|燒餅|蘿蔔絲餅|水煎包|生煎包")),
    ("gift", _rx(r"伴手禮|名產|特產|土產|禮品")),
    ("confectionery", _rx(r"餅舖|餅店|糕餅|鳳梨酥|牛軋|喜餅|月餅|太陽餅|綠豆椪|漢餅|老餅")),
]
# 一般關鍵字：OSM 沒有更明確的標註時才用
WEAK = [
    ("breakfast", _rx(r"早餐|美而美|麥味登|拉亞|晨間廚房|弘爺|q ?burger|呷尚寶|豆漿|蛋餅|飯糰|早安")),
    ("brunch", _rx(r"早午餐|brunch")),
    ("burger", _rx(r"麥當勞|mcdonald|肯德基|kfc|摩斯|mos ?burger|漢堡|德克士|頂呱呱|丹丹|胖老爹|21世紀|儂特利|burger")),
    ("pizza", _rx(r"披薩|pizza|必勝客|達美樂|拿坡里")),
    ("tea", _rx(r"手搖|茶飲|飲料|紅茶|奶茶|珍珠|茶坊|茶屋|清心|50嵐|五十嵐|迷客夏|可不可|coco|大苑子|日出茶太|鮮茶道|麻古|得正|萬波|老賴|茶湯會|"
                r"一沐日|龜記|comebuy|水巷茶弄|茶之魔手|大茗|烏弄|鶴茶樓|吳家紅茶|先喝道|茶聚|珍煮丹|樺達|teatop|tea ?top|五桐號|十杯|cama ?tea")),
    ("juice", _rx(r"果汁|鮮果|木瓜牛奶|蔬果汁")),
    ("teahouse", _rx(r"茶館|茶藝|茶行|茶莊|茶葉|天仁")),
    ("coffee", _rx(r"咖啡|coffee|caf[eé]|星巴克|starbucks|路易莎|louisa|cama|伯朗|丹堤|怡客|黑沃|85度c|85°c")),
    ("icecream", _rx(r"冰品|剉冰|挫冰|雪花冰|豆花|仙草|愛玉|冰淇淋|芋圓|冰店|冰菓|冰果")),
    ("cake", _rx(r"蛋糕|甜點|甜品|鬆餅|可麗餅|泡芙|千層|塔$|dessert|cake")),
    ("bakery", _rx(r"麵包|烘焙|吐司|貝果|bakery|bread")),
    ("dumpling", _rx(r"水餃|餃子|鍋貼|八方雲集|四海遊龍|包子|小籠包|湯包|饅頭")),
    ("noodle", _rx(r"麵(?!包)|米粉|粄條|粿仔條|粿條|冬粉|ramen|拉麵|烏龍|河粉")),
    ("hotpot", _rx(r"火鍋|鍋物|涮涮|麻辣鍋|薑母鴨|羊肉爐|石頭鍋|臭臭鍋|小火鍋|鴛鴦鍋|海底撈|築間|石二鍋|老四川|錢都|鍋$")),
    ("bbq", _rx(r"燒肉|燒烤|烤肉|串燒|鐵板燒|碳烤|炭烤|烤鴨|燒臘")),
    ("steak", _rx(r"牛排|西餐|義式|義大利|排餐|bistro|法式|王品|陶板屋|西堤|貴族世家|我家牛排|孫東寶")),
    ("seafood", _rx(r"海鮮|海產|活蝦|魚市|蝦")),
    ("veg", _rx(r"素食|蔬食|素齋|素菜|齋")),
    ("intl", _rx(r"日式|日本料理|壽司|丼|定食|居酒屋|韓式|韓國|泰式|泰國|越南|越式|印尼|印度|南洋|緬甸|美式|墨西哥|義麵|咖哩|"
                 r"sushi|thai|pho|kitchen|拉麵")),
    ("stirfry", _rx(r"熱炒|快炒|合菜|宴會|喜宴|港式|飲茶|川菜|湘菜|粵菜|酒家|台菜|小館")),
    ("bento", _rx(r"便當|自助餐|快餐|池上|悟饕|排骨飯|飯包|雞腿飯")),
    ("rice", _rx(r"飯|滷肉|魯肉|燴飯|炒飯|粥|丼")),
    ("bar", _rx(r"酒吧|\bbar\b|pub|啤酒|精釀|lounge|酒館|whisky|威士忌")),
    ("casual", _rx(r"小吃|食堂|飲食店|麵食館|小館|美食")),
]
CUISINE_NAME = [
    ("jp", _rx(r"日式|日本|壽司|拉麵|丼|燒肉|居酒屋|定食|鐵板燒|烏龍|摩斯|sushi|ramen")),
    ("kr", _rx(r"韓式|韓國|部隊鍋|拌飯|炸雞啤酒")),
    ("sea", _rx(r"泰式|泰國|越南|越式|河粉|印尼|南洋|緬甸|星馬|馬來|pho|thai")),
    ("in", _rx(r"印度|india")),
    ("hk", _rx(r"港式|茶餐廳|燒臘|飲茶|點心")),
    ("west", _rx(r"義式|義大利|披薩|pizza|牛排|西餐|法式|早午餐|brunch|bistro|義麵|pasta")),
    ("us", _rx(r"美式|漢堡|麥當勞|肯德基|炸雞|burger|kfc|墨西哥")),
    ("cn", _rx(r"川菜|湘菜|江浙|上海|北方|東北|酸菜魚|麻辣|粵菜|川味|水餃|小籠包")),
    ("tw", _rx(r"台式|台菜|古早味|小吃|滷肉飯|魯肉飯|麵線|牛肉麵|陽春麵|乾麵|米粉|粄條|鍋燒|肉圓|擔仔|切仔|鹹酥雞|雞排|便當|自助餐")),
]
# OSM cuisine 值 → 小類（只用很明確的）
CUISINE_CLS = {
    "buffet": "buffet", "bubble_tea": "tea", "coffee_shop": "coffee", "breakfast": "breakfast", "brunch": "brunch",
    "dumplings": "dumpling", "dumpling": "dumpling", "noodle": "noodle", "noodles": "noodle", "beef_noodle": "noodle", "ramen": "noodle", "udon": "noodle",
    "hotpot": "hotpot", "hot_pot": "hotpot", "火鍋": "hotpot", "barbecue": "bbq", "bbq": "bbq", "yakiniku": "bbq", "teppanyaki": "bbq", "grill": "bbq",
    "steak_house": "steak", "steak": "steak", "italian": "steak", "pasta": "steak", "french": "steak", "western": "steak",
    "burger": "burger", "fried_chicken": "burger", "pizza": "pizza",
    "sushi": "intl", "japanese": "intl", "korean": "intl", "thai": "intl", "vietnamese": "intl", "indian": "intl", "mexican": "intl", "indonesian": "intl",
    "seafood": "seafood", "vegetarian": "veg", "vegan": "veg", "dessert": "cake", "cake": "cake", "waffle": "cake", "crepe": "cake",
    "donut": "oldsnack", "fried_food": "fried", "friture": "fried", "sandwich": "breakfast", "beef_bowl": "rice", "curry": "rice",
    "juice": "juice", "ice_cream": "icecream", "tea": "tea", "bakery": "bakery", "cantonese": "stirfry", "chinese": "stirfry",
}
CUISINE_ATTR = {
    "chinese": "cn", "sichuan": "cn", "shanghai": "cn", "hunan": "cn", "dumplings": "cn",
    "cantonese": "hk", "dim_sum": "hk", "hong_kong": "hk",
    "taiwanese": "tw", "regional": "tw", "local": "tw", "beef_noodle": "tw",
    "japanese": "jp", "sushi": "jp", "ramen": "jp", "udon": "jp", "yakiniku": "jp", "teppanyaki": "jp", "izakaya": "jp", "beef_bowl": "jp", "donburi": "jp",
    "korean": "kr", "thai": "sea", "vietnamese": "sea", "indonesian": "sea", "malaysian": "sea", "burmese": "sea", "indian": "in",
    "italian": "west", "french": "west", "pizza": "west", "pasta": "west", "steak_house": "west", "steak": "west", "western": "west",
    "brunch": "west", "mediterranean": "west", "spanish": "west", "german": "west",
    "american": "us", "burger": "us", "fried_chicken": "us", "hot_dog": "us", "mexican": "us",
}
# 類型（OSM 標籤值）→ 小類（標註，不是推測）
KIND_CLS = {
    "bar": "bar", "pub": "bar", "biergarten": "bar", "ice_cream": "icecream", "bakery": "bakery", "pastry": "cake", "confectionery": "confectionery",
    "beverages": "tea", "bubble_tea": "tea", "tea": "teahouse", "coffee": "coffee", "deli": "snack_other", "food_court": "meal_other",
    "convenience": "conv_other", "supermarket": "supermarket", "wholesale": "hyper", "mall": "mall", "department_store": "mall",
    "marketplace": "trad", "greengrocer": "fresh", "butcher": "fresh", "seafood": "fresh",
    "station": "train", "halt": "train", "subway_entrance": "mrt", "tram_stop": "mrt", "bus_stop": "stop", "bus_station": "terminal",
    "parking": "carpark", "parking_entrance": "carpark", "motorcycle_parking": "motopark", "fuel": "gas", "charging_station": "ev", "bicycle_rental": "ubike",
    "hospital": "hospital", "dentist": "dental", "physiotherapist": "rehab", "rehabilitation": "rehab", "alternative": "tcm",
    "clinic": "general", "doctors": "general", "doctor": "general", "centre": "general",
    "pharmacy": "pharmacy", "chemist": "drugstore", "nursing_home": "elder", "childcare": "child", "social_facility": "social",
    "kindergarten": "kinder", "university": "univ", "college": "univ", "school": "school_other",
    "prep_school": "cram", "language_school": "lang", "music_school": "art", "dancing_school": "art", "driving_school": "drive",
    "bank": "bank", "atm": "atm", "post_office": "post", "bureau_de_change": "bank",
    "townhall": "office", "government": "office", "public_building": "office", "courthouse": "court", "police": "police", "fire_station": "fire",
    "community_centre": "community", "library": "library", "toilets": "toilet",
    "place_of_worship": "worship_other", "temple": "temple", "monastery": "temple", "shrine": "shrine", "wayside_shrine": "shrine",
    "park": "park", "garden": "park", "playground": "playground", "fitness_centre": "gym", "sports_centre": "gym", "swimming_pool": "pool", "stadium": "stadium",
    "museum": "museum", "gallery": "museum", "arts_centre": "culture", "theatre": "culture", "cinema": "culture", "camp_site": "camp", "picnic_site": "camp",
    "hotel": "hotel", "hostel": "hotel", "apartment": "hotel", "guest_house": "bnb", "motel": "motel",
    "car_repair": "carrepair", "tyres": "carrepair", "car_parts": "carrepair", "motorcycle": "motoshop", "motorcycle_repair": "motoshop",
    "car_wash": "wash", "car_rental": "rental", "taxi": "rental", "car": "cardeal",
    "hairdresser": "hair", "beauty": "hair", "massage": "hair", "laundry": "laundry", "dry_cleaning": "laundry", "parcel_locker": "parcel", "courier": "parcel",
    "telecommunication": "phone", "mobile_phone": "phone", "optician": "optician", "veterinary": "vet",
    "funeral_directors": "funeral", "funeral_hall": "funeral", "crematorium": "funeral", "place_of_mourning": "funeral",
    "clothes": "clothes", "shoes": "clothes", "bag": "clothes", "fabric": "clothes", "jewelry": "clothes", "watches": "clothes",
    "electronics": "elec", "computer": "elec", "hardware": "home", "doityourself": "home", "furniture": "home", "houseware": "home",
    "interior_decoration": "home", "kitchen": "home", "bed": "home", "paint": "home", "books": "books", "stationery": "books",
    "pet": "pet", "sports": "sports", "outdoor": "sports", "bicycle": "sports", "variety_store": "variety", "cosmetics": "variety",
}
BUS_NAME = _rx(r"客運|轉運|巴士|公車|bus")
RAIL_NAME = _rx(r"火車|臺鐵|台鐵|車站$|高鐵|捷運|機場")
NAME_NONFOOD = {   # 中類 → [(小類, 名稱關鍵字)]：類型分不清時用名稱（推測）
    "conv": [("c711", _rx(r"7-?eleven|7-11|統一超商|小7|seven")), ("cfamily", _rx(r"全家|family ?mart")), ("chilife", _rx(r"萊爾富|hi-?life")),
             ("cok", _rx(r"\bok\b|ok超商|ok便利|來來"))],
    "market": [("hyper", _rx(r"家樂福|大潤發|好市多|costco|愛買|量販|大買家")), ("supermarket", _rx(r"全聯|超市|美廉社|頂好|楓康"))],
    "rail": [("hsr", _rx(r"高鐵|hsr|high speed")), ("mrt", _rx(r"捷運|機場|mrt|^a\d+"))],
    "clinic": [("dental", _rx(r"牙")), ("tcm", _rx(r"中醫|國醫|中藥|針灸")), ("rehab", _rx(r"復健|物理治療"))],
    "pharmacy": [("drugstore", _rx(r"屈臣氏|康是美|寶雅|日藥本舖|松本清|watsons|cosmed|poya|藥妝"))],
    "care": [("elder", _rx(r"長照|護理之家|養護|安養|日照|老人")), ("child", _rx(r"托嬰|托育|保母|育兒"))],
    "school": [("kinder", _rx(r"幼兒園|幼稚園")), ("primary", _rx(r"國小|國民小學|小學")), ("junior", _rx(r"國中|國民中學")),
               ("senior", _rx(r"高中|高級中學|高職|高工|高商|高農|高級中等|中學")), ("univ", _rx(r"大學|科大|學院|專科"))],
    "tutor": [("lang", _rx(r"美語|英語|日語|語文|english|語言")), ("art", _rx(r"音樂|鋼琴|舞蹈|美術|才藝|畫室|圍棋")), ("drive", _rx(r"駕訓|駕駛"))],
    "bank": [("post", _rx(r"郵局|郵政")), ("atm", _rx(r"atm|提款"))],
    "worship": [("church", _rx(r"教會|教堂|天主|基督")), ("shrine", _rx(r"土地公|福德")), ("temple", _rx(r"宮|廟|寺|堂|壇|殿|祠|巖|院$"))],
    "stay": [("bnb", _rx(r"民宿")), ("motel", _rx(r"汽車旅館|motel|商旅$"))],
}


NOT_FOOD = _rx(r"檳榔|菸酒|香菸")


def _has_food_name_hint(name):
    return any(rx.search(name) for _c, rx in STRONG + WEAK)


def food_cls(kind, name, tags=None):
    """餐飲：回傳 (小類, 是否推測)。順序：名稱強關鍵字 → OSM cuisine → 類型 → 名稱一般關鍵字 → 預設。"""
    tags = tags or {}
    for c, rx in STRONG:
        if rx.search(name):
            return c, True
    cus = [x.strip().lower() for x in str(tags.get("cuisine") or "").replace(",", ";").split(";") if x.strip()]
    generic = None
    for x in cus:
        c = CUISINE_CLS.get(x)
        if c == "stirfry":   # chinese／cantonese 太籠統（水餃店也常標 chinese）：名稱看不出來才用
            generic = generic or c
        elif c:
            return c, False
    if kind in ("cafe", "coffee"):
        for c, rx in WEAK:
            if c in ("tea", "juice", "teahouse", "cake", "icecream", "bakery", "breakfast", "brunch") and rx.search(name):
                return c, True   # amenity=cafe 在台灣常被拿來標手搖飲、甜點店
        return "coffee", False
    if kind in KIND_CLS and CLS_INFO[KIND_CLS[kind]][3] in FOOD_SUBS:
        c = KIND_CLS[kind]
        if c == "tea":   # 飲料店：果汁要分開
            for c2, rx in WEAK:
                if c2 in ("juice", "coffee") and rx.search(name):
                    return c2, True
        return c, False
    for c, rx in WEAK:
        if rx.search(name):
            if kind == "fast_food" and CLS_INFO[c][3] in ("meal",) and c not in ("bento", "rice"):
                continue
            return c, True
    if generic:
        return generic, False
    if kind == "fast_food":
        return "fastfood_other", False
    return "meal_other", False


def cuisine_attr(tags, name, cls):
    tags = tags or {}
    for x in str(tags.get("cuisine") or "").replace(",", ";").split(";"):
        a = CUISINE_ATTR.get(x.strip().lower())
        if a:
            return a, False
    for a, rx in CUISINE_NAME:
        if rx.search(name):
            return a, True
    if cls in ("bento", "casual", "fried", "oldsnack", "savory", "breakfast"):
        return "tw", True
    if cls == "stirfry":
        return "cn", True
    if cls == "burger":
        return "us", True
    if cls in ("pizza", "steak", "brunch"):
        return "west", True
    return None, False


def attrs_of(tags, cls, name, guessed):
    """第 9 欄的屬性代碼（有標才記；沒標＝未知，不寫）。"""
    tags = tags or {}
    out = []
    if guessed:
        out.append("~")
    t = str(tags.get("takeaway") or "").lower()
    if t == "only":
        out.append("to")
    elif t in ("yes", "可"):
        out.append("ty")
    elif t == "no":
        out.append("tn")
    i = str(tags.get("indoor_seating") or "").lower()
    if i == "yes":
        out.append("si")
    elif i == "no":
        out.append("sn")
    if str(tags.get("outdoor_seating") or "").lower() == "yes":
        out.append("so")
    if str(tags.get("opening_hours") or "").strip().lower() in ("24/7", "mo-su 00:00-24:00", "00:00-24:00"):
        out.append("h24")
    veg = str(tags.get("diet:vegetarian") or tags.get("diet:vegan") or "").lower()
    if veg in ("yes", "only") or cls == "veg":
        out.append("vg")
    if tags.get("brand") or tags.get("brand:wikidata"):
        out.append("br")
    if cls in FOOD_CLS and cls not in ("tea", "juice", "drink_other", "coffee", "teahouse", "bakery", "cake", "icecream", "gift", "confectionery", "bar"):
        a, inferred = cuisine_attr(tags, name, cls)
        if a:
            out.append(a)
            if inferred:
                out.append("c~")
    return ",".join(out)


def fine(sub, kind, name, tags=None):
    """中類（poi.classify 的結果）＋類型＋名稱（＋OSM 標籤）→ (小類, 屬性)。小類的上層可能和傳入的中類不同（餐飲之間），呼叫端要用小類對齊中類。"""
    name = str(name or "")
    tags = tags or {}
    guessed = False
    if (sub in FOOD_SUBS or sub in ("food", "drink")) and NOT_FOOD.search(name):
        cls, guessed = "shop_other", True   # 檳榔攤常被標成 deli／fast_food
    elif sub in FOOD_SUBS or sub in ("food", "drink"):
        cls, guessed = food_cls(kind, name, tags)
    else:
        cls = None
        rel = str(tags.get("religion") or "").lower()
        if sub == "worship" and rel == "christian":
            cls = "church"
        elif sub == "worship" and rel in ("taoist", "buddhist", "chinese_folk", "confucian") and kind != "wayside_shrine":
            cls = "temple"
        elif sub == "rail" and BUS_NAME.search(name) and not RAIL_NAME.search(name):   # 客運站常被標成 station
            cls, guessed = "terminal", True
        elif sub == "clinic" and str(tags.get("healthcare:speciality") or "").startswith(("traditional_chinese", "acupuncture")):
            cls = "tcm"
        elif sub == "clinic" and str(tags.get("healthcare:speciality") or "") in ("dentistry", "orthodontics"):
            cls = "dental"
        if not cls:
            k = KIND_CLS.get(kind)
            exact = k and CLS_INFO[k][3] == sub and k not in ("conv_other", "school_other", "worship_other", "general", "supermarket", "train", "hotel", "social", "bank")
            if exact:
                cls = k
            else:
                for c, rx in NAME_NONFOOD.get(sub, []):
                    if rx.search(name) or (sub == "conv" and rx.search(str(tags.get("brand") or ""))):
                        cls, guessed = c, not (sub == "conv" and tags.get("brand"))
                        break
                if not cls:
                    cls = k if k and CLS_INFO[k][3] == sub else DEFAULT_CLS.get(sub, "other")
    if cls not in CLS_INFO:
        cls = "other"
    return cls, attrs_of(tags, cls, name, guessed)


# ---------- 地圖用：大類顏色、用途、連鎖品牌 ----------
# 地圖上的點與圖示外框只用 6 種大類顏色（中類 35 種顏色分不出來；Denny 2026-12-19：「圖示風格及顏色很難理解」）
CAT_COLORS = {"food": "#e8710a", "daily": "#2e7d32", "transit": "#1565c0", "health": "#d32f2f", "culture": "#8e24aa", "other": "#546e7a"}

# 用途（地圖上方的模式）：(id, 名稱, 圖示, 說明, 要開的小類, 重點距離表 [(標籤, [小類…], 注意)])
#   注意＝True：有些人在意的設施（只列距離，不下好壞結論）
_SCHOOL = ["kinder", "primary", "junior", "senior", "univ"]
_MARKET = ["supermarket", "hyper", "trad", "fresh", "mall"]
_PARK = ["park", "playground", "gym", "pool", "stadium"]
_EAT = ["bento", "rice", "casual", "stirfry", "noodle", "dumpling", "breakfast", "burger", "meal_other", "intl", "hotpot", "bbq", "steak", "seafood", "veg", "buffet"]
_CONV = ["c711", "cfamily", "chilife", "cok", "conv_other"]
MODES = [
    ("all", "看這一區", "🧭", "這一帶有什麼：各大類數量與最近的點", None, [
        ("超商", _CONV, False), ("超市市場", ["supermarket", "hyper", "trad", "mall"], False), ("吃飯", _EAT, False), ("車站", ["train", "hsr", "mrt"], False),
        ("公車", ["stop", "terminal"], False), ("停車場", ["carpark"], False), ("診所", ["general", "dental", "tcm"], False), ("學校", _SCHOOL, False)]),
    ("visit", "業務跑點", "💼", "停車、超商、吃飯、咖啡、廁所、ATM：跑客戶時最常找的", _CONV + _EAT + ["coffee", "teahouse", "tea", "carpark", "motopark", "gas", "toilet", "atm", "bank", "post"], [
        ("停車場", ["carpark"], False), ("機車停車", ["motopark"], False), ("超商", _CONV, False), ("吃飯", _EAT, False),
        ("咖啡（可坐）", ["coffee", "teahouse"], False), ("廁所", ["toilet"], False), ("ATM／銀行", ["atm", "bank"], False), ("加油站", ["gas"], False)]),
    ("home", "買房看環境", "🏡", "學校、市場、公園、交通、醫療、家電家具：買方看生活圈", _SCHOOL + _MARKET + _PARK + _CONV + ["train", "hsr", "mrt", "terminal", "stop", "hospital", "general", "dental", "pharmacy", "drugstore",
        "elec", "home", "bank", "post", "police", "library", "office", "temple", "shrine", "funeral", "gas", "carpark"], [
        ("幼兒園", ["kinder"], False), ("國小", ["primary"], False), ("國中", ["junior"], False), ("高中職", ["senior"], False),
        ("傳統市場", ["trad"], False), ("超市量販", ["supermarket", "hyper"], False), ("公園", ["park", "playground"], False),
        ("火車／高鐵／捷運", ["train", "hsr", "mrt"], False), ("公車站", ["stop", "terminal"], False), ("醫院", ["hospital"], False), ("診所", ["general", "dental", "tcm"], False),
        ("家電 3C", ["elec"], False), ("家具家居五金", ["home"], False), ("超商", _CONV, False),
        ("宮廟", ["temple", "shrine"], True), ("禮儀殯葬", ["funeral"], True), ("加油站", ["gas"], True)]),
    ("care", "保險服務", "🛡️", "醫院、診所、藥局、長照、公所、銀行郵局：服務客戶會用到", ["hospital", "general", "dental", "tcm", "rehab", "pharmacy", "drugstore", "elder", "child", "social",
        "office", "police", "community", "bank", "atm", "post", "carpark", "motopark"] + _CONV, [
        ("醫院", ["hospital"], False), ("一般診所", ["general"], False), ("牙醫", ["dental"], False), ("中醫", ["tcm"], False), ("復健", ["rehab"], False),
        ("藥局", ["pharmacy"], False), ("長照護理", ["elder"], False), ("區公所／機關", ["office"], False), ("郵局", ["post"], False), ("銀行", ["bank"], False), ("停車場", ["carpark"], False)]),
    ("trip", "旅遊探索", "🧳", "景點、公園、小吃點心、伴手禮、咖啡、住宿、車站", ["sight", "museum", "culture", "camp", "park", "playground", "temple", "hotel", "bnb", "fried", "oldsnack", "savory", "snack_other",
        "gift", "confectionery", "coffee", "teahouse", "tea", "bakery", "cake", "icecream", "casual", "noodle", "train", "hsr", "mrt", "terminal", "carpark", "toilet"] + _CONV, [
        ("景點", ["sight", "museum", "culture"], False), ("公園", ["park"], False), ("小吃點心", ["fried", "oldsnack", "savory", "casual"], False),
        ("伴手禮", ["gift", "confectionery"], False), ("咖啡", ["coffee"], False), ("住宿", ["hotel", "bnb"], False), ("車站", ["train", "hsr", "mrt", "terminal"], False),
        ("停車場", ["carpark"], False), ("廁所", ["toilet"], False)]),
]

# 連鎖品牌：地圖上用「品牌色底＋簡稱」的文字徽章辨識店家（不是官方標誌，不用商標圖檔）。
# (id, 名稱, 簡稱（徽章字：中文最多 4 字、英文最多 6 字）, 底色, 字色, 店名比對 regex)；比對店名，第一個符合的算
BRANDS = [
    ("7eleven", "7-ELEVEN", "7-11", "#00754a", "#ffffff", r"7-?ELEVEN|7-?11|統一超商"),
    ("family", "全家便利商店", "全家", "#0a7cc1", "#ffffff", r"全家(?!福)|FamilyMart"),
    ("hilife", "萊爾富", "萊爾富", "#d7000f", "#ffffff", r"萊爾富|Hi-?Life"),
    ("okmart", "OK 超商", "OK", "#e5001c", "#ffffff", r"OK超商|OK・?mart|OK便利"),
    ("pxmart", "全聯", "全聯", "#00489d", "#ffffff", r"全聯"),
    ("carrefour", "家樂福", "家樂福", "#1f4e9c", "#ffffff", r"家樂福|Carrefour"),
    ("costco", "好市多", "好市多", "#d8232a", "#ffffff", r"好市多|Costco"),
    ("rtmart", "大潤發", "大潤發", "#d0102b", "#ffffff", r"大潤發"),
    ("simplemart", "美廉社", "美廉社", "#e94709", "#ffffff", r"美廉社"),
    ("poya", "寶雅", "寶雅", "#e4007f", "#ffffff", r"寶雅"),
    ("watsons", "屈臣氏", "屈臣氏", "#00a0a0", "#ffffff", r"屈臣氏|Watsons"),
    ("cosmed", "康是美", "康是美", "#c6007e", "#ffffff", r"康是美|COSMED"),
    ("greattree", "大樹藥局", "大樹", "#00913a", "#ffffff", r"大樹藥局"),
    ("starbucks", "星巴克", "星巴克", "#00704a", "#ffffff", r"星巴克|Starbucks"),
    ("louisa", "路易莎咖啡", "路易莎", "#2b2b2b", "#ffffff", r"路易莎|Louisa"),
    ("85c", "85度C", "85°C", "#b5121b", "#ffffff", r"85度C|85°C|85℃"),
    ("cama", "cama café", "cama", "#4a3428", "#ffffff", r"cama ?caf|cama咖啡"),
    ("mcd", "麥當勞", "麥當勞", "#da291c", "#ffffff", r"麥當勞|McDonald"),
    ("kfc", "肯德基", "KFC", "#a3080c", "#ffffff", r"肯德基|KFC"),
    ("mos", "摩斯漢堡", "摩斯", "#00843d", "#ffffff", r"摩斯|MOS ?Burger"),
    ("burgerking", "漢堡王", "漢堡王", "#d62300", "#ffffff", r"漢堡王|Burger ?King"),
    ("pizzahut", "必勝客", "必勝客", "#c8102e", "#ffffff", r"必勝客|Pizza ?Hut"),
    ("dominos", "達美樂", "達美樂", "#006491", "#ffffff", r"達美樂|Domino"),
    ("bafang", "八方雲集", "八方", "#c40d20", "#ffffff", r"八方雲集"),
    ("50lan", "50嵐", "50嵐", "#f2c200", "#1d1d1d", r"50嵐"),
    ("chingshin", "清心福全", "清心", "#e8380d", "#ffffff", r"清心福全"),
    ("milksha", "迷客夏", "迷客夏", "#2e6b3f", "#ffffff", r"迷客夏|Milksha"),
    ("coco", "CoCo都可", "CoCo", "#e95513", "#ffffff", r"CoCo ?都可|都可茶飲|CoCo Fresh"),
    ("kebuke", "可不可熟成紅茶", "可不可", "#1f3a5f", "#ffffff", r"可不可"),
    ("wushiland", "五桐號", "五桐號", "#6b3e26", "#ffffff", r"五桐號"),
    ("sushiro", "壽司郎", "壽司郎", "#d7000f", "#ffffff", r"壽司郎"),
    ("kura", "藏壽司", "藏壽司", "#1d1d1d", "#ffffff", r"藏壽司"),
    ("cpc", "台灣中油", "中油", "#00589f", "#ffffff", r"中油|CPC"),
    ("fpcc", "台塑石油", "台塑", "#d7000f", "#ffffff", r"台塑石油|台亞"),
    ("post", "中華郵政", "郵局", "#007a3d", "#ffffff", r"郵局|中華郵政"),
    ("ikea", "IKEA", "IKEA", "#0058a3", "#ffdb00", r"IKEA|宜家"),
    ("tsannkuen", "燦坤", "燦坤", "#e60012", "#ffffff", r"燦坤"),
    ("elifemall", "全國電子", "全國電子", "#d7000f", "#ffffff", r"全國電子"),
    ("testrite", "特力屋", "特力屋", "#f39800", "#1d1d1d", r"特力屋|HOLA"),
    ("nitori", "宜得利", "宜得利", "#00843d", "#ffffff", r"宜得利|NITORI"),
    ("uniqlo", "UNIQLO", "UNIQLO", "#e60012", "#ffffff", r"UNIQLO"),
    ("daiso", "大創", "大創", "#e4007f", "#ffffff", r"大創|DAISO"),
]

def taxonomy_doc(cat_names, subs):
    """給 index.json 的 taxonomy 區塊（兩張地圖共用同一份定義）。subs：poi.SUBS。"""
    return {
        "version": 1,
        "levels": ["cat（大類）", "sub（中類）", "cls（小類）"],
        "fields": "每筆第 8 欄＝小類 id、第 9 欄＝屬性代碼（逗號分隔）；沒有第 8 欄的舊資料用中類的 default 小類（類型對不上中類時用 index.subs[].kinds 對回）",
        "cats": [{"id": k, "name": v, "color": CAT_COLORS.get(k, "#757575")} for k, v in cat_names.items()],
        "subs": [{"id": s[0], "cat": s[4], "cls": CLS_OF_SUB.get(s[0], []), "default": DEFAULT_CLS.get(s[0])} for s in subs],
        "cls": [{"id": c[0], "name": c[1], "icon": c[2], "sub": c[3]} for c in CLS],
        "attrs": ATTRS,
        "cuisines": CUISINES,
        "modes": [{"id": m[0], "name": m[1], "icon": m[2], "note": m[3], "cls": m[4], "key": [{"label": k[0], "cls": k[1], "care": k[2]} for k in m[5]]} for m in MODES],
        "brands": [{"id": b[0], "name": b[1], "short": b[2], "bg": b[3], "fg": b[4], "rx": b[5]} for b in BRANDS],
        "brand_note": "品牌徽章＝品牌色底＋簡稱文字，只用來辨識店家；不是官方標誌，也沒有使用商標圖檔。",
        "scenarios": [{"id": s[0], "name": s[1], "icon": s[2], "group": s[3], "cls": s[4], "any": s[5], "none": s[6], "note": s[7]} for s in SCENARIOS],
        "rules": "標註＝依 OSM 標籤；屬性有「~」＝分類依名稱推測、「c~」＝料理別依名稱推測。外帶、座位、24 小時、素食只在 OSM 有標時記錄，沒標＝未知，不可當成沒有。"
                 "情境：小類在 cls 裡，且（any 不是空的時）至少有一個 any 屬性、沒有任何 none 屬性。",
    }
