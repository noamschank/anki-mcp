# Build from the repository root:  fly deploy  (fly.toml points here)
FROM python:3.13-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 DATA_DIR=/data PORT=8080
RUN pip install --no-cache-dir anki==26.9.5
WORKDIR /app
COPY anki-addon/claude_connector/server.py anki-addon/claude_connector/anki_bridge.py \
     anki-addon/claude_connector/study_settings.py cloud/cloud_app.py /app/
EXPOSE 8080
CMD ["python", "/app/cloud_app.py"]
