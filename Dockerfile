FROM python:3.12-slim

RUN apt-get update && apt-get install -y --no-install-recommends \
    borgbackup \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt gunicorn

COPY app.py .
COPY backend/ backend/
COPY frontend/ frontend/

RUN mkdir -p /app/data /app/logs /app/manifests /app/secrets /app/restores /app/backups /app/jobs

EXPOSE 5000

CMD ["gunicorn", "-w", "1", "--threads", "4", "-b", "0.0.0.0:5000", "--timeout", "300", "app:app"]
