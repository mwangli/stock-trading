export type ParameterValue = string | number | boolean;
export type RunStatus = 'PENDING' | 'RUNNING' | 'SUCCEEDED' | 'PARTIAL' | 'FAILED' | 'INTERRUPTED';

export interface CommandParameter {
  name: string;
  label: string;
  type: 'string' | 'date' | 'boolean' | 'integer';
  required?: boolean;
  default?: ParameterValue;
  options?: Array<string | number | { label: string; value: string | number }>;
}

export interface CommandDefinition {
  action: string;
  label: string;
  parameters: CommandParameter[];
}

export interface CommandCatalog {
  environment: string;
  commands: CommandDefinition[];
}

export interface CommandRequest {
  requestId: string;
  action: string;
  parameters: Record<string, ParameterValue>;
}

export interface CommandRun {
  runId: string;
  requestId: string;
  action: string;
  parameters: Record<string, ParameterValue>;
  status: RunStatus;
  createdAt: string;
  startedAt?: string | null;
  finishedAt?: string | null;
  result?: unknown;
  error?: string | null;
  source?: string;
  requestedBy?: string;
}

export interface CommandTransport {
  cacheKey: string;
  catalog: () => Promise<CommandCatalog>;
  submit: (value: CommandRequest) => Promise<CommandRun>;
  runs: () => Promise<{ runs: CommandRun[] }>;
  run: (runId: string) => Promise<CommandRun>;
  logs: (runId: string) => Promise<{ lines: string[] }>;
  byRequestId?: (requestId: string) => Promise<CommandRun>;
  upload?: (file: File) => Promise<{ packageId: string; modelId?: string }>;
}

export const commandError = (error: unknown): string => {
  const value = error as { response?: { data?: { message?: string }; status?: number }; message?: string } | null;
  return value?.response?.data?.message || value?.message || (typeof error === 'string' ? error : '请求失败，请检查服务和任务记录');
};

export const isRunning = (status: RunStatus) => status === 'PENDING' || status === 'RUNNING';
