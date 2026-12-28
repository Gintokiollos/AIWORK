# AIWORK 完整專案複製／重建提示詞（給 AI 系統直接讀取執行）

> 請完整閱讀本文件並依序執行，將 **AIWORK（企業多模態 AI 辦公工作台）** 完整複製並綁定到使用者指定的新 GitHub 倉庫。

---

## 執行模式選擇（請先依環境選擇）

- **模式 A（優先，有網路可連 GitHub）**：
  1. Clone 來源倉庫：`https://github.com/Gintokiollos/AIWORK.git`
  2. 將 git remote `origin` 改指向使用者的新倉庫：`https://github.com/<新帳號>/<新倉庫名>.git`（若未提供請先詢問）。
  3. 自動改綁更新庫與手機端網址：
     - 修改 `core/version.py` 的 `DEFAULT_UPDATE_REPO = "<新帳號>/<新倉庫名>"`（桌面端「自動檢查更新」與外勤派班的「員工綁定 QR Code / 直連網址」皆自動讀取此值，指向 `https://<新帳號小寫>.github.io/<新倉庫名>/mobile.html`）。
     - 同步更新 `ui/widgets/settings_dialog.py` 範例文字、`README.md`、`docs/index.html` 中指向 `Gintokiollos/AIWORK` 或 `gintokiollos.github.io/AIWORK` 的連結為新倉庫。
     - 若本機已有 `.env`，更新 `UPDATE_REPO=<新帳號>/<新倉庫名>`（切勿將 `.env` 提交至 git）。
  4. 執行 `python -m pytest -q --no-header -p no:cacheprovider` 確認全部測試 100% 通過。
  5. 提交（commit）並推送 `main` 分支到新倉庫，並協助於 GitHub Settings → Pages 開啟 `main` 分支 `/docs` 目錄。

- **模式 B（若無法連線來源倉庫，請依下方完整規格從零 1:1 重建）**。

---

## 一、技術棧與專案結構

- **桌面端**：Python 3.11+、PySide6（Qt6 原生現代化介面）、SQLite（WAL 模式，本機 `workbench.db`）。
- **核心依賴**：`PySide6`, `openai`, `python-dotenv`, `pandas`, `openpyxl`, `python-docx`, `pypdf`, `Pillow`, `Jinja2`, `ezdxf`, `yt-dlp`, `paho-mqtt`, `segno`, `pytest`；系統需支援 `ffmpeg`（短片剪輯與 RTSP 監控解碼）。
- **目錄結構**：
  - `main.py`：桌面端啟動入口。
  - `core/`：`config.py`（`.env` 設定與行業模版）、`db.py`（SQLite CRUD 與安全遷移）、`secret_store.py`（Windows DPAPI 金鑰加密）、`llm_adapter.py`（OpenAI 相容介面，預設 `LLM_BASE_URL = https://router.gpufree.cn/v1`）、`mqtt_sync.py`（EMQX Cloud TLS 8883 同步與 QR Code 生成）、`updater.py`（GitHub Releases 自動更新）、`version.py`（`APP_VERSION` 與 `DEFAULT_UPDATE_REPO`）、`doc_parser.py`（支援 `.docx`/舊版 `.doc` COM 轉換/`.xlsx`/`.pdf`/`.txt`）、`sanitize.py`。
  - `services/`：各業務模組純後端服務（嚴格與 UI 解耦，無網路或未填金鑰時可離線 Mock 運作）。
  - `ui/`：`main_window.py`、`theme.py`、`icons.py`、`workers.py`（背景 `TaskWorker`）、`widgets/`（`common.py`、`settings_dialog.py`）、`views/`（12 個模組視圖）。
  - `docs/`：GitHub Pages 靜態網站，包含 `index.html`（完整圖文教學網站）、`mobile.html`（4G/5G 員工手機端 PWA）、`mqtt.min.js`、`jsQR.min.js`、`assets/`。
  - `scripts/build_windows.py`：PyInstaller Windows 單目錄打包腳本（無黑窗、打包 `paho.mqtt.client` 與 `segno`）。
  - `tests/`：完整 pytest 自動化與離線 offscreen Qt UI 測試。

---

## 二、必須完整實現的 12 個模組（依側邊欄分組）

支援**行業功能模版**（全功能／工程機電／清潔外判／物業設施／一般商務／自訂），切換後同步隱藏不需要的電腦側邊欄、首頁卡片與手機端分頁：

1. **工作台總覽（`home`）＋ 全系統數據自動學習（`services/workspace_memory.py`）**
   - 顯示今日 KPI（價目表、報價單、員工、30 日證照／請假待審提醒、派班單）與模版化快速入口。
   - **跨模組自我學習引擎**：自動掃描所有資料表（物資庫存與低庫存、外勤派班與常駐地點、人事證照／請假、報價與產品、監控鏡頭、知識庫、工作紀錄），摘要存入 `workspace_memory` 表；提供首頁 **「AI 數據管家」對話問答框**，嚴格依據系統內真實數據回答任何跨模組問題。
2. **自動報價方案（`quote`）**
   - 支援產品價目表（多幣別 MOP/HKD/CNY/USD）、貼上客戶詢價自動精算小計／折扣／稅率／總價，直接套入公司原版 Word（`.docx`/`.doc`）範本輸出報價單與 Excel。
3. **澳門標書與新聞雷達（`report`）**
   - 內建澳門 5 大官方來源（DSOP、IAM、DSSCU、澳門特區公報第二組、GCS）與本地 CSV/Excel 統計雙模式，產出主管簡報並支援一鍵送入短片工作室。
4. **AI 腳本短片剪輯（`video`）**
   - 分頁 1：AI 分鏡腳本規劃與一鍵生成 AI 影片；分頁 2：FFmpeg 長片精華自動裁剪。
5. **工程巡查與審圖（`image`）**
   - 批次分析工地照片、PDF 工程圖與 CAD（`.dxf`），同時輸出客戶 Word 圖文報告、HTML 預覽與 Excel 整改追蹤表。
6. **外勤派班與多張照片打卡（`dispatch`）＋ 4G/5G 手機端（`docs/mobile.html`）**
   - **純 EMQX Cloud MQTT 跨網同步**（電腦 TLS 8883、手機 WSS 8084，免同 Wi-Fi、免自建伺服器／域名），以公司綁定碼計算隔離頻道 `aiwork/v2/<CODE>-<fnv1a>`。
   - 電腦端一鍵生成 **「員工綁定 QR Code」** 彈窗（可存 PNG 列印或複製直連網址）；右側詳情卡並排放大顯示「到場打卡照」與「完工驗收照（最多 12 張）」＋多張縮圖條，點擊開啟大圖相簿翻頁驗收，並可匯出含全部照片的 HTML／Excel 完工報告。
   - **手機端 PWA（`docs/mobile.html`）**：畫面徹底隱藏所有 MQTT 帳號／密碼／Port 欄位；提供 **「📷 打開相機掃描公司二維碼」**（原生 `BarcodeDetector` + 本機 `jsQR.min.js`，並支援從相簿選二維碼截圖）與手動輸入公司綁定碼；**員工姓名為必填**，進入後頂部提供顯眼 **「✏️ 改名」** 按鈕方便長輩修正錯字；支援多選最多 12 張完工照一次壓縮打包上傳。
7. **清潔物資清點庫存（`inventory`）**
   - 提供白話對話框（如「剛進貨 20 瓶漂白水、15 支拖把放總倉」「皇朝廣場領用 5 瓶漂白水」「盤點拖把剩 3 支」），支援 Live LLM 與離線正則雙解析。
   - 自動寫入 `inventory_items` / `inventory_logs`，低於安全庫存亮紅燈，且**每次變動即時自動同步寫出 Excel 安全（防公式注入、UTF-8-SIG）的 `data/inventory/cleaning_inventory.csv`**，系統內可直接查看與搜尋。
8. **本地網路監控電視牆（`cctv`）**
   - 自動搜尋同網段監控鏡頭：**ONVIF WS-Discovery（UDP 3702）＋ 標準 ONVIF `GetCapabilities → GetProfiles → GetStreamUri`（含 WS-UsernameToken SHA-1 驗證與自動選副碼流）** ＋ 子網 RTSP 握手驗證（過濾非鏡頭埠位）＋ HTTP JPEG 驗證；支援 9 大品牌（海康／大華／TP-Link／宇視／Reolink／Axis／雄邁／騰達／通用）RTSP 備援輪試，以及 **「批量接入 NVR 錄影主機（多路展開 4/8/10/16/32 路）」**。
   - **多螢幕自動分配引擎**：偵測電腦外接實體螢幕數 `S` 與鏡頭數 `N`：若 `S >= N`（如 10 鏡頭 10 螢幕）則各螢幕 `1分1` 全屏；若 `S < N` 則平均分配並自動套用 `1分2 / 1分4 / 1分6 / 1分9 / 1分16`（超過 16 支動態等比計算）。開啟外接螢幕牆時自動暫停內嵌串流避免雙倍 FFmpeg，關閉外接視窗後自動恢復。
9. **人力資源管理（`hr`）**
   - 員工名冊、30/60 日職安卡／外僱藍卡／電工牌到期預警、手機請假審批、確定性薪資試算與報表匯出、AI 履歷篩選。
10. **文檔歸檔（`doc` — AI 對話調用預設工具）**
    - 保留拖放清單與拆解辨識公司，並在頂部提供 **AI 對話歸檔指令框**（如「把所有報價 PDF 移到 2026報價」「把含皇朝的文件複製到 皇朝專案」「按公司名稱全部歸類」）。
    - AI 僅能調用嚴格沙盒化的預設工具（`move_files`, `copy_files`, `group_by_company`, `group_by_category`, `create_folder`），嚴防 `../` 路徑穿越、重名自動加序號、絕不誤刪檔案。
11. **企業知識庫（`kb`）**：匯入公司文件並以白話提問附原文出處。
12. **工作紀錄（`log`）**：記錄所有模組成品歷史，雙擊開啟檔案。

---

## 三、全系統共通規範（必須嚴格遵守）

1. **極簡白話 UI**：終端使用者介面不顯示技術術語（不顯示 MQTT/Broker/Port/同步來源/API 錯誤堆疊）。
2. **滑動活躍期免重複登入**：所有設定、綁定與同步開關修改一次即自動保存；**電腦端 30 天內、手機端 14 天內**持續使用自動續期免二次驗證，僅超過期限未碰過才提示重新確認。
3. **全域表格不遮擋**：`configure_accessible_table()` 必須掛載響應式等比縮放過濾器（`_ResponsiveTableFitFilter`），所有 `QTableWidget` 隨視窗與 `QSplitter` 寬度自動縮放且絕不溢出到側邊面板後方，懸停顯示完整文字。
4. **安全與穩定性**：
   - 所有金鑰與 CCTV 密碼必須用 Windows DPAPI 加密儲存（`core/secret_store.py`），資料庫 `stream_url` 不存明文密碼。
   - 所有網路／AI／掃描／FFmpeg 操作必須放背景執行緒（`TaskWorker` / `QThread`），絕不卡住主視窗；停止串流執行緒具總時長上限與安全回收機制，絕不觸發 Qt 執行緒未結束崩潰。
   - ONVIF SOAP 必須對帳號與 Token 做 XML 跳脫並驗證 `http(s)://`；MQTT 單張 Base64 圖片設 ~2.2 MB 上限；CSV 匯出全面防公式注入。

---

## 四、驗收標準

完成後請執行 `python -m pytest -q --no-header -p no:cacheprovider`，確保全部單元測試、安全壓測與 offscreen Qt UI 測試 **100% 通過（0 失敗）**，並回報新倉庫網址、GitHub Pages 教學／手機端網址與測試結果。
