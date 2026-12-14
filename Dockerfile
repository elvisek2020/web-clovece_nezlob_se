FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    # Hlavičky X-Forwarded-* bere uvicorn jen od těchto adres (reverzní proxy).
    # Výchozí 127.0.0.1 = bez proxy se hlavičkám nevěří; za NPM nastavte v compose.
    FORWARDED_ALLOW_IPS=127.0.0.1

# Non-root uživatel (UID 1000)
RUN useradd -u 1000 -M -s /usr/sbin/nologin appuser

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY main.py .
COPY app ./app
COPY static ./static
RUN chown -R appuser:appuser /app
USER appuser

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://localhost:8000/health', timeout=4)" || exit 1

CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers"]
