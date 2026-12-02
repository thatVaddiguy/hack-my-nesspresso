# One image for every add-on in extensions/; pick the add-on with the command.
#   docker build -f extensions/Dockerfile -t nespresso-hub-extensions .
#   docker run --rm --network host nespresso-hub-extensions python -m extensions.notifier --hub http://127.0.0.1:8077
FROM python:3.12-slim-bookworm
ENV PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 TZ=Etc/UTC
RUN apt-get update && apt-get install -y --no-install-recommends tzdata && rm -rf /var/lib/apt/lists/*
COPY requirements-extensions.txt /tmp/
RUN pip install -r /tmp/requirements-extensions.txt
WORKDIR /app
COPY extensions/ extensions/
# the metrics router test and lan_auth `install` import the hub package; sidecars do not need it
COPY nespresso_hub/ nespresso_hub/
VOLUME /data
CMD ["python", "-m", "extensions.notifier", "--help"]
