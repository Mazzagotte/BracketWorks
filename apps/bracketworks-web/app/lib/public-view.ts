import { apiClient } from './api'
import { Tournament } from './types'

export function slugifyTournamentName(name: string): string {
  return name
    .normalize('NFKD')
    .replace(/[\u0300-\u036f]/g, '')
    .toLowerCase()
    .trim()
    .replace(/[^a-z0-9]+/g, '-')
    .replace(/^-+|-+$/g, '')
}

export interface LiveViewStatus {
  /** Path of the public Live View page, e.g. /view/spring-classic */
  path: string
  isPublic: boolean
  tournamentName: string
}

function liveViewPath(tournament: Tournament, tournamentId: string): string {
  const slug = slugifyTournamentName(tournament.name || '')
  return `/view/${encodeURIComponent(slug || tournamentId)}`
}

/** Reads whether the Live View is public. Never changes it. */
export async function getLiveViewStatus(tournamentId: string): Promise<LiveViewStatus> {
  const tournament = await apiClient.get<Tournament>(`/api/v1/tournaments/${encodeURIComponent(tournamentId)}`, false)
  return {
    path: liveViewPath(tournament, tournamentId),
    isPublic: Boolean(tournament.is_public),
    tournamentName: tournament.name || '',
  }
}

/**
 * Makes the Live View public or private. Only call this after the organizer chose it
 * (the publish warning, or the switch in Tournament settings).
 */
export async function setLiveViewPublic(tournamentId: string, isPublic: boolean): Promise<LiveViewStatus> {
  const encodedId = encodeURIComponent(tournamentId)
  const current = await apiClient.get<Tournament>(`/api/v1/tournaments/${encodedId}`, false)
  const tournament = await apiClient.put<Tournament>(`/api/v1/tournaments/${encodedId}`, {
    name: current.name,
    location: current.location ?? null,
    start_date: current.start_date ?? null,
    end_date: current.end_date ?? null,
    squad_times: current.squad_times ?? {},
    is_public: isPublic,
  })
  apiClient.clearCacheEntry(`/api/v1/tournaments/${encodedId}`)
  return {
    path: liveViewPath(tournament, tournamentId),
    isPublic: Boolean(tournament.is_public),
    tournamentName: tournament.name || '',
  }
}
