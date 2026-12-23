FROM python:3.13-slim AS builder

WORKDIR /srv
RUN python -m venv /opt/venv
COPY requirements.txt .
RUN /opt/venv/bin/pip install --no-cache-dir -r requirements.txt

FROM python:3.13-slim

ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 PATH="/opt/venv/bin:$PATH"
WORKDIR /srv

COPY --from=builder /opt/venv /opt/venv
COPY app ./app

CMD ["python", "-m", "app.main"]
