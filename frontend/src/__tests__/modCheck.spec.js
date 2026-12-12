import { describe, expect, it } from 'vitest'
import { asFailure, holdText, missingText, testBootSummary } from '../modCheck'
import { failureHeadline } from '../modFailures'

describe('testBootSummary', () => {
  it('says how a passed test went', () => {
    expect(testBootSummary({ result: 'passed', seconds: 25, mod_count: 1, build: '123' }))
      .toBe('Came online in 25 s with 1 mod as they are on disk (game build 123).')
  })
  it('explains a test that could not run', () => {
    expect(testBootSummary({ result: 'not_ready', missing: [{}, {}] })).toMatch(/^Not tested: 2 mods are not/)
    expect(testBootSummary({ result: 'error', error: 'Docker is not reachable' })).toBe('Docker is not reachable')
    expect(testBootSummary(null)).toBe('')
  })
})

describe('asFailure', () => {
  it('feeds a failed test boot to the red box', () => {
    const f = asFailure({ result: 'failed', mods: [{ modId: 'A', name: 'Admin', reason: 'dependency', needs: [] }], fatal: ['x'] })
    expect(f.failed).toBe(true)
    expect(failureHeadline(f, 'The test boot')).toBe('The test boot failed: Admin could not be loaded.')
    expect(asFailure({ result: 'passed' })).toBeNull()
  })
})

describe('texts', () => {
  it('names held and missing mods', () => {
    expect(holdText({ name: 'WCS', version: '8.4.0', bad: '9.0.2' }))
      .toBe('WCS: kept at 8.4.0, because 9.0.2 stopped the server')
    expect(missingText({ name: 'A', version: '1.0.3', on_disk: '1.0.5' })).toBe('A: 1.0.3 wanted, 1.0.5 on disk')
    expect(missingText({ name: 'B', dependency: true })).toBe('B: needed by a mod, not downloaded')
  })
})

describe('a hanging test server', () => {
  it('says it hangs', () => {
    expect(testBootSummary({ result: 'stalled' })).toMatch(/^The test server stopped writing its log/)
  })
})

describe('a mod the Workshop will not give', () => {
  it('says so', async () => {
    const { failureReason } = await import('../modFailures')
    expect(failureReason({ reason: 'unavailable', message: 'Addon is not supported on any platform!', needs: [] }))
      .toBe('The Workshop will not hand it out (Addon is not supported on any platform!). Pick a release that exists, or remove it from the template.')
  })
})
