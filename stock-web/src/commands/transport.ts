// AI_GENERATE_START------

import request from '../utils/request';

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

interface ApiResponse<T> {
  success: boolean;
  message: string;
  data: T | null;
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

const unwrap = <T,>(value: ApiResponse<T>): T => {
  if (!value.success || value.data === null) throw new Error(value.message || '操作未成功');
  return value.data;
};

export const webCommandTransport: CommandTransport = {
  cacheKey: 'stock-command-pending.web',
  catalog: async () => unwrap(await request.get<unknown, ApiResponse<CommandCatalog>>('/command/catalog')),
  submit: async (value) => unwrap(await request.post<unknown, ApiResponse<CommandRun>>('/command/submit', value)),
  runs: async () => unwrap(await request.get<unknown, ApiResponse<{ runs: CommandRun[] }>>('/commandRun/list', { params: { limit: 50 } })),
  run: async (id) => unwrap(await request.get<unknown, ApiResponse<CommandRun>>(`/commandRun/${encodeURIComponent(id)}`)),
  logs: async (id) => unwrap(await request.get<unknown, ApiResponse<{ lines: string[] }>>(`/commandRun/${encodeURIComponent(id)}/logs`)),
  byRequestId: async (id) => unwrap(await request.get<unknown, ApiResponse<CommandRun>>(`/commandRun/byRequestId/${encodeURIComponent(id)}`)),
  upload: async (file) => {
    const body = new FormData();
    body.append('file', file);
    return unwrap(await request.post<unknown, ApiResponse<{ packageId: string; modelId?: string }>>('/modelPackage/upload', body));
  },
};

export const DEFAULT_RESEARCH_DIR = 'D:\\stock-trading';

export interface LocalCoreSettings {
  projectDir: string;
}

export interface PythonInterpreter {
  pythonVersion: string;
  pythonExecutable: string;
  compatible: boolean;
  ready: boolean;
  missing: string[];
}

export interface CoreEnvironment {
  available: boolean;
  ready: boolean;
  requiredPython: string;
  interpreters: PythonInterpreter[];
  pythonVersion: string | null;
  pythonExecutable: string | null;
  missing: string[];
  message: string;
}

export interface CoreActivity {
  kind: 'environment' | 'dependencies' | 'scan';
  status: 'RUNNING' | 'SUCCEEDED' | 'FAILED';
  label: string;
  completed?: number | null;
  total?: number | null;
}

interface NativeChannel<T> {
  onmessage: (value: T) => void;
}

interface NativeWindow extends Window {
  __TAURI_INTERNALS__?: { invoke: <T>(command: string, args: Record<string, unknown>) => Promise<T> };
  __TAURI__?: { core: { Channel: new <T>() => NativeChannel<T> } };
}

export const createLocalCoreChannel = <T,>(handler: (value: T) => void): NativeChannel<T> => {
  const Channel = (window as NativeWindow).__TAURI__?.core.Channel;
  if (!Channel) throw new Error('请在 Windows 桌面应用中使用文件发现');
  const channel = new Channel<T>();
  channel.onmessage = handler;
  return channel;
};

export const invokeLocalCore = <T,>(settings: LocalCoreSettings, command: string, parameters: Record<string, unknown> = {}): Promise<T> => {
  const bridge = (window as NativeWindow).__TAURI_INTERNALS__;
  if (!bridge) return Promise.reject(new Error('请在 Windows 桌面应用中连接本地 Python，浏览器不执行本机命令'));
  return bridge.invoke<T>(command, { ...settings, ...parameters });
};

export const localCommandTransport = (settings: LocalCoreSettings): CommandTransport => {
  const invoke = <T,>(command: string, parameters: Record<string, unknown> = {}) => invokeLocalCore<T>(settings, command, parameters);
  return {
    cacheKey: `stock-command-pending.local.${settings.projectDir}`,
    catalog: () => invoke<CommandCatalog>('core_catalog'),
    submit: (value) => invoke<CommandRun>('core_submit', { request: value }),
    runs: () => invoke<{ runs: CommandRun[] }>('core_runs'),
    run: (runId) => invoke<CommandRun>('core_run', { runId }),
    logs: (runId) => invoke<{ lines: string[] }>('core_logs', { runId }),
  };
};

export const commandError = (error: unknown): string => {
  const value = error as { response?: { data?: { message?: string }; status?: number }; message?: string } | null;
  return value?.response?.data?.message || value?.message || (typeof error === 'string' ? error : '请求失败，请检查服务和任务记录');
};

export const isRunning = (status: RunStatus) => status === 'PENDING' || status === 'RUNNING';

// AI_GENERATE_END------
