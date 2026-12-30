# From the top folder: docker build -f kubernetes/Dockerfile -t registry.example.internal/runnerlight:0.4.0 .
FROM python:3.15-slim
LABEL org.opencontainers.image.title="Runnerlight" org.opencontainers.image.licenses="BUSL-1.1"
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
COPY main.py VERSION LICENSE /app/
COPY runnerlight /app/runnerlight
USER 10001:10001
EXPOSE 8080
ENTRYPOINT ["python3", "/app/main.py"]
