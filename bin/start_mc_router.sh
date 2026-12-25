#!/bin/sh
# mc-router launcher for mutsumi (replaces lazymc on 25565).
# Java backend: 127.0.0.1:25566 (unchanged), scaler: 127.0.0.1:8080.
set -eu
exec mc-router \
  -port 25565 \
  -default 127.0.0.1:25566 \
  -auto-scale-allow-deny /home/tekkamelon/.config/minecraft_manage_tools/allow-deny.json \
  -auto-scale-webhook-url http://127.0.0.1:8080/scale \
  -auto-scale-webhook-wake-timeout 180s \
  -auto-scale-webhook-timeout 90s \
  -auto-scale-down-after 2m \
  -auto-scale-wake-hold 120s \
  -auto-scale-wake-kick-message "Minecraft server is starting... Please reconnect in a moment" \
  -auto-scale-asleep-motd "Minecraft server is sleeping
Join to start it" \
  -auto-scale-loading-motd "Minecraft server is starting...
Please wait"
