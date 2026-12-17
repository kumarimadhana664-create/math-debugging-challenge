FROM python:3.11-slim

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

# Hugging Face Spaces runs containers as non-root UID 1000.
RUN mkdir -p /app/data && chmod -R 777 /app/data

ENV HOST=0.0.0.0 \
    PORT=7860 \
    ALLOW_SUBPROCESS_SANDBOX=1 \
    HTTPS=1 \
    BEHIND_PROXY=1 \
    MAX_PARALLEL_RUNS=8 \
    TIMEZONE_OFFSET_MINUTES=330 \
    STAFF_USERNAME=staff

EXPOSE 7860

CMD ["python", "app.py"]
