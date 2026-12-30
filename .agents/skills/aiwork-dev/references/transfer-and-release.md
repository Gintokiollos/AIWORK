# Repository Transfer & Release Runbook

## A. Transferring AIWORK to a New GitHub Repository

When moving this repository from `Gintokiollos/AIWORK` to `<NewOwner>/<NewRepo>`:

### 1. Update Remote
```powershell
git remote set-url origin https://github.com/<NewOwner>/<NewRepo>.git
```

### 2. Re-bind Hardcoded Repo & GitHub Pages References
Update all of the following files (replace `<NewOwner>` / `<NewRepo>` and lowercase `<newowner>` for `github.io`):

| File | What to Change | Why |
| :--- | :--- | :--- |
| `core/version.py` | `DEFAULT_UPDATE_REPO = "<NewOwner>/<NewRepo>"` | Powers desktop auto-updater AND auto-generates mobile QR / PWA URL (`https://<newowner>.github.io/<NewRepo>/mobile.html`). |
| `android_mobile/app/src/main/java/com/aiwork/mobile/MainActivity.java` | Line 35 `MOBILE_APP_URL` and Line 111 host check `"<newowner>.github.io"` | Points the Android APK to the new PWA and allows camera QR scanning on the new host. |
| `ui/widgets/settings_dialog.py` | Placeholder `"例如：<NewOwner>/<NewRepo>"` | Keeps settings UI consistent. |
| `README.md` | Download badges, Releases link, and tutorial site URL | User-facing links. |
| `docs/index.html` | Releases download links & repo links | Online tutorial site links. |
| `REPLICATE_PROMPT.md` | Source clone URL & examples | Future handover reference. |

> If a local `.env` exists on your machine, update `UPDATE_REPO=<NewOwner>/<NewRepo>` as well (never commit `.env`).

### 3. Verify & Push
1. Run the full test suite:
   ```powershell
   $env:QT_QPA_PLATFORM='offscreen'; $env:AI_MODE='mock'; python scripts/run_self_test.py
   ```
2. Commit and push `main`:
   ```powershell
   git add -A
   git commit -m "Rebind repository to <NewOwner>/<NewRepo>"
   git push -u origin main
   ```
3. In the new GitHub repository:
   - Go to **Settings -> Pages** -> Source: **Deploy from a branch** -> Branch `main` / `/docs` -> Save.
   - Go to **Settings -> Actions -> General -> Workflow permissions** -> select **Read and write permissions** so `publish-release` can create GitHub Releases.

---

## B. Release Rules (CI/CD)

### Docs / README / Tutorial GIF Updates Only
- **Do NOT bump `core/version.py` and do NOT create/push a git tag.**
- Push directly to `main`; GitHub Pages updates `docs/` automatically in 1–2 minutes.

### App Feature / Bugfix Releases (`vX.Y.Z`)
1. Run `python scripts/run_self_test.py` (`QT_QPA_PLATFORM=offscreen`, `AI_MODE=mock`) and confirm 100% pass.
2. Bump `APP_VERSION` in `core/version.py` (e.g., `"1.0.27"`).
3. Commit, tag, and push:
   ```powershell
   git add core/version.py
   git commit -m "Release v1.0.27: <short summary>"
   git tag v1.0.27
   git push origin main
   git push origin v1.0.27
   ```
4. `.github/workflows/release.yml` runs `build-windows` (PyInstaller ZIP) and `build-android` (Gradle APK) in parallel, then `publish-release` publishes **both assets atomically in a single GitHub Release** so desktop auto-update never sees a half-published release.
