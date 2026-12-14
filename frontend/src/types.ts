export type Move = { louver: string; opening_deg: number }
export type FusionDecision = {
 policy: string; integrated_mode: string; person_count: number; occupied_sectors: string[]; active_sectors: string[];
 reason: string; allocation_error: string | null; next_allocation_in_s: number; allocation_interval_s: number;
 min_airflow_s: number; wait_scale_s: number; sector_scores: Record<string, number>; sector_oldest_wait_s: Record<string, number>;
 thermal_sync?: {status: string; skew_s: number | null; error: string | null};
 targets: {track_id: number; state: string; observed_sector: string | null; selected_sector: string | null;
  temperature_c: number | null; temperature_status: string; wait_s: number; allocation_wait_s: number;
  normalized_temperature: number | null; priority_score: number | null; receiving_airflow: boolean}[];
}
export type Command = { mode: string; louver_deg: number[]; target_louver: string | null; [key: string]: unknown }
export type LogRow = { id: number; recorded_at: string; moves: Move[]; status: string; dry_run: boolean; writes_performed: number; source_mode: string; channel_results?: {louver: string; status: string; dry_run: boolean}[]; event?: unknown; adapter?: unknown }
export type ControllerState = {
 control_mode: 'manual' | 'auto'; dry_run: boolean; hardware_enabled: boolean; output_backend: string;
 louver_outputs?: Record<string, {output_mode: string; calibration_ready: boolean; status: string; bcm_pin: number | null; last_result: {status: string; opening_deg: number; dry_run: boolean} | null}>;
 available_louvers: string[]; target: Move | null; lease_remaining_s: number; phase: string;
 batch_interval_s: number; next_batch_in_s: number; active_moves: Move[]; settled_estimate_deg: (number | null)[];
 requested_command: Command | null; last_batch: {moves: Move[]; [key: string]: unknown} | null;
 adapter: { status: string; writes_performed: number; [key: string]: unknown } | null;
 limits: Record<string, [number, number]>; error: string | null; angle_deadband_deg: number;
 recent_transmissions: LogRow[]; transmission_count: number;
 vision?: { status: string; error: string | null; stale: boolean; frame_age_s: number | null;
   preview_stale?: boolean; preview_age_s?: number | null; preview_stale_after_s?: number;
   processing_fps: number; processed_frames: number; computed_command: Command | null;
   privacy?: { preview: 'pixelate' | 'schematic' | 'off' | 'full'; sensor: 'rgb' | 'thermal'; frames_written_to_disk: boolean };
   decision: { selected_sector: string | null; observed_sector: string | null; status: string; reason: string; candidate_count: number; [key: string]: unknown } | null }
}
