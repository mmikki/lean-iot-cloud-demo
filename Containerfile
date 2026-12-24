FROM docker.io/library/python:3.13-slim
COPY requirements.lock /tmp/
RUN pip install --no-cache-dir --root-user-action=ignore -r /tmp/requirements.lock
WORKDIR /work
