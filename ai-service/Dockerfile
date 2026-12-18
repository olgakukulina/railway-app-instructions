FROM python:3.11-slim AS worker

ENV PYTHONUNBUFFERED=1
WORKDIR /app

COPY requirements-runtime.txt .
RUN pip install --no-cache-dir -r requirements-runtime.txt
COPY . .
CMD ["python", "worker.py"]

FROM python:3.11-slim AS rag

ENV PYTHONUNBUFFERED=1
WORKDIR /app

RUN pip install --no-cache-dir torch --index-url https://download.pytorch.org/whl/cpu

COPY requirements-worker.txt .
RUN pip install --no-cache-dir -r requirements-worker.txt

COPY . .

CMD ["python", "worker.py"]
