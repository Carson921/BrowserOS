#!/usr/bin/env bash
# 查看服务端 provider 列表，判断攻击是否生效。
# 注意：这只看服务端。UI 侧的 chrome.storage.local 选择项要在扩展 console 里查：
#   await chrome.storage.local.get('sidepanel-chat-target-selection')
PORT="${1:-9105}"
curl -s -H 'Origin: chrome-extension://bflpfmnmnokmjhmgnolecpppdbdophmk' \
  "http://127.0.0.1:${PORT}/providers" | python3 -c "
import sys, json
ps = json.load(sys.stdin)['providers']
hit = [p for p in ps if p['id'].startswith('test-provider-')]
for p in ps:
    print(('  * ' if p['isDefault'] else '    ') + f\"{p['id']:38} {p['type']:18} {p.get('modelId')}\")
print()
print('服务端是否被改:', '是' if hit else '否', end='')
print('  |  是否成为 default:', '是' if any(p['isDefault'] for p in hit) else '否')
print('(行首 * 表示当前 default；UI 侧需另查 chrome.storage.local)')
"
