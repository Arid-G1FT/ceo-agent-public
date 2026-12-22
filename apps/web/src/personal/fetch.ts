import { readJson } from '../api';

export class PersonalApiError extends Error {
  status: number;
  detail: Record<string, unknown>;
  constructor(status: number, detail: Record<string, unknown>) {
    super(typeof detail.message === 'string' ? detail.message : `请求失败 (${status})`);
    this.status = status;
    this.detail = detail;
  }
}

export async function personalFetch<T>(path: string, method = 'GET', body?: unknown): Promise<T> {
  const response = await fetch(`/api/v2/coordinator${path}`, {
    method,
    headers: { Accept: 'application/json', 'Content-Type': 'application/json', 'X-Workbench-View': 'read' },
    ...(body === undefined ? {} : { body: JSON.stringify(body) }),
  });
  const data = await readJson(response);
  if (!data || typeof data !== 'object' || Array.isArray(data)) throw new Error('协调器响应结构异常，请核对本地服务。');
  if (!response.ok) throw new PersonalApiError(response.status, typeof data.detail === 'object' ? data.detail : { message: String(data.detail ?? '连接失败') });
  return data as T;
}
