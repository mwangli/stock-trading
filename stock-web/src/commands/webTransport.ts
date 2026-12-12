import request from '../utils/request';
import type { CommandCatalog, CommandRun, CommandTransport } from './contracts';

interface ApiResponse<T> {
  success: boolean;
  message: string;
  data: T | null;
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
