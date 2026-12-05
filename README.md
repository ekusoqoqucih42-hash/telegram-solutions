# Telegram Solutions (Render Web Service)

A cloud-ready Python web service built with **Flask**, **Gunicorn**, and **Telethon** for deployment on **Render**.

## Setup & Deployment on Render

1. Create a new **Web Service** on Render and connect the GitHub repository:
   `https://github.com/ekusoqoqucih42-hash/telegram-solutions`

2. Configure build and start commands:
   - **Build Command:** `pip install -r requirements.txt`
   - **Start Command:** `gunicorn app:app --bind 0.0.0.0:$PORT --workers 1 --threads 4`

3. Add required **Environment Variables** in Render:
   - `TG_API_ID`
   - `TG_API_HASH`
   - `TG_SESSION_STRING` (optional)

4. Deploy the service and open the generated Render URL or `/health` endpoint.
