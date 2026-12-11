FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt
COPY app ./app
# Tools run with docker exec: device tokens (docs/RUNBOOK.md) and the knowledge-base import; the others are laptop scripts.
COPY tools/issue_device_token.py ./tools/issue_device_token.py
COPY tools/import_knowledge_base.py ./tools/import_knowledge_base.py
# Do NOT copy the development SQLite DB into the image.
RUN mkdir -p /data && chown -R 10001:10001 /data /app
USER 10001
EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1"]
