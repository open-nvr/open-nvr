#!/bin/sh
# Copyright (c) 2026 OpenNVR
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# Builds /opt/qcom-gst: the part of Qualcomm's GStreamer build that hardware
# video decode needs (detect_pipeline/qualcomm_decode.py), with every shared
# library it loads except the C library family. Run in an ubuntu:24.04 build
# stage of the detect-pipeline Dockerfile; the result is copied into the
# -qualcomm image, which is Debian.
#
# Why Qualcomm's build: stock GStreamer finds the board's decoder and then
# stops with "Video device uses an unsupported pixel format". Qualcomm
# patches the whole stack (core, base, good, bad), so the launcher, the
# plugins and their libraries all come from its PPA and are kept together,
# apart from the image's own libraries.
#
# Measured on an Arduino Ventuno Q (2026-12-07): the bundle is 19 MB and 37
# libraries, runs unchanged inside python:3.11-slim (Debian 13), and decodes
# H.264 and H.265 from RTSP to raw I420 on stdout.
set -eu
OUT="${1:-/opt/qcom-gst}"
export DEBIAN_FRONTEND=noninteractive

apt-get update -qq
apt-get install -y -qq --no-install-recommends ca-certificates software-properties-common gnupg
add-apt-repository -y ppa:ubuntu-qcom-iot/qcom-ppa
apt-get update -qq
apt-get install -y -qq --no-install-recommends \
    gstreamer1.0-tools gstreamer1.0-plugins-base gstreamer1.0-plugins-good gstreamer1.0-plugins-qcom-bad

ARCH_DIR="/usr/lib/$(dpkg-architecture -qDEB_HOST_MULTIARCH 2>/dev/null || echo aarch64-linux-gnu)"
PLUGINS="$ARCH_DIR/gstreamer-1.0"
mkdir -p "$OUT/bin" "$OUT/lib" "$OUT/plugins" "$OUT/libexec"

cp /usr/bin/gst-launch-1.0 /usr/bin/gst-inspect-1.0 "$OUT/bin/"
cp "$(find /usr/lib /usr/libexec -name gst-plugin-scanner | head -1)" "$OUT/libexec/"
# rtspsrc and its RTP stack, the H.264/H.265 parsers, the V4L2 decoders, and
# the three elements that turn a decoded frame into the detect feed.
for p in coreelements rtsp rtp rtpmanager udp tcp videoparsersbad video4linux2 videorate videoconvertscale; do
    [ -f "$PLUGINS/libgst$p.so" ] || { echo "bundle-qcom-gst: plugin $p is missing from Qualcomm's packages" >&2; exit 1; }
    cp "$PLUGINS/libgst$p.so" "$OUT/plugins/"
done

# Every library those load, except the C library family: the image runs
# them on its own (newer) glibc.
for f in "$OUT"/bin/* "$OUT"/libexec/* "$OUT"/plugins/*; do
    ldd "$f" 2>/dev/null | awk '/=> \// {print $3}'
done | sort -u | grep -v -E '/(libc|libm|libdl|libpthread|librt|libresolv|ld-linux-[a-z0-9_-]+|libgcc_s|libstdc\+\+)\.so' \
  | while read -r lib; do cp -L "$lib" "$OUT/lib/"; done

# Proof that this is Qualcomm's build and not stock GStreamer under the same
# package names: only Qualcomm's knows the decoder's compressed frame format,
# and only a build that knows it can ask the decoder for plain NV12. The PPA
# is not pinned, so a change there must stop the build here, not show up on
# a board as "unsupported pixel format".
if ! grep -q -a "NV12_Q08C" "$OUT"/lib/libgstvideo-1.0.so.* "$OUT/plugins/libgstvideo4linux2.so" 2>/dev/null; then
    echo "bundle-qcom-gst: the packages installed are not Qualcomm's GStreamer build (no NV12_Q08C format in them)" >&2
    exit 1
fi

# What was bundled, for the record and for a licence request.
dpkg-query -W -f='${db:Status-Abbrev} ${Package} ${Version}\n' 2>/dev/null \
    | awk '$1 == "ii" && $2 ~ /gst/ {print $2, $3}' | sort > "$OUT/VERSIONS"
echo "bundle-qcom-gst: $(ls "$OUT/plugins" | wc -l) plugins, $(ls "$OUT/lib" | wc -l) libraries, $(du -sm "$OUT" | cut -f1) MB"
