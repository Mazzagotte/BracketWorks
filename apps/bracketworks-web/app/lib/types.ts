// Central type definitions for the application

import type { SquadContract, TournamentContract } from '@bracketworks/types';

// Tournament related types
export type Tournament = TournamentContract;

export interface TournamentWorkflowStatus {
  status_squad_id: number | null;
  has_generated_brackets: boolean;
  has_payout_summary: boolean;
  payouts_finalized: boolean;
  scores_locked: boolean;
  lifecycle_status?: 'setup' | 'ready' | 'in_progress' | 'scores_complete' | 'payout_review' | 'finalized' | 'archived';
  read_only?: boolean;
}

export interface TournamentBootstrapResponse {
  tournament: Tournament | null;
  squads: Squad[];
  selected_squad: { squad_id: number } | null;
  bracket_settings: Partial<BracketSettings> | null;
}

export interface DashboardTournamentBootstrapResponse extends TournamentBootstrapResponse {
  workflow_status: TournamentWorkflowStatus | null;
}

export interface TournamentActivityEntry {
  id: number;
  tournament_id: number;
  event_type: string;
  user_id: number | null;
  user_display_name: string;
  summary: string;
  before_values: Record<string, unknown> | null;
  after_values: Record<string, unknown> | null;
  reason: string | null;
  entity_type: string | null;
  entity_id: string | null;
  created_at: string;
}

export type Squad = SquadContract;

// Player related types
export interface Player {
  id: number;
  usbcNumber?: string;
  usbc?: string;           // runtime alias for usbcNumber
  firstName: string;
  lastName: string;
  fullName?: string;
  average: number;
  handicapPins?: number;   // optional; use handicap when reading
  handicap?: number;       // runtime alias for handicapPins
  scratch?: number;        // entry count for scratch program
  handicapEntryCount?: number;
  scratchEntryCount?: number;
  lane?: string | number | null;
  division?: string;
  totalCost?: number;
  amountPaid?: number;
  /** Side pots entered (dashboard summary). */
  sidePotCount?: number;
  /** Brackets plus side pots, from the server (dashboard summary). */
  totalDue?: number;
  programEntryCounts?: Record<string, number>;
  squad?: Squad;
  player_id?: number;
  scores?: {
    game1_scratch?: number;
    game1_with_handicap?: number;
    game2_scratch?: number;
    game2_with_handicap?: number;
    game3_scratch?: number;
    game3_with_handicap?: number;
  };
}

// Bracket related types
export interface Match {
  seedA?: number;
  seedB?: number;
  playerA?: string;
  playerB?: string;
  playerA_id?: number | null;
  playerB_id?: number | null;
  qualifying_score_a?: number;
  qualifying_score_b?: number;
  scoreA?: number;
  scoreB?: number;
  match_score_a?: number; // Legacy field
  match_score_b?: number; // Legacy field
  winner?: 'A' | 'B' | null;
  status?: 'pending' | 'in_progress' | 'completed' | 'tied' | 'both_advance' | 'next_up';
  matchStatus?: 'pending' | 'in_progress' | 'completed' | 'tied' | 'both_advance' | 'next_up';
  both_advance?: boolean;
  split_pot?: boolean;
  eliminated_player?: 'A' | 'B' | null;
  elimination_notes?: string | null;
}

export interface BracketRound {
  name: string;
  matches: Match[];
}

export interface BracketData {
  id?: number;
  name?: string;
  title?: string;
  players?: Player[];
  type?: string;
  rounds?: BracketRound[];
}

export interface BracketProgramDefinition {
  key: string;
  name: string;
  division?: string;
  scoring_mode: string;
  entry_fee?: number | null;
  enabled?: boolean;
  allow_byes?: boolean;
  display_order?: number | null;
}

export interface BracketGroup {
  key: string;
  name: string;
  scoring_mode?: string;
  division?: string;
  brackets: BracketData[];
  entries_count?: number;
  placed_entries?: number;
  refund_entries?: number;
}

export interface MultipleBracketsData {
  scratch_brackets?: BracketData[];
  handicap_brackets?: BracketData[];
}

export interface BracketResponse {
  scratch_brackets?: BracketData[];
  handicap_brackets?: BracketData[];
  bracket_groups?: BracketGroup[];
  multiple_brackets?: MultipleBracketsData;
}

export interface SidePot {
  key: string;
  name: string;
  enabled: boolean;
}

export interface SidePotsSettings {
  tournament_id: number;
  entry_fee: number;
  prize_amount: number;
  pots: SidePot[];
}

export interface BracketSettings {
  id?: number;
  tournament_id: number;
  scratch_brackets?: BracketData[];
  handicap_brackets?: BracketData[];
  bracket_programs?: BracketProgramDefinition[];
  side_pots_settings?: SidePotsSettings;
  bracket_size: number;
  default_entry_fee: number;
  first_place_amount: number;
  second_place_amount: number;
  house_fee_amount: number;
  handicap_percentage: number;
  handicap_base: number;
  allow_byes?: boolean;
}

// Score related types
export interface PendingScoreSave {
  /** One game per save; a blank game is null. */
  data: {
    player_id: number;
    tournament_id: number;
    squad_id: number;
    game1_scratch?: number | null;
    game2_scratch?: number | null;
    game3_scratch?: number | null;
    correction_reason?: string;
    zero_confirmed?: boolean;
  };
}

export interface ScoreData {
  id: number;
  player_id: number;
  squad_id: number;
  score?: number;
  game_number?: number;
  game1_scratch?: number;
  game1_with_handicap?: number;
  game2_scratch?: number;
  game2_with_handicap?: number;
  game3_scratch?: number;
  game3_with_handicap?: number;
}

// Winner related types
export interface WinnerData {
  id: number;
  player_id: number;
  bracket_id: number;
  position: number | string;
  payout: number;
  bracket_name?: string;
  bracket_type?: string;
  payout_amount?: number;
  place?: number;
}

// UI related types
export type SavingStatus = 'idle' | 'saving' | 'success' | 'error';

export interface ApiResponse<T> {
  data: T;
  message?: string;
  error?: string;
}

// Form related types
export interface TournamentForm {
  name: string;
  location?: string;
  start_date?: string;
  end_date?: string;
  squad_times: Record<string, string[]>;
  user_id?: number;
}

export interface ToastMessage {
  message: string;
  type?: 'success' | 'error' | 'info' | 'warning';
  duration?: number;
}

// Performance monitoring types
export interface PerformanceMetrics {
  [key: string]: number | string | boolean;
}

// Error types
export interface ErrorDetails {
  [key: string]: unknown;
}
export interface ChangelogEntry {
  date: string;
  version: string;
  changes: string[];
  title?: string | null;
  summary?: string | null;
  sections?: ChangelogSection[] | null;
  tags?: ChangelogTag[] | null;
}

export interface ChangelogSection {
  heading: string;
  items: string[];
}

export type ChangelogTag = "New" | "Improved" | "Fixed" | "Security" | "Admin" | "Reliability";
