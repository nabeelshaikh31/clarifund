FROM python:3.14-slim

# Tesseract reads screenshot uploads. Its English data comes with it.
RUN apt-get update \
    && apt-get install -y --no-install-recommends tesseract-ocr \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Copy only what the app runs, so no local database or secrets get in.
COPY app.py ./
COPY database/ database/
COPY statements/ statements/
COPY templates/ templates/
COPY static/ static/

# Run as an ordinary user. It owns /app so SQLite can create the database.
RUN useradd --create-home app && chown app /app
USER app

# One Tesseract thread: several compete badly on a small share of a processor.
ENV OMP_THREAD_LIMIT=1 PYTHONUNBUFFERED=1
CMD ["sh", "-c", "exec gunicorn app:app --preload --workers 2 --bind 0.0.0.0:${PORT:-10000}"]
