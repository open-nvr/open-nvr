# syntax=docker/dockerfile:1.7
# drone-dispatch example app
#
# Build (from the open-nvr repo root — the context must include
# sdk/opennvr-app-sdk, which this app depends on):
#   docker build -f examples/drone-dispatch/Dockerfile -t opennvr/drone-dispatch:0.1.0 .
#
# Run on the OpenNVR box, where the app can reach the vehicle's MAVLink
# address in config.yml:
#   docker run --rm -v $(pwd)/config.yml:/app/config.yml:ro opennvr/drone-dispatch:0.1.0

FROM python:3.11-slim AS runtime

WORKDIR /app

# The SDK owns the contract server; pymavlink talks to the vehicle.
COPY sdk/opennvr-app-sdk /opt/opennvr-app-sdk
RUN pip install --no-cache-dir /opt/opennvr-app-sdk "PyYAML>=6.0,<7.0" "pymavlink>=2.4.41"

COPY examples/drone-dispatch/drone_dispatch.py     ./drone_dispatch.py
COPY examples/drone-dispatch/dispatch              ./dispatch
COPY examples/drone-dispatch/config.example.yml    ./config.example.yml

ENV PYTHONUNBUFFERED=1 MAVLINK20=1

ENTRYPOINT ["python", "drone_dispatch.py"]
CMD ["--config", "config.yml"]
