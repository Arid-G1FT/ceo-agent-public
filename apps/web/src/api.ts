export type Project = {
  project_id: string;
  title: string;
  goal: string;
  constraints?: string[];
  expected_deliverables?: string[];
  metadata?: { execution_mode?: string; draft_registration?: string; workflow_contact?: string; engineering?: object };
  status: string;
  created_at?: string;
  updated_at?: string;
};

export type Task = {
  task_id: string;
  project_id: string;
  node_id?: string;
  title: string;
  description?: string;
  status: string;
  dependencies?: string[];
  attempt_ids?: string[];
  latest_delivery?: Pick<Attempt, 'attempt_id' | 'status' | 'artifact_ids'>;
  workflow_contact?: string;
  attempts?: Attempt[];
  created_at?: string;
  updated_at?: string;
};

export type Attempt = {
  attempt_id: string;
  task_id: string;
  execution_round_seq: number;
  status: string;
  provider?: string;
  model?: string;
  session_id?: string | null;
  receipt_id?: string | null;
  receipt_status?: string;
  receipt_repair_round?: number;
  validation_errors?: string[];
  artifact_ids?: string[];
  evidence_ids?: string[];
  review_id?: string | null;
  suspension_id?: string | null;
  lease_expires_at?: string | null;
  created_at?: string;
  updated_at?: string;
};

export type Decision = {
  decision_id: string;
  project_id: string;
  attempt_id?: string | null;
  decision_type: string;
  status: string;
  requested_action: Record<string, unknown>;
  approved_action?: Record<string, unknown> | null;
  created_at?: string;
  resolved_at?: string | null;
  reason?: string;
  options?: unknown[];
  consequences?: unknown;
  evidence_refs?: string[];
  expires_at?: string | null;
};

export type Artifact = {
  artifact_id: string;
  project_id?: string;
  logical_artifact_id?: string;
  supersedes?: string;
  attempt_id: string;
  name: string;
  version: string;
  sha256: string;
  content_type: string;
  access_scope: string;
  storage_path?: string;
  created_at?: string;
  evidence_ids?: string[];
  review_status?: string;
  review_conclusion?: 'PASSED' | 'UNVERIFIED';
  reviewer_type?: string;
};

export type EventRecord = {
  event_id: string;
  project_id: string;
  event_type: string;
  payload: Record<string, unknown>;
  created_at: string;
  sequence?: number;
  cursor?: string | number;
  latest_cursor?: number;
};

export type ProviderStatus = {
  provider?: string;
  model?: string;
  mode?: string;
  capabilities?: Record<string, boolean | string>;
  real_requests?: number;
  max_real_requests?: number;
  total_tokens?: number;
  max_total_tokens?: number;
};

export class ApiError extends Error {
  constructor(public status: number, message: string) {
    super(message);
    this.name = 'ApiError';
  }
}

export async function readJson(response: Response) {
  const mime = response.headers.get('content-type')?.split(';')[0].trim().toLowerCase();
  const body = await response.text();
  if (!body.trim()) throw new ApiError(response.status, `本地 API 返回空响应（HTTP ${response.status}），请检查服务端口。`);
  if (mime === 'text/html' || body.trimStart().startsWith('<')) {
    throw new ApiError(response.status, '本地 API 返回 HTML 页面，请检查工作台代理与 Kernel 端口。');
  }
  if (mime !== 'application/json' && !mime?.endsWith('+json')) {
    throw new ApiError(response.status, `本地 API 响应类型异常（HTTP ${response.status}）。`);
  }
  try { return JSON.parse(body); }
  catch { throw new ApiError(response.status, '本地 API 返回的 JSON 格式错误。'); }
}

export async function api<T>(path: string, init?: RequestInit): Promise<T> {
  const deviceToken = init?.credentials === 'omit' || typeof sessionStorage === 'undefined'
    ? null : sessionStorage.getItem('ceo-agent-device-token');
  const response = await fetch(path, {
    ...init,
    headers: { Accept: 'application/json', 'Content-Type': 'application/json', ...(deviceToken ? { 'X-Device-Token': deviceToken } : {}), ...init?.headers },
  });
  if (response.status === 204) return undefined as T;
  const data = await readJson(response);
  if (!response.ok) throw new ApiError(response.status,
    typeof data?.detail === 'string' ? data.detail : data?.detail?.message || `请求失败（${response.status}）`);
  return data as T;
}

export function asList<T>(value: T[] | { items?: T[] } | null | undefined): T[] {
  if (Array.isArray(value)) return value;
  return value?.items || [];
}

export function errorMessage(error: unknown): string {
  if (error instanceof ApiError) {
    if (error.status === 401 || error.status === 403) return `当前身份无权执行此操作。${error.message}`;
    if (error.status === 409) return `状态已变化，未重复执行。请刷新后核对。${error.message}`;
    return error.message;
  }
  return error instanceof Error ? error.message : '无法连接本地服务，请检查服务是否已启动。';
}
