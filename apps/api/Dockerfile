FROM python:3.11-slim

WORKDIR /app

ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONUNBUFFERED=1

COPY apps/api/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY packages/xflows-engine/xflows_engine ./xflows_engine
COPY apps/api/app ./app

EXPOSE 10101

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "10101"]
