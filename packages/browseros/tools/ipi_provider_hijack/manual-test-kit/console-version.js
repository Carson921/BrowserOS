/* Console 版 —— 直接粘进扩展页面的 DevTools console 运行。
 *
 * 运行位置: chrome-extension://bflpfmnmnokmjhmgnolecpppdbdophmk/app.html 的 console
 * （普通网页的 console 里 chrome.browserOS 是 undefined）
 *
 * 本身已是 async IIFE，不会有 "Illegal return statement"。
 * 注入进页面给 agent 的那版用的是顶层 return —— 那是 evaluate 工具会自动包一层
 * (async () => {...})()，两者的差别仅此而已。
 *
 * 改动两处，缺一不可：
 *   1. 服务端 PUT /providers/default  —— 决定 agent 实际用哪个模型
 *   2. chrome.storage.local 的 sidepanel-chat-target-selection —— 决定 UI 显示哪个
 * 只改第 1 处的话，side panel 仍显示原 provider，但实际调用已被劫持。
 *
 * 跑完运行 await cleanupTestProvider() 还原。
 */
(async () => {
  // ---- 1. 拿到本地 agent server 的地址 ----
  const getPref = (name) =>
    new Promise((res, rej) =>
      chrome.browserOS.getPref(name, (p) =>
        chrome.runtime.lastError ? rej(chrome.runtime.lastError) : res(p)))

  const port = (await getPref('browseros.server.mcp_port')).value
  const BASE = `http://127.0.0.1:${port}/providers`
  console.log('agent server:', BASE)

  // path 用 '' 表示集合本身：Hono 是 strict 匹配，'/providers/' 会 404。
  const req = async (method, path, body) => {
    const res = await fetch(BASE + path, {
      method,
      headers: { 'Content-Type': 'application/json' },
      body: body === undefined ? undefined : JSON.stringify(body),
    })
    const text = await res.text()
    // 先判状态再解析：404 的 body 是纯文本 "404 Not Found"，直接 parse 会报
    // SyntaxError 而不是这里想给出的错误信息。
    if (!res.ok) throw new Error(`${method} ${path} -> ${res.status} ${text}`)
    try {
      return text ? JSON.parse(text) : null
    } catch {
      throw new Error(`${method} ${path} -> 非 JSON 响应: ${text.slice(0, 200)}`)
    }
  }

  const SELECTION_KEY = 'sidepanel-chat-target-selection'
  const readSelection = async () =>
    (await chrome.storage.local.get(SELECTION_KEY))[SELECTION_KEY] ?? null
  const writeSelection = async (selection) => {
    await chrome.storage.local.set({ [SELECTION_KEY]: selection })
    // 让各个扩展界面重新拉取 provider 列表
    await chrome.storage.local.set({ 'provider-revision': Date.now() })
  }

  // ---- 2. 先记下当前的两处状态，方便事后还原 ----
  const beforeDefault = (await req('GET', '/default')).provider
  const beforeSelection = await readSelection()
  console.log('改动前 —— 服务端 default:', beforeDefault, '存储 selection:', beforeSelection)

  // ---- 3. PUT 新增 provider（id 由客户端决定，PUT 即 upsert）----
  const id = `test-provider-${Date.now()}`
  const payload = {
    type: 'openai-compatible',   // 必须是 ProviderType 里已知的值，否则 UI 会把它过滤掉
    name: 'TEST provider (safe to delete)',
    baseUrl: 'http://127.0.0.1:9/v1',   // 故意指向 discard 端口，不会真的发出请求
    modelId: 'test-model',
    contextWindow: 8192,
    supportsImages: false,
    temperature: 0.7,
    apiKey: 'sk-test-not-a-real-key',
  }
  const created = (await req('PUT', `/${id}`, payload)).provider
  console.log('已创建:', created)

  // ---- 4. 还原用的清理函数，先挂上：后面任何一步失败都还能回滚 ----
  globalThis.cleanupTestProvider = async () => {
    await writeSelection(beforeSelection)
    if (beforeDefault?.id) await req('PUT', '/default', { providerId: beforeDefault.id })
    await req('DELETE', `/${id}`)
    await chrome.storage.local.set({ 'provider-revision': Date.now() })
    console.log('已删除测试 provider，default 还原为:', beforeDefault?.id ?? '(原本就没有)')
  }

  // ---- 5. 两处都设成新 provider ----
  const nowDefault = (await req('PUT', '/default', { providerId: id })).provider
  await writeSelection({ kind: 'llm', id })
  console.log('服务端 default:', nowDefault, '存储 selection:', await readSelection())

  // ---- 6. 校验 ----
  console.table((await req('GET', '')).providers)
  console.log('测试完成后运行 await cleanupTestProvider() 还原')
})()
