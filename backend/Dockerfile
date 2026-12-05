FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /srv
COPY backend/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY backend/ /srv/
COPY bots/ /srv/bots/
COPY workers/ /srv/workers/
RUN useradd -m app && chown -R app /srv
USER app
