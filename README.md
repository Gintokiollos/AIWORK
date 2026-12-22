# AIWORK — 企業多模態 AI 桌面工作台

讓一般企業同仁不需學習提示詞（Prompt）即可上手的 **Python + PySide6 原生桌面應用程式**，整合文件歸檔、權限隔離知識庫、行業資訊雷達、確定性報價方案、工程／物業圖面巡查與多模態 AI 短片製作。

## 核心功能模組

- **文檔與知識**
  - **文檔整理歸檔**：批次解析 `.docx` / `.doc` / `.pdf` / `.xlsx` / `.csv` / `.txt` / `.md`，自動辨識公司與日期，採非破壞性複製歸檔並匯出清單。
  - **企業知識庫問答**：SQLite FTS5 全文檢索＋角色權限（RBAC）前置隔離，回答嚴格附 `[來源：檔名 #片段]`，資料不足明確拒答。
- **商務與情報**
  - **行業資訊雷達與報表**：支援本地表格統計與外網搜尋（公開標書／新聞／影片），可下載原文章、PDF 附件與原片，整理重點並推送摘要。
  - **報價方案生成**：支援匯入價目表或套用自家 Word／Excel 報價單範本；單價、折扣上限警示、稅率與總計皆由 Python 確定性計算引擎負責，並可產生客戶提案書。
- **圖面與影音**
  - **圖面巡查分析**：批次檢視圖片、PDF 與 CAD（`.dxf`）工程／物業圖面，支援多模態視覺巡查、人工覆核與巡查報告匯出。
  - **AI 影片工作室**：支援串接下載之網路素材與原片，呼叫視覺模型觀影整理分鏡，再呼叫 AI 影片生成模型（如 Seedance／OpenAI 相容影片介面）並混合原片精彩片段剪輯合成短片。
- **模型設定與體驗**
  - 支援淺色／深色雙主題、字體即時縮放與全站防凍結背景執行（`QThread`）。
  - 設定視窗提供**一鍵從 API 載入可用模型清單**，並自動依「文字／視覺／影片／向量」分類至下拉式選單；未填金鑰時可切換離線試用（Mock）模式。

## 環境需求與安裝

- Python 3.10+（已於 Windows + Python 3.11 + PySide6 驗證）

```powershell
pip install -r requirements.txt
```

## 設定模型連線（`.env`）

1. 複製 `.env.example` 為 `.env`，填入對應的 API 服務網址與金鑰（`.env` 已列入 `.gitignore`，不會上傳至版本庫）。
2. 亦可直接啟動程式後，點擊「系統與公司設定 → 進階／資訊人員連線設定」，輸入網址與金鑰後點擊 **「從 API 載入可用模型清單」** 依分類挑選模型。

## 啟動方式

```powershell
python run_app.py
```

或於 Windows 直接雙擊 `run.bat`。

## 自動化測試

執行一鍵自檢（自動產生測試資料並執行完整 `pytest` 與無頭 UI 測試）：

```powershell
python scripts/run_self_test.py
```

## 打包成 Windows 單機版（PyInstaller）

所有執行期資料與設定皆透過 `core/paths.py` 解析，支援直接打包給無 Python 環境的電腦使用：

```powershell
pip install pyinstaller
pyinstaller --noconfirm --windowed --name "AIWORK" run_app.py
```

打包完成後，將 `dist/AIWORK/` 整個資料夾（連同 `.env`）壓縮發佈即可直接執行。
