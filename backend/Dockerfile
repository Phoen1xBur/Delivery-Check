FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY config.py db.py main.py schemas.py security.py ./

RUN useradd -r -u 10001 appuser
USER appuser

EXPOSE 8085
CMD ["uvicorn", "main:app", "--host", "127.0.0.1", "--port", "8085", "--workers", "2"]
