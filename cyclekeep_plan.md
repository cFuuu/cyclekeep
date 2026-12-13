# 消耗品記錄器（Consumable Tracker）專案規劃書

## 1. 專案概述與目標

建立一套可動態預測消耗品使用週期、管理備品庫存並主動提醒補貨與紀錄的系統。  
架構採**核心邏輯與介面解耦**設計，初期以個人使用的 Telegram Bot 快速上線驗證流程，後續無縫擴充網頁版（Web / PWA）與家庭共用功能。

### 核心功能摘要
* **動態週期預測**：以「區段累計次數」取代單純天數計算，支援使用中途修改每日頻率並即時重算。
* **同品項多地點管理**：同一消耗品共用備品庫存，但可於不同地點（如廚房、浴室）同時開啟多個獨立使用週期。
* **彈性規格倍率**：開新瓶時可自訂容量倍率（例如補充包 `2.0x`），自動換算標準消耗量。
* **彈性冷啟動**：新增品項時可自選填寫初始預估週期，或留空先純計時，待首輪結束後自動啟用預測。
* **補登與異常排除**：支援手動指定實際用完日期，並可標記異常週期不計入歷史平均。
* **自訂提醒排程**：使用者可自訂每日推播時間、彙整／單筆模式，以及未處理時的重複提醒間隔。

---

## 2. 系統架構與技術選型

為確保未來擴充網頁版與家庭群組時不需重寫核心邏輯，採用分層架構：

* **語言與框架**：Python 3.12+，以 `uv` 管理依賴與虛擬環境。
* **核心層（Core Service）**：獨立封裝週期計算、庫存異動、提醒判定邏輯。
* **資料庫（Database）**：Phase 1 使用 SQLite，透過 SQLAlchemy 2.0 + Alembic 抽象與管理遷移，日後可切換 PostgreSQL。
* **Bot 介面層**：`aiogram 3.x`（非同步架構，支援 Inline Keyboard 與 FSM 對話狀態機，採 Polling 模式免設定 Webhook）。
* **排程引擎（Scheduler）**：`APScheduler`（AsyncIOScheduler），定時掃描應提醒項目。
* **API 與網頁層（Phase 3）**：`FastAPI` 提供 RESTful API，前端搭配輕量網頁或 PWA。
* **部署方式**：Docker + Docker Compose（本地主機自架與雲端平台皆可直接使用同一份映像檔）。
  * **目前部署目標**：自己的 Windows 電腦，使用 Docker Desktop（WSL2 backend）。原始碼留在 Windows 端開發，不需搬進 WSL。
  * SQLite 檔案放在 Docker **named volume**（不用 bind mount 到 Windows 路徑，避免跨檔案系統的鎖定問題），另提供備份指令匯出資料庫。
  * 容器設定 `restart: unless-stopped`，Docker Desktop 設為開機自動啟動；電腦關機或睡眠期間不會推播，開機後的下一次掃描會補發。
* **存取控制**：以環境變數 `ALLOWED_USER_IDS` 設定 Telegram User ID 白名單，非白名單使用者一律拒絕。
* **測試**：`core/` 以 `pytest` 撰寫單元測試（區段累計、倍率換算、剩餘天數、購買提醒判定為必測項目）。

---

## 3. 核心演算法與業務邏輯

### 3.1 區段累計次數與規格倍率換算
當一輪使用週期（Cycle）中途變更每日使用次數，或開瓶規格與平時不同時，系統依以下公式計算：

1. **本輪實際累計次數（Actual Uses）**：
   $$\text{Actual Uses} = \sum_{i=1}^{n} (\text{區段天數}_i \times \text{該區段每日使用次數}_i)$$
2. **標準化單位消耗次數（Normalized Uses）**：
   $$\text{Normalized Uses} = \frac{\text{Actual Uses}}{\text{size\_multiplier}}$$
   *（例如買 2 倍大包裝 `size_multiplier = 2.0`，總共用了 120 次，則標準化為 `1.0x` 的 60 次。）*
3. **歷史平均基準（Avg Normalized Uses）**：
   取該品項所有狀態為 `COMPLETED` 且 `exclude_from_stats = False` 的紀錄計算移動平均（可設定取最近 $N$ 筆，例如最近 5 筆）。
4. **動態預計剩餘天數（Estimated Remaining Days）**：
   $$\text{預計剩餘天數} = \frac{(\text{Avg Normalized Uses} \times \text{本輪倍率}) - \text{本輪目前已累計次數}}{\text{目前每日使用次數}}$$
   *（若目前每日使用次數設為 `0` 代表暫停使用，系統暫停倒數與提醒。）*
   *（若結果為負值，代表已超過預估，清單顯示「已超過預估 X 天」。）*

### 3.1.1 計算細節
* **天數以小數計**：區段天數 = `(t2 - t1).total_seconds() / 86400`，不以日曆天取整。
* **時間儲存**：資料庫一律存 UTC；顯示與判定「今天」時使用者時區（預設 `Asia/Taipei`）。
* **移動平均**：全域預設取最近 `N = 5` 筆有效週期，採簡單平均（`AVG_WINDOW` 可於設定檔調整）。
* **平均範圍**：以**品項**為單位共用一個平均（不同地點已透過每日次數換算），依地點分開計算留待日後評估。
* **每日次數可為小數**：Bot 另提供「每週 N 次」輸入方式，自動換算為 `N / 7`。

### 3.2 冷啟動邏輯
* **有填初始預估**：第一輪即以使用者輸入的「預估天數 × 預設每日次數」作為基準（存入 `initial_est_uses`），啟用補貨與到期提醒。
* **留空**：第一輪僅記錄時間與頻率變更，不觸發提醒；待首次按下「已用完」並結算後，自動產生基準值並於第二輪啟用預測。
* **基準來源優先順序**：有效歷史平均 → `initial_est_uses` → 無（不預測）。一旦有任一筆有效歷史週期，初始預估即不再使用；若所有歷史週期皆被排除，退回使用初始預估。

### 3.3 提醒狀態機
| 觸發條件 | 備品狀態 | 系統動作與按鈕 |
| :--- | :--- | :--- |
令 `K` = 該品項中「預計剩餘天數 <= 提前提醒天數」的 `ACTIVE` 週期數（多地點時可能 > 1）。

| 觸發條件 | 備品狀態 | 系統動作與按鈕 |
| :--- | :--- | :--- |
| `K >= 1` | `stock_qty - K < safety_stock` | 發送**【購買提醒】**（品項層級）：提示補貨。<br>按鈕：`[補貨 +1]` `[補貨 +N]` `[延後提醒]` |
| `K >= 1` | `stock_qty - K >= safety_stock` | 不發送購買提醒，僅於檢視清單時標示「即將換新」。 |
| `今日 >= 預計用完日`（狀態仍為 `ACTIVE`） | 不限 | 發送**【紀錄確認】**（週期層級）：確認是否已耗盡。<br>按鈕：`[用完並開新瓶]` `[用完(不開新)]` `[還沒用完]` `[修改頻率]` |

* **`[延後提醒]` / `[還沒用完]`**：延後 `repeat_interval_days` 天再提醒，不修改預估；清單同時顯示「已超過預估 X 天」，實際差異於結算時自然反映到平均。
* **購買提醒與紀錄確認分開記錄**提醒時間與延後時間，互不干擾。

### 3.4 開瓶、結算與庫存規則
* **開瓶時備品為 0**：允許開瓶（例如在外直接購買），備品維持 0，不允許負數。
* **補登用完日期並直接開新瓶**：新週期 `start_at` 預設為補登的用完日期，可另行修改。
* **用完（不開新）**：只結束該地點的週期，不影響同品項其他地點的週期。
* **同品項同地點**：同時最多一個 `ACTIVE` 週期，避免重複開瓶。
* **新週期的初始每日次數**：沿用同地點上一輪最後生效的次數；無上一輪時使用品項 `default_daily_rate`。
* **用完並開新瓶**：新瓶沿用原地點，倍率預設 `1.0x`（可於按鈕修改）。
* **地點輸入**：自由輸入，並將使用者曾用過的地點列為快捷按鈕。
* **總使用次數為 0 的週期**（例如全程暫停）：結算時自動設為 `exclude_from_stats = True`。
* **品項刪除**：不提供實體刪除，只能停用（`is_archived`），保留歷史並可重新啟用。

### 3.5 復原（`/undo`）規則
* 依時間由新到舊逐步復原，可連續復原多步，不設時間限制。
* 每次復原前先顯示「即將復原：xxx」，確認後才執行。
* 只能復原自己且尚未復原過的操作。

---

## 4. 資料庫設計（Schema 草案）

> 預留 `owner_id` 與 `scope` 欄位，方便 Phase 4 無痛擴充家庭共用。

### 1. `items`（消耗品主檔）
| 欄位 | 型別 | 說明 |
| :--- | :--- | :--- |
| `id` | PK | 品項編號 |
| `owner_id` | BigInteger | 擁有者 Telegram User ID（Phase 4 擴充群組時沿用） |
| `name` | String | 品項名稱（如：洗手乳、維他命 C；同一擁有者下不可重複） |
| `default_daily_rate` | Float | 預設每日使用次數 |
| `lead_time_days` | Integer | 提前提醒天數 |
| `stock_qty` | Integer | 目前未開封備品數量（預設 0） |
| `safety_stock` | Integer | 安全庫存線（預設 0，低於等於此值才觸發購買提醒） |
| `initial_est_uses` | Float (Nullable) | 冷啟動初始預估總次數（選填） |
| `avg_normalized_uses` | Float (Nullable) | 系統維護的標準化平均可用次數 |
| `scope` | Enum | `PERSONAL` / `SHARED`（Phase 1 預設 `PERSONAL`） |
| `is_archived` | Boolean | 是否停用（停用後不顯示、不提醒，保留歷史；預設 `False`） |
| `purchase_reminded_at` | DateTime (Nullable) | 上次發送購買提醒時間 |
| `purchase_snooze_until` | DateTime (Nullable) | 購買提醒延後至此時間 |
| `created_at` | DateTime | 建立時間 |

### 2. `cycles`（使用週期紀錄）
| 欄位 | 型別 | 說明 |
| :--- | :--- | :--- |
| `id` | PK | 週期編號 |
| `item_id` | FK -> `items.id` | 所屬品項 |
| `location` | String | 使用地點（如：廚房、浴室，預設「預設地點」） |
| `size_multiplier` | Float | 本輪容量倍率（預設 `1.0`） |
| `start_at` | DateTime | 開瓶時間 |
| `end_at` | DateTime (Nullable) | 實際用完時間（支援補登修改） |
| `status` | Enum | `ACTIVE` / `COMPLETED` |
| `total_actual_uses` | Float (Nullable) | 結算時的實際總使用次數 |
| `exclude_from_stats` | Boolean | 是否排除於平均週期計算外（預設 `False`） |
| `last_reminded_at` | DateTime (Nullable) | 上次發送紀錄確認提醒時間（用於控制重複提醒間隔） |
| `confirm_snooze_until` | DateTime (Nullable) | 紀錄確認延後至此時間（`[還沒用完]`） |

### 3. `usage_rate_logs`（週期內頻率變更紀錄）
| 欄位 | 型別 | 說明 |
| :--- | :--- | :--- |
| `id` | PK | 紀錄編號 |
| `cycle_id` | FK -> `cycles.id` | 所屬週期 |
| `daily_rate` | Float | 生效的每日使用次數（`0` 代表暫停） |
| `effective_at` | DateTime | 生效時間點 |
| `note` | String (Nullable) | 備註（如：出差暫停、換季減量） |

### 4. `stock_logs`（備品異動紀錄）
| 欄位 | 型別 | 說明 |
| :--- | :--- | :--- |
| `id` | PK | 紀錄編號 |
| `item_id` | FK -> `items.id` | 所屬品項 |
| `delta` | Integer | 異動數量（補貨 `+N`、開新瓶 `-1`、盤點修正） |
| `reason` | Enum | `PURCHASE` / `OPEN_CYCLE` / `ADJUSTMENT` |
| `created_at` | DateTime | 異動時間 |

### 4.1 `action_logs`（操作紀錄，供復原使用）
| 欄位 | 型別 | 說明 |
| :--- | :--- | :--- |
| `id` | PK | 紀錄編號 |
| `owner_id` | BigInteger | 操作者 |
| `action` | Enum | `OPEN_CYCLE` / `COMPLETE_CYCLE` / `RESTOCK` / `CHANGE_RATE` 等 |
| `payload` | JSON | 復原所需資料（受影響的週期、庫存變動等） |
| `undone` | Boolean | 是否已復原 |
| `created_at` | DateTime | 操作時間 |

### 5. `user_settings`（個人提醒設定）
| 欄位 | 型別 | 說明 |
| :--- | :--- | :--- |
| `telegram_user_id` | PK | Telegram User ID |
| `notify_time` | Time | 每日提醒時間（如 `21:00`） |
| `notify_mode` | Enum | `DIGEST`（每日彙整一則） / `INDIVIDUAL`（逐筆發送） |
| `repeat_interval_days` | Integer | 未處理時的重複提醒間隔天數（預設 `1`） |
| `timezone` | String | 時區（預設 `Asia/Taipei`） |

---

## 5. Telegram Bot 互動流程（MVP）

盡量減少手動打字，核心操作透過按鈕（Inline Keyboard）完成：

* `/start`：初始化個人設定（時區、預設提醒時間）與主選單。
* `/add`：引導式新增品項（名稱 → 預設每日次數 → 提前天數 → 初始備品數 → 選填預估天數）。
* `/open`：選擇品項 → 輸入／選擇使用地點 → 確認或自訂倍率（`1.0x` / `2.0x` / 自訂）→ 開啟週期（若備品 > 0 自動扣 1）。
* `/list`：檢視目前所有使用中的消耗品（顯示地點、剩餘天數預估、備品數），點擊單項可展開操作按鈕：
  * `[已用完]`：選擇「今天」或「補登日期」，並詢問是否「計入平均」及「直接開新瓶」。
  * `[調整頻率]`：輸入新的每日使用次數（寫入 `usage_rate_logs`）。
  * `[補貨 +1]` / `[補貨 +N]`：增加備品庫存。
* `/items`：品項管理，可修改名稱、預設次數、提前天數、安全庫存、庫存盤點（`ADJUSTMENT`），以及停用品項。
* `/undo`：復原最近一次操作（開瓶、結算、補貨、調整頻率），按鈕操作容易誤觸，必須提供。
* `/settings`：調整每日提醒時間、彙整／單筆模式、重複提醒間隔（Phase 2）。

> **Phase 1 範圍說明**：`[已用完]` 在 Phase 1 只提供「今天」並預設「計入平均」；補登日期與排除異常值於 Phase 2 加入。

---

## 6. 分階段開發藍圖（Roadmap）

### Phase 1：核心引擎與個人版 TG Bot（MVP）
* [x] 建立專案架構、資料庫模型（SQLAlchemy + Alembic）與 Docker Compose 設定。
* [x] 實作 Core Service：品項管理、多地點開瓶、自訂倍率、備品加減、區段次數計算邏輯。
* [ ] 實作 Telegram Bot 基本指令（`/start`、`/add`、`/open`、`/list`、`/items`、`/undo`）與 Inline Keyboard 操作，含白名單存取控制。
* [x] 實作基本結算流程（用完即重算 `avg_normalized_uses`，以「今天」結算並計入平均）。
* [x] Core 單元測試（`pytest`）。
* [x] 本機網頁介面（Task 1.7，提前自 Phase 3）：`FastAPI` JSON API + 靜態前端，只綁定 `127.0.0.1`，與 Bot 同一程序執行並共用資料；以 `frontend-design` skill 設計，Playwright E2E 測試（`tests/e2e/`）。

### Phase 2：進階紀錄與自訂提醒排程
* [ ] 實作「補登實際用完日期」與「排除異常值（不計入平均）」選項。
* [ ] 實作「中途修改每日使用頻率」與「暫停使用（設為 0）」功能。
* [ ] 整合 `APScheduler`，實作自訂提醒時間、彙整／單筆推播、未處理重複提醒間隔。
* [ ] 加入歷史紀錄查詢與 CSV 匯出指令（`/export`）。

### Phase 3：FastAPI 後端與網頁版（Web / PWA）
* [ ] 將 Core Service 封裝為 FastAPI RESTful API（含基本驗證機制）。
* [ ] 開發響應式網頁介面（可加入手機主畫面作為 PWA）：
  * 儀表板總覽（所有品項剩餘天數進度條、待購清單）。
  * 視覺化歷史消耗週期圖表與備品異動紀錄。
  * 更直覺的批次編輯與參數設定介面。
* [ ] 網頁介面以 `frontend-design` skill 進行設計，並以 Playwright MCP 進行 E2E 測試（屆時需先安裝 Playwright MCP）。

### Phase 4：家庭共用與進階採購管理
* [ ] 擴充多使用者與群組權限（私訊管個人、家庭群組管共用）。
* [ ] 加入採購過渡狀態（`[已下單／運送中]`），防止家人重複購買。
* [ ] 紀錄操作者（誰開瓶、誰補貨）與群組專屬通知設定。

---

## 7. 建議專案目錄結構

```text
cyclekeep/
├── docker-compose.yml
├── Dockerfile
├── pyproject.toml              # 依賴管理 (uv)
├── .env.example                # TG_BOT_TOKEN, DB_URL, ALLOWED_USER_IDS 等設定
├── alembic/                    # 資料庫遷移腳本
├── tests/                      # pytest 單元測試
└── src/
    └── cyclekeep/               # src-layout 套件
        ├── __main__.py          # 進入點（python -m cyclekeep）
        ├── config.py            # 環境變數讀取
        ├── db/
        │   ├── session.py       # DB 連線設定
        │   └── models.py        # SQLAlchemy 資料表定義
        ├── core/                # 【核心業務層，與介面完全解耦】
        │   ├── calculator.py    # 區段次數、倍率換算、剩餘天數推算
        │   ├── item_service.py  # 品項與備品庫存操作
        │   └── cycle_service.py # 開瓶、頻率變更、結算與補登
        ├── scheduler/
        │   └── jobs.py          # APScheduler 每日提醒掃描任務
        ├── bot/                 # 【Phase 1-2: Telegram Bot 介面層】
        │   ├── main.py
        │   ├── handlers/        # 指令與按鈕回呼處理
        │   └── keyboards/       # Inline Keyboard 排版
        └── api/                 # 【Phase 3: FastAPI 網頁後端預留】
            └── main.py