FROM python:3.11-slim

WORKDIR /app
COPY pyproject.toml README.md LICENSE config.yaml ./
COPY src/ ./src/
COPY alembic.ini ./
COPY alembic/ ./alembic/

RUN pip install --no-cache-dir -e .

EXPOSE 8000
CMD ["pricewatch", "serve", "--host", "0.0.0.0", "--port", "8000"]
