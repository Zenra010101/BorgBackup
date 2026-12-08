# BorgWeb Deployment Walkthrough — Render (Free Tier)

This guide walks through deploying **BorgWeb** to **Render** using its **Docker** runtime and a free `https://<your-service>.onrender.com` subdomain.

> **Important (Free Tier Limitations):**
> - **Ephemeral Storage:** Render's free tier does not include persistent disks. SQLite data (`data/app.db`), generated keys (`secrets/`), manifests, logs, and any local Borg repositories are reset whenever the service redeploys or spins down. Use the free tier for **demos/testing** (upgrade to a paid plan + Render Disk if you need persistent backups).
> - **Auto-Sleep:** Free web services spin down after 15 minutes of inactivity and take ~30–50 seconds to wake up on the next request.

---

## Prerequisites

1. Your project pushed to a **GitHub** (or GitLab / Bitbucket) repository containing:
   - `Dockerfile` (already configured with `borgbackup`, Python 3.12, and Gunicorn `-w 1 --threads 4` on port `5000`)
   - `app.py`, `backend/`, `frontend/`, `requirements.txt`
2. A free [Render](https://render.com) account (no credit card required for the free tier).

---

## Step 1 — Push Your Code to GitHub

Make sure your latest changes (including `Dockerfile`) are committed and pushed:

```bash
git status
git add .
git commit -m "Prepare BorgWeb for Render deployment"
git push origin main
```

> **Note:** Ensure `.env`, `data/`, `secrets/`, `logs/`, `manifests/`, and `restores/` are ignored in `.gitignore` so local credentials and test databases are not committed.

---

## Step 2 — Create a New Web Service on Render

1. Log in to the [Render Dashboard](https://dashboard.render.com).
2. Click **New +** → **Web Service**.
3. Connect your GitHub account (if not already connected) and select your **BorgBackup / it23project** repository.

---

## Step 3 — Configure the Service Settings

Fill in the web service form with these values:

| Field | Value |
| :--- | :--- |
| **Name** | `borgweb` (or any unique name — this becomes `https://<name>.onrender.com`) |
| **Region** | Choose the region closest to you |
| **Branch** | `main` (or your active branch) |
| **Language / Runtime** | **Docker** |
| **Dockerfile Path** | `./Dockerfile` (default) |
| **Instance Type** | **Free** (`$0 / month`) |

---

## Step 4 — Add Environment Variables

Scroll to the **Environment Variables** section and add:

| Key | Value |
| :--- | :--- |
| `PORT` | `5000` |
| `BORGWEB_ADMIN_PASSWORD` | Strong password for the `admin` user |
| `BORGWEB_STAFF_PASSWORD` | Strong password for the `staff` user |
| `BORGWEB_VIEWER_PASSWORD` | Strong password for the `viewer` user |

> **Why `PORT=5000`?** The `Dockerfile` binds Gunicorn to `0.0.0.0:5000` (`EXPOSE 5000`). Setting `PORT=5000` ensures Render's proxy and health checks route traffic to port `5000`.

---

## Step 5 — Deploy & Verify

1. Click **Deploy Web Service**.
2. Watch the **Logs** tab as Render builds the Docker image (installing `borgbackup` and Python dependencies) and starts Gunicorn:
   ```text
   Listening at: http://0.0.0.0:5000
   ```
3. Once the status changes to **Live**, open your assigned subdomain in the browser:
   ```text
   https://<your-service-name>.onrender.com
   ```
4. Log in with username `admin` and the password you set in `BORGWEB_ADMIN_PASSWORD`.

---

## (Optional) Step 6 — Keep the Demo Active During Presentations

Because Render's free tier spins down after 15 minutes of inactivity:
- Open the URL **1–2 minutes before** your demo/presentation so it wakes up ahead of time.
- Keep in mind that any backups or database changes made during a session will reset if the instance restarts.

---

## (Optional) Upgrading to Persistent Storage Later

If you later upgrade to a paid Render instance with a **Persistent Disk** mounted at `/var/data`:
1. Add a Render Disk mounted at `/var/data`.
2. Add these environment variables in Render (already supported by `backend/config.py`):
   - `BORGWEB_DB=/var/data/data/app.db`
   - `BORGWEB_LOG=/var/data/logs`
   - `BORGWEB_MANIFEST=/var/data/manifests`
   - `BORGWEB_SECRET=/var/data/secrets`
   - `BORGWEB_RESTORE_ROOT=/var/data/restores`
3. Store Borg repositories under `/var/data/backups` inside the app so repositories survive redeploys.
