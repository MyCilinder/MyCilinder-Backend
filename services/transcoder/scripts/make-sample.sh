#!/usr/bin/env bash
# Creates a sample video for local testing of the Transcoder. Local development only.
#
#   services/transcoder/scripts/make-sample.sh [out.mp4] [seconds] [WxH] [fps]
#
# Defaults: sample.mp4, 20 s, 1280x720, 30 fps; H.264 + AAC in MP4. Use a .mov or .webm
# name for those containers. Needs ffmpeg, or Docker (it then runs ffmpeg in a container).
set -euo pipefail

out="${1:-sample.mp4}"
seconds="${2:-20}"
size="${3:-1280x720}"
fps="${4:-30}"

[[ "$seconds" =~ ^[0-9]+$ ]] || { echo "seconds must be an integer" >&2; exit 1; }
[[ "$size" =~ ^[0-9]+x[0-9]+$ ]] || { echo "size must look like 1280x720" >&2; exit 1; }
[[ "$fps" =~ ^[0-9]+$ ]] || { echo "fps must be an integer" >&2; exit 1; }

case "$out" in
  *.webm) codecs=(-c:v libvpx-vp9 -deadline realtime -cpu-used 8 -b:v 2M -c:a libopus) ;;
  *.mp4|*.mov) codecs=(-c:v libx264 -preset veryfast -pix_fmt yuv420p -c:a aac) ;;
  *) echo "use a .mp4, .mov or .webm file name" >&2; exit 1 ;;
esac

dir="$(cd "$(dirname "$out")" && pwd)"
name="$(basename "$out")"
args=(-hide_banner -loglevel error -y
  -f lavfi -i "testsrc2=size=${size}:rate=${fps}:duration=${seconds}"
  -f lavfi -i "sine=frequency=440:duration=${seconds}"
  "${codecs[@]}" -shortest)

if command -v ffmpeg >/dev/null 2>&1; then
  ffmpeg "${args[@]}" "$dir/$name"
else
  command -v docker >/dev/null 2>&1 || { echo "install ffmpeg or Docker" >&2; exit 1; }
  docker run --rm -u "$(id -u):$(id -g)" -v "$dir:/work" -w /work \
    "${FFMPEG_IMAGE:-jrottenberg/ffmpeg:7.1-alpine}" "${args[@]}" "/work/$name"
fi
echo "$dir/$name"
