interface PitAttempt {
  attempt_id: string;
  status: string;
  review_status: string | null;
  review_id?: string | null;
  reviewer_type?: string | null;
  approved?: boolean;
  created_at?: string | null;
  evidence_ids: string[];
  artifact_ids: string[];
}

export interface PitTask {
  task_id: string;
  title: string;
  status: string;
  owner: string | null;
  accepted?: boolean;
  acceptance_criteria?: string[];
  created_at?: string | null;
  updated_at?: string | null;
  dependencies: string[];
  attempts: PitAttempt[];
  wait_reason: string | null;
}

export interface PitProgress { accepted: number; total: number; percent: number | null }
export interface PitEvent {
  cursor: number;
  event_id: string;
  event_type: string;
  created_at: string;
  task_id?: string | null;
  attempt_id?: string | null;
}

export { eventName, reviewerLabel, taskState } from '../recordLabels';
