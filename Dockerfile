FROM python:3.11-slim

WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 OPSPILOT_DATA_DIR=/data

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY opspilot ./opspilot
COPY sandbox ./sandbox
COPY knowledge_seed ./knowledge_seed
COPY scripts ./scripts
COPY evals ./evals
COPY tests ./tests

VOLUME ["/data"]
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/api/health')"
CMD ["uvicorn", "opspilot.api:app", "--host", "0.0.0.0", "--port", "8000"]
