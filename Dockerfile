FROM python:3.12-slim

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app
COPY dataset ./dataset
COPY evals ./evals
COPY .env.example ./.env.example

ENV HOST=0.0.0.0
ENV PORT=8000
ENV TWIGGY_DB_PATH=/app/data/twiggy.db

RUN mkdir -p /app/data

EXPOSE 8000

CMD ["sh", "-c", "uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000}"]
