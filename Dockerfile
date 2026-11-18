# one image for the exchange, the price feed, the tracker and the website
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

CMD ["python", "web/app.py", "localhost:5672", "--port", "8000", "--public"]
