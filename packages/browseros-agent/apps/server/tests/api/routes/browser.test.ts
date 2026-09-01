/**
 * @license
 * Copyright 2025 BrowserOS
 */

import { describe, expect, it, mock } from 'bun:test'
import { createBrowserRoutes } from '../../../src/api/routes/browser'

describe('createBrowserRoutes', () => {
  it('extracts interactive elements for a valid URL', async () => {
    const extractInteractiveElements = mock(async () => ({
      url: 'https://example.com/',
      elements: [
        {
          ref: 'e1',
          role: 'button',
          name: 'Submit',
          states: [],
          backendNodeId: 10,
          cursorPointer: false,
        },
      ],
    }))
    const route = createBrowserRoutes({
      browser: { extractInteractiveElements } as never,
    })

    const response = await route.request('/interactive-elements', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ url: 'https://example.com' }),
    })

    expect(response.status).toBe(200)
    await expect(response.json()).resolves.toEqual({
      url: 'https://example.com/',
      elements: [
        {
          ref: 'e1',
          role: 'button',
          name: 'Submit',
          states: [],
          backendNodeId: 10,
          cursorPointer: false,
        },
      ],
    })
    expect(extractInteractiveElements).toHaveBeenCalledWith(
      'https://example.com',
    )
  })

  it('rejects an invalid URL', async () => {
    const extractInteractiveElements = mock(async () => ({
      url: '',
      elements: [],
    }))
    const route = createBrowserRoutes({
      browser: { extractInteractiveElements } as never,
    })

    const response = await route.request('/interactive-elements', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ url: 'not-a-url' }),
    })

    expect(response.status).toBe(400)
    expect(extractInteractiveElements).not.toHaveBeenCalled()
  })

  it('rejects non-web URL schemes', async () => {
    const extractInteractiveElements = mock(async () => ({
      url: '',
      elements: [],
    }))
    const route = createBrowserRoutes({
      browser: { extractInteractiveElements } as never,
    })

    const response = await route.request('/interactive-elements', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ url: 'file:///etc/passwd' }),
    })

    expect(response.status).toBe(400)
    expect(extractInteractiveElements).not.toHaveBeenCalled()
  })
})
