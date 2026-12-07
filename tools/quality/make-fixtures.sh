#!/usr/bin/env bash
# Run from a scratch directory. Pass a local path to the 1080p MediaTranscode intro.
set -euo pipefail
intro=${1:?Pass the path to frontend/media/cosmos-1080.mp4}
font=${FONT_FILE:-/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf}
ffmpeg -v error -y -ss 8 -i "$intro" -t 8 -vf scale=854:480:flags=lanczos -an -c:v libx264 -threads 2 -preset fast -crf 13 cinema.mp4
ffmpeg -v error -y -f lavfi -i 'testsrc2=size=854x480:rate=30:duration=8' -an -c:v libx264 -threads 2 -preset fast -crf 13 motion.mp4
ffmpeg -v error -y -f lavfi -i 'smptehdbars=size=854x480:rate=30:duration=8' -vf "drawtext=fontfile=$font:text='MediaTranscode example UI text':x='mod(t*130,w)':y=170:fontsize=24:fontcolor=white:box=1:boxcolor=black" -an -c:v libx264 -threads 2 -preset fast -crf 13 screen.mp4
