import { beforeEach, describe, expect, it, vi } from 'vitest'

vi.mock('./api', () => ({
  apiClient: {
    get: vi.fn(),
    put: vi.fn(),
    clearCacheEntry: vi.fn(),
  },
}))

import { apiClient } from './api'
import { getLiveViewStatus, setLiveViewPublic } from './public-view'

const mockedGet = apiClient.get as ReturnType<typeof vi.fn>
const mockedPut = apiClient.put as ReturnType<typeof vi.fn>

describe('live view visibility', () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })

  it('reading the status never publishes a private tournament', async () => {
    mockedGet.mockResolvedValue({ id: 29, name: 'ZZ QA Test', is_public: false })

    const status = await getLiveViewStatus('29')

    expect(status).toEqual({ path: '/view/zz-qa-test', isPublic: false, tournamentName: 'ZZ QA Test' })
    expect(mockedPut).not.toHaveBeenCalled()
  })

  it('setLiveViewPublic sends the chosen visibility', async () => {
    mockedGet.mockResolvedValue({ id: 29, name: 'ZZ QA Test', is_public: true, squad_times: {} })
    mockedPut.mockResolvedValue({ id: 29, name: 'ZZ QA Test', is_public: false })

    const status = await setLiveViewPublic('29', false)

    expect(mockedPut).toHaveBeenCalledWith('/api/v1/tournaments/29', expect.objectContaining({ is_public: false }))
    expect(status.isPublic).toBe(false)
  })
})
