FROM python:3.11-slim

ENV PYTHONUNBUFFERED=1
ENV LIBREOFFICE_PATH=/usr/bin/soffice
ENV TMPDIR=/tmp

RUN apt-get update && apt-get install -y --no-install-recommends \
    libreoffice-core-nogui \
    libreoffice-writer-nogui \
    libreoffice-math-nogui \
    fonts-dejavu \
    fonts-liberation \
    tesseract-ocr \
    tesseract-ocr-rus \
    && rm -rf /var/lib/apt/lists/*

# Создаем рабочую директорию
WORKDIR /app

# Копируем файл с зависимостями
COPY requirements.txt .

# Устанавливаем Python-зависимости
RUN pip install --no-cache-dir -r requirements.txt

# Копируем весь код
COPY . .

# Создаем директории для временных файлов
RUN mkdir -p /tmp/tp_uploads /tmp/tp_convert

# HTTP API (опционально) + worker по умолчанию
EXPOSE 8000

CMD ["python", "-m", "app.worker"]