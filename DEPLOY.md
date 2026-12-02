# Deploy: Render (backend) + Vercel (web page)

```
Browser ──> Vercel  (static/: index.html, app.js, styles.css, config.js)
               │  every /api/... call goes straight to ↓
               └──> Render (FastAPI + OCR, Docker, render.yaml)
```

Do the steps in this order: Render first, because Vercel needs the Render URL.

## 1. Put the code on GitHub (Render deploys from a repo)

In PowerShell:

```powershell
cd C:\Users\deepa\Downloads\Zamp\invoice-agent
```

```powershell
git init -b main
```

```powershell
git add .
```

```powershell
git commit -m "LedgerLens"
```

Then create an empty repo on github.com (or use GitHub Desktop: File → Add local repository → Publish) and push:

```powershell
git remote add origin https://github.com/<your-username>/ledgerlens.git
```

```powershell
git push -u origin main
```

`.gitignore` already keeps `.venv/` and `var/` out of the repo.

## 2. Backend on Render

1. render.com → **New + → Blueprint** → pick the repo. It reads `render.yaml` (Docker, free plan).
2. When it asks for `ANTHROPIC_API_KEY`, leave it empty (optional).
3. Wait for the build (about 5–10 min the first time). Copy the URL, e.g. `https://ledgerlens.onrender.com`.
4. Check it: open `https://<your-render-url>/api/health`. It should show `{"ok":true,...}`.

Free tier note: Render sleeps after 15 min idle; the first visit then takes ~1 minute. The page shows a "Waking up the server" message meanwhile. **Open the link a minute before any demo.**

## 3. Web page on Vercel

1. Edit `static/config.js` and put your Render URL in:
   ```js
   window.API_BASE = "https://ledgerlens.onrender.com";
   ```
2. Deploy the `static` folder (the Vercel CLI is already installed):

```powershell
cd C:\Users\deepa\Downloads\Zamp\invoice-agent\static
```

```powershell
vercel login
```

```powershell
vercel --prod
```

   When it asks: set up and deploy → yes; link to existing project → no; name → `ledgerlens`; directory → `./`; override settings → no.

   (Or on vercel.com: New Project → import the GitHub repo → **Root Directory: `static`**, Framework: Other, no build command.)

3. You get `https://ledgerlens.vercel.app` (or similar). **That is the link you send to Zamp.**

## 4. Lock the backend to your Vercel site (recommended)

Render dashboard → the `ledgerlens` service → Environment → set
`ALLOWED_ORIGINS` = `https://ledgerlens.vercel.app` (your exact Vercel URL, no trailing slash) → Save (it redeploys).

## Updating later

- Backend change: `git commit` + `git push` → Render redeploys by itself.
- Page change: `git push` (if Vercel is linked to the repo) or run `vercel --prod` again from `static`.

## Running locally (unchanged)

Leave `API_BASE = ""` locally and the single server serves both, as before:

```powershell
.venv\Scripts\python -m uvicorn app.main:app --port 8000
```

If `config.js` already holds the Render URL, the local page will call Render instead. Set it back to `""` for local-only testing.
