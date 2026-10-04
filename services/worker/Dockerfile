FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    MPLBACKEND=Agg \
    EXORELAY_DATA_ROOT=/data \
    EXORELAY_WORK_ROOT=/work

WORKDIR /service

RUN apt-get update \
    && apt-get install -y --no-install-recommends build-essential git \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt ./requirements.txt
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app
RUN mkdir -p /data /work \
    && python -c "import app.main" \
    && useradd --create-home --uid 10001 worker \
    && chown -R worker:worker /service /data /work

USER worker
EXPOSE 8001

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8001"]
