FROM python:3.12-slim

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# 7-Zip opens .7z, .rar, .cab and .exe driver packages.
COPY scripts/get_7zip.py ./scripts/
RUN python scripts/get_7zip.py

COPY app ./app

# Data (database + uploaded driver files) lives here — mount a volume at
# this path so it survives container restarts/recreation. Without a mounted
# volume, recreating the container wipes everything.
ENV PRINTBRIDGE_DATA_DIR=/data
RUN mkdir -p /data

EXPOSE 8000

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
