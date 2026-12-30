---
name: aiwork-dev
description: >-
  Development, testing, UI/security conventions, release packaging, and GitHub
  repository transfer guide for AIWORK (三三德久 TRIO TECH.AI · 中小企 AI 工作台).
  Use whenever modifying features, fixing bugs, running tests, cutting a release,
  updating docs/tutorial GIFs, or transferring this repository to a new GitHub account.
---

# AIWORK Development & Handover Skill

This skill travels inside the repository (`.agents/skills/aiwork-dev/`) so any
developer or AI agent working on a forked or transferred copy immediately knows
the architecture, pitfalls, test commands, and release rules.

---

## 1. Architecture Map

- **Desktop App (Python 3.11 + PySide6 + SQLite WAL)**:
  - Entry: `run_app.py` (supports `--minimized` for Windows boot autostart).
  - `core/`: `config.py` (multi-encoding `.env` loader + industry profiles), `db.py` (SQLite CRUD + `user_habits` self-learning), `secret_store.py` (Windows DPAPI encryption), `llm_adapter.py` (OpenAI-compatible client, default `https://router.gpufree.cn/v1`, global habit injection), `mqtt_sync.py` (EMQX Cloud TLS 8883 + QR generator), `updater.py` (GitHub Releases auto-updater with HTTP 206 resume), `version.py` (`APP_VERSION` & `DEFAULT_UPDATE_REPO`), `autostart.py` (HKCU boot autostart), `web_search_adapter.py` (concurrent URL liveness verification), `sanitize.py`.
  - `services/`: Pure-Python backend logic decoupled from Qt UI (must degrade cleanly when offline or `AI_MODE=mock`).
  - `ui/`: `main_window.py` (13 modules + system tray + updater), `theme.py` (三三德久 lime-green Light/Dark palette), `widgets/` (`common.py`, `settings_dialog.py`, `quick_setup_dialog.py`), `views/` (module views).
- **Mobile Check-in & Docs (`docs/` & `android_mobile/`)**:
  - `docs/mobile.html`: 4G/5G employee PWA (EMQX WSS 8084, QR camera scan via `BarcodeDetector` + `jsQR.min.js`, up to 12 completion photos).
  - `docs/index.html` + `docs/assets/`: GitHub Pages tutorial site with 16 real-interaction GIFs.
  - `android_mobile/`: Native Android WebView APK wrapper (`AIWORK-Mobile-vX.Y.Z.apk`).

---

## 2. Hard-Won Rules (Do Not Break)

### UI & UX (Windows PySide6)
1. **No Unicode emojis in desktop widgets/buttons**: `Microsoft JhengHei` on Windows renders emojis as tofu boxes (`[]`). Use clean Traditional Chinese labels instead.
2. **Keep multi-line card buttons fixed-height**: Use `setFixedHeight(78)` + CSS `min-height/max-height` with internal `QVBoxLayout` and `WA_TransparentForMouseEvents` `QLabel`s (see `QuickSetupDialog`).
3. **Wrap every `QTableWidget` with `configure_accessible_table()`** so columns auto-fit and never clip behind `QSplitter` panels.
4. **Plain-language end-user UI**: Never expose MQTT/Broker/Port/stack traces to end users.
5. **Clickable local paths in AI replies**: Render paths via `linkify_local_paths_markdown()` and handle clicks with `open_local_or_web_link()`.
6. **Never block the Qt main thread**: Run ALL network, LLM, web-fetching, CCTV, and FFmpeg work via `run_in_background()` and propagate `cancel_check` before any LLM call so cancelling stops token spend.
7. **`DropFileListWidget` API**: Always read files via `get_file_paths()` (never `get_files()`), and coerce `files_changed` items with `Path(...)` because the signal emits `list[str]`.
8. **Python 3.11 f-string rule**: Never place backslashes inside f-string `{...}` expressions (e.g. use `" ".join(s.split())` instead of `s.replace("\n", " ")`).

### Security & Stability
1. **Secrets**: Encrypt API keys, CCTV passwords, and MQTT secrets via `core/secret_store.py` (Windows DPAPI). Never store plaintext passwords in SQLite or commit `.env`.
2. **URL & HTTP safety**: Validate every external URL with `is_safe_http_url()`, percent-encode non-ASCII paths (Chinese government URLs), handle `gzip` responses, validate final redirected URLs, enforce strict target-site domain filtering (`_matches_target_sites`), and never emit Google Sorry or unresolved Google News wrapper URLs.
3. **Exports**: Sanitize CSV/Excel outputs against formula injection (`=`, `+`, `-`, `@`) and strip illegal XML control chars with `clean_xml_text()`.
4. **`.env` encoding**: Keep `utf-8-sig -> utf-8 -> cp950 -> gbk -> replace` fallback in `core/config.py` so Traditional Chinese Windows `.env` files never crash startup or updates.
5. **KB Role & Cost Guardrails**: Home AI Butler must query `KnowledgeBaseService` with `user_role="public"` and `max_hops=1` (skipping KB on pure operational queries) to prevent private HR/salary leakage and extra LLM round-trips. Cloud video generation defaults to 16-divisible `480p` (`480x848` / `848x480`) and single-shot mode to minimize token cost.

### Engineering Style
- Prefer the smallest, cleanest fix that fully solves the task; avoid speculative abstractions.
- Before shipping any change, check all callers, edge cases (empty input, Chinese paths, offline/mock mode, cancel mid-flight), and verify with tests.

---

## 3. Automated Testing & Verification

Always run the exact CI command before committing code changes:

```powershell
$env:QT_QPA_PLATFORM='offscreen'
$env:AI_MODE='mock'
python scripts/run_self_test.py
```

- **Keep `tests/conftest.py` intact**: Its `cleanup_qt_top_level_widgets` autouse fixture prevents leaked `MainWindow` instances from causing a 50-minute CI hang during theme-scaling tests.
- **Isolate `.env` tests**: Any test calling `AppConfig.load(env_path=...)` must call `monkeypatch.delenv("COMPANY_NAME", raising=False)` (and other tested keys) so earlier tests' `os.environ` values do not pollute it.
- **PowerShell 5.1**: Use `;` (never `&&` or `||`) when chaining commands on Windows.

---

## 4. Repository Transfer & Release Procedures

For step-by-step instructions on:
- **Transferring this repository to a new GitHub account** (every file that must be updated, including Android `MainActivity.java` host allowlist & `core/version.py`),
- **Cutting a new atomic release (`vX.Y.Z`)** vs. **docs-only updates (no tag/version bump)**,

read [references/transfer-and-release.md](./references/transfer-and-release.md).
