import { afterEach, describe, expect, it, vi } from 'vitest'

import { api } from '../api'
import {
  HOSTER_KEY_HEADER, _resetHosterKey, hosterKeyHeaders, hosterKeyRequired,
} from '../hosterKey'

const ok = (body) => ({ ok: true, status: 200, json: async () => body })

describe('hoster key', () => {
  afterEach(() => {
    vi.unstubAllGlobals()
    _resetHosterKey()
  })

  it('is asked for only when the server says HOSTER_KEY is set', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(ok({ hoster_key_required: true })))
    expect(await hosterKeyRequired()).toBe(true)
    _resetHosterKey()
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(ok({ name: 'x' })))
    expect(await hosterKeyRequired()).toBe(false)
  })

  it('asks the server once per page, and again after a failed ask', async () => {
    const fetchMock = vi.fn().mockRejectedValueOnce(new Error('offline'))
      .mockResolvedValue(ok({ hoster_key_required: true }))
    vi.stubGlobal('fetch', fetchMock)
    expect(await hosterKeyRequired()).toBe(false)
    expect(await hosterKeyRequired()).toBe(true)
    expect(await hosterKeyRequired()).toBe(true)
    expect(fetchMock).toHaveBeenCalledTimes(2)
  })

  it('rides along in its header only when typed', async () => {
    const fetchMock = vi.fn().mockResolvedValue({ ok: true, status: 204 })
    vi.stubGlobal('fetch', fetchMock)
    await api('/api/instances/1', { method: 'DELETE', headers: hosterKeyHeaders('s3cret') })
    await api('/api/instances/1', { method: 'DELETE', headers: hosterKeyHeaders('') })
    const [first, second] = fetchMock.mock.calls.map(([, init]) => init.headers)
    expect(first[HOSTER_KEY_HEADER]).toBe('s3cret')
    expect(first['X-Client-Id']).toBeTruthy()
    expect(HOSTER_KEY_HEADER in second).toBe(false)
  })
})
