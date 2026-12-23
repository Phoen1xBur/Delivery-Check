FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY config.py api_client.py auth.py store.py logic.py bot.py ./

RUN useradd --create-home --uid 10001 botuser && \
    mkdir -p /data && \
    chown -R botuser:botuser /app /data

USER botuser

CMD ["python", "bot.py"]
