FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends \
    curl \
    ca-certificates \
    docker-cli \
    openssh-client \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY nogoros ./nogoros
COPY workers ./workers
COPY scripts ./scripts
COPY database ./database
COPY infra/windows-server ./infra/windows-server
COPY static ./static
COPY main.py ./

RUN mkdir -p /app/storage/habitat

EXPOSE 3456

CMD ["python", "main.py"]
