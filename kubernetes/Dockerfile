# From the top folder: docker build -f kubernetes/Dockerfile -t registry.example.internal/runhold:0.2.0 .
FROM python:3.13-slim
ENV PYTHONDONTWRITEBYTECODE=1
COPY main.py VERSION LICENSE /app/
COPY runhold /app/runhold
USER 10001
ENTRYPOINT ["python3", "/app/main.py"]
