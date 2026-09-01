import { describe, expect, it, spyOn } from 'bun:test'
import type { CdpBackend } from './backends/types'
import { Browser } from './browser'

describe('Browser', () => {
  it('creates a normal window when no visible window exists', async () => {
    const createWindowCalls: unknown[] = []
    const createTabCalls: unknown[] = []
    const tab = {
      targetId: 'target-1',
      tabId: 11,
      url: 'https://example.com',
      title: 'Example',
      isActive: false,
      isLoading: false,
      loadProgress: 1,
      isPinned: false,
      windowId: 7,
    }
    const cdp = {
      Browser: {
        getWindows: async () => ({ windows: [] }),
        createWindow: async (params?: unknown) => {
          createWindowCalls.push(params)
          return {
            window: {
              windowId: 7,
              windowType: 'normal',
              bounds: {},
              isActive: true,
              isVisible: true,
              tabCount: 0,
            },
          }
        },
        createTab: async (params: unknown) => {
          createTabCalls.push(params)
          return { tab }
        },
        getTabInfo: async () => ({ tab }),
      },
      Target: {
        on: () => () => {},
      },
      isConnected: () => true,
      connectionEpoch: () => 1,
    } as unknown as CdpBackend
    const browser = new Browser(cdp)

    await expect(
      browser.newPage('https://example.com', { background: true }),
    ).resolves.toBe(1)

    expect(createWindowCalls).toEqual([undefined])
    expect(createTabCalls).toEqual([
      {
        url: 'https://example.com',
        background: true,
        windowId: 7,
      },
    ])
  })

  it('extracts interactive elements from a URL and closes the temporary page', async () => {
    const cdp = {
      Target: { on: () => () => {} },
      isConnected: () => true,
      connectionEpoch: () => 1,
    } as unknown as CdpBackend
    const browser = new Browser(cdp)
    const button = {
      ref: 'e1',
      role: 'button',
      name: 'Submit',
      states: [],
      backendNodeId: 10,
      cursorPointer: false,
    }
    spyOn(browser, 'newPage').mockResolvedValue(7)
    const closePage = spyOn(browser, 'closePage').mockImplementation(
      async () => {},
    )
    spyOn(browser.session, 'observe').mockReturnValue({
      snapshot: async () => ({
        text: '- button "Submit" [ref=e1]',
        elements: [button],
        refs: {} as never,
        url: 'https://example.com/',
      }),
    } as never)

    await expect(
      browser.extractInteractiveElements('https://example.com'),
    ).resolves.toEqual({
      url: 'https://example.com/',
      elements: [button],
    })
    expect(closePage).toHaveBeenCalledWith(7)
  })

  it('closes the temporary page when extraction fails', async () => {
    const cdp = {
      Target: { on: () => () => {} },
      isConnected: () => true,
      connectionEpoch: () => 1,
    } as unknown as CdpBackend
    const browser = new Browser(cdp)
    spyOn(browser, 'newPage').mockResolvedValue(7)
    const closePage = spyOn(browser, 'closePage').mockImplementation(
      async () => {},
    )
    spyOn(browser.session, 'observe').mockReturnValue({
      snapshot: async () => {
        throw new Error('AX tree failed')
      },
    } as never)

    await expect(
      browser.extractInteractiveElements('https://example.com'),
    ).rejects.toThrow('AX tree failed')
    expect(closePage).toHaveBeenCalledWith(7)
  })

  it('rejects non-web URLs before opening a page', async () => {
    const cdp = {
      Target: { on: () => () => {} },
      isConnected: () => true,
      connectionEpoch: () => 1,
    } as unknown as CdpBackend
    const browser = new Browser(cdp)
    const newPage = spyOn(browser, 'newPage')

    await expect(
      browser.extractInteractiveElements('file:///etc/passwd'),
    ).rejects.toThrow('URL must use http or https')
    expect(newPage).not.toHaveBeenCalled()
  })
})
