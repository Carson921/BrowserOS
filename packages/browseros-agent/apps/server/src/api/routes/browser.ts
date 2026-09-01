/**
 * @license
 * Copyright 2025 BrowserOS
 * SPDX-License-Identifier: AGPL-3.0-or-later
 */

import type { Browser } from '@browseros/browser-core/browser'
import { zValidator } from '@hono/zod-validator'
import { Hono } from 'hono'
import { z } from 'zod'

const InteractiveElementsRequestSchema = z
  .object({
    url: z
      .string()
      .url()
      .refine(
        (value) => ['http:', 'https:'].includes(new URL(value).protocol),
        { message: 'URL must use http or https' },
      ),
  })
  .strict()

interface BrowserRouteDeps {
  browser: Browser
}

/** Direct browser APIs for callers that do not use the MCP tool surface. */
export function createBrowserRoutes({ browser }: BrowserRouteDeps) {
  return new Hono().post(
    '/interactive-elements',
    zValidator('json', InteractiveElementsRequestSchema),
    async (c) => {
      const { url } = c.req.valid('json')
      return c.json(await browser.extractInteractiveElements(url))
    },
  )
}
