#!/usr/bin/env bash
# 在本目录起一个静态服务，端口 8020。Ctrl-C 停止。
cd "$(dirname "$0")" && python3 -m http.server 8020 --bind 127.0.0.1
