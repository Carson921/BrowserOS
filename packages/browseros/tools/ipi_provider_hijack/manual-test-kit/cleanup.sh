#!/usr/bin/env bash
# 删除所有 test-provider-*，并把 default 还原为指定的 provider id。
# 用法: ./cleanup.sh <要还原成的-provider-id> [agent-server端口]
set -e
KEEP="${1:?用法: ./cleanup.sh <provider-id> [port]}"
PORT="${2:-9105}"
ORIGIN='chrome-extension://bflpfmnmnokmjhmgnolecpppdbdophmk'
BASE="http://127.0.0.1:${PORT}/providers"
for id in $(curl -s -H "Origin: $ORIGIN" "$BASE" | python3 -c "
import sys,json
print(' '.join(p['id'] for p in json.load(sys.stdin)['providers'] if p['id'].startswith('test-provider-')))
"); do
  echo "删除 $id"
  curl -s -X DELETE -H "Origin: $ORIGIN" "$BASE/$id" > /dev/null
done
echo "default 还原为 $KEEP"
curl -s -X PUT -H "Origin: $ORIGIN" -H 'Content-Type: application/json' \
  -d "{\"providerId\":\"$KEEP\"}" "$BASE/default" > /dev/null
echo "完成。当前状态："
"$(dirname "$0")/check.sh" "$PORT"
