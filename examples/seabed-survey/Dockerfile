# syntax=docker/dockerfile:1.7
# seabed-survey example app
#
# Build (from the open-nvr repo root: the context must include
# sdk/opennvr-app-sdk, which this app depends on):
#   docker build -f examples/seabed-survey/Dockerfile -t opennvr/seabed-survey:0.1.0 .
#
# Or use the repo-root docker-compose.apps.yml overlay, which builds
# this image and generates the config from config.docker.yml.

FROM python:3.11-slim AS runtime

RUN apt-get update && apt-get install -y --no-install-recommends \
        ca-certificates \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Pillow makes the small pictures in the catalog's gallery. Everything
# else (contract server, OpenNVR client, config) comes with the SDK,
# installed from the repo checkout so the image matches the in-tree
# contract surface.
RUN pip install --no-cache-dir "Pillow>=10,<12"
COPY sdk/opennvr-app-sdk /opt/opennvr-app-sdk
RUN pip install --no-cache-dir /opt/opennvr-app-sdk

# The entry module's full import graph. A missed module here is a
# startup crash.
COPY examples/seabed-survey/seabed_survey.py   ./seabed_survey.py
COPY examples/seabed-survey/survey.py          ./survey.py
COPY examples/seabed-survey/config.example.yml ./config.example.yml
COPY examples/seabed-survey/config.docker.yml  ./config.docker.yml

ENV PYTHONUNBUFFERED=1

# No HEALTHCHECK: the app serves /health on contract_port and the App
# Catalog reads it. A container healthcheck on top would report a
# restart loop for an app whose only fault is that core is briefly down.

ENTRYPOINT ["python", "seabed_survey.py"]
CMD ["--config", "config.yml", "serve"]
