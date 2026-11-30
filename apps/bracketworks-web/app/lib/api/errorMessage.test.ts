import { describe, expect, it } from 'vitest'

import { errorMessageFromBody } from './client'

describe('errorMessageFromBody', () => {
  it('reads plain, structured, and validation-list details', () => {
    expect(errorMessageFromBody({ detail: 'Scores are locked.' })).toBe('Scores are locked.')
    expect(errorMessageFromBody({ detail: { message: 'Tournament is not ready to finalize: 1 missing average', warnings: [] } }))
      .toBe('Tournament is not ready to finalize: 1 missing average')
    expect(errorMessageFromBody({ detail: [{ msg: 'Field required' }, { msg: 'Value must be positive' }] }))
      .toBe('Field required; Value must be positive')
    expect(errorMessageFromBody({ message: 'Fallback' })).toBe('Fallback')
    expect(errorMessageFromBody({ detail: { foo: 1 } })).toBeNull()
    expect(errorMessageFromBody(null)).toBeNull()
  })
})
