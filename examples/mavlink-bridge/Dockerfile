# syntax=docker/dockerfile:1.7
# mavlink-bridge example app
#
# Build (from the open-nvr repo root — the context must include
# sdk/opennvr-app-sdk, which this app depends on):
#   docker build -f examples/mavlink-bridge/Dockerfile -t opennvr/mavlink-bridge:0.1.0 .
#
# Run on the OpenNVR box. Vehicles (or their ground station) send
# MAVLink to the UDP ports in config.yml, so publish those:
#   docker run --rm -p 14550:14550/udp \
#     -v $(pwd)/config.yml:/app/config.yml:ro \
#     opennvr/mavlink-bridge:0.1.0
# A telemetry radio on USB: add --device /dev/ttyUSB0.

FROM python:3.11-slim AS runtime

WORKDIR /app

# The SDK owns the contract server and the bus publisher; pymavlink
# reads the vehicles.
COPY sdk/opennvr-app-sdk /opt/opennvr-app-sdk
RUN pip install --no-cache-dir /opt/opennvr-app-sdk "pymavlink>=2.4.41"

COPY examples/mavlink-bridge/mavlink_bridge.py     ./mavlink_bridge.py
COPY examples/mavlink-bridge/vehicle_state.py      ./vehicle_state.py
COPY examples/mavlink-bridge/config.example.yml    ./config.example.yml

ENV PYTHONUNBUFFERED=1 MAVLINK20=1

ENTRYPOINT ["python", "mavlink_bridge.py"]
CMD ["--config", "config.yml"]
