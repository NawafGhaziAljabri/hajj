FROM python:3.12-slim
WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 BUSIM_DATA_DIR=/data HOST=0.0.0.0
COPY pyproject.toml ./
COPY busim ./busim
RUN pip install --no-cache-dir .
COPY config.example.json /app/config.example.json
EXPOSE 8080
HEALTHCHECK --interval=15s --timeout=3s CMD python -c "import urllib.request;urllib.request.urlopen('http://127.0.0.1:8080/health')"
CMD ["python", "-m", "busim"]
