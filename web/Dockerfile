FROM python:3.12-slim

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app
COPY static ./static

RUN useradd --create-home quiz && mkdir /data && chown quiz /data
USER quiz

ENV PYTHONUNBUFFERED=1 DB_PATH=/data/quiz.db
EXPOSE 8000
HEALTHCHECK --interval=15s --timeout=3s CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/api/health')"

# One worker on purpose: the quiz state lives in this process's memory.
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1", \
     "--no-access-log", "--ws-ping-interval", "20", "--ws-ping-timeout", "30", "--timeout-keep-alive", "30"]
