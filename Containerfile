# The back end: the worker, the web part, the database's setup and the tests.
# FOR DEMONSTRATION ONLY.
FROM docker.io/library/python:3.13-slim
COPY requirements.lock /tmp/
RUN pip install --no-cache-dir --root-user-action=ignore -r /tmp/requirements.lock
WORKDIR /app
COPY demo/ demo/
COPY recon/ recon/
COPY contract/ contract/
COPY db/ db/
COPY device/model_device.py device/site_program.py device/site_store.py device/
COPY docs/production.md docs/
ENV PYTHONPATH=/app:/app/recon PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
