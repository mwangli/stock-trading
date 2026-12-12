import { Channel, invoke, isTauri } from '@tauri-apps/api/core';
import type { CommandCatalog, CommandRequest, CommandRun, CommandTransport } from '../commands/contracts';
import type { ParquetDiscoveryEvent, ParquetDiscoverySummary, ParquetFileMetadata, ParquetIndexStatus, ParquetInventory, ParquetPreviewData, ResearchSnapshot } from './types';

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

const invokeCore = <T,>(settings: LocalCoreSettings, command: string, parameters: Record<string, unknown> = {}): Promise<T> => {
  if (!isTauri()) return Promise.reject(new Error('请在 Windows 桌面应用中连接本地 Python，浏览器不执行本机命令'));
  return invoke<T>(command, { ...settings, ...parameters });
};

const createChannel = <T,>(handler: (value: T) => void): Channel<T> => {
  if (!isTauri()) throw new Error('请在 Windows 桌面应用中使用文件发现');
  return new Channel(handler);
};

export const localResearchBridge = {
  environment: (settings: LocalCoreSettings, refresh = false) => invokeCore<CoreEnvironment>(settings, 'core_environment', { refresh }),
  catalog: (settings: LocalCoreSettings) => invokeCore<CommandCatalog>(settings, 'core_catalog'),
  snapshot: (settings: LocalCoreSettings) => invokeCore<ResearchSnapshot>(settings, 'core_research_snapshot'),
  submit: (settings: LocalCoreSettings, request: CommandRequest) => invokeCore<CommandRun>(settings, 'core_submit', { request }),
  runs: (settings: LocalCoreSettings) => invokeCore<{ runs: CommandRun[] }>(settings, 'core_runs'),
  run: (settings: LocalCoreSettings, runId: string) => invokeCore<CommandRun>(settings, 'core_run', { runId }),
  logs: (settings: LocalCoreSettings, runId: string) => invokeCore<{ lines: string[] }>(settings, 'core_logs', { runId }),
  byRequestId: (settings: LocalCoreSettings, requestId: string) => invokeCore<CommandRun | null>(settings, 'core_by_request', { requestId }),
  progress: (settings: LocalCoreSettings) => invokeCore<CoreActivity[]>(settings, 'core_progress'),
  parquetIndexStatus: (settings: LocalCoreSettings) => invokeCore<ParquetIndexStatus>(settings, 'core_parquet_index_status'),
  parquetIndexDirectory: (settings: LocalCoreSettings, directory: string) => invokeCore<ParquetInventory>(settings, 'core_parquet_index_directory', { directory }),
  buildParquetIndex: (settings: LocalCoreSettings) => invokeCore<ParquetIndexStatus>(settings, 'core_build_parquet_index'),
  listDirectory: (settings: LocalCoreSettings, directory: string) => invokeCore<ParquetInventory>(settings, 'core_list_directory', { directory }),
  cancelParquetScan: (settings: LocalCoreSettings) => invokeCore<void>(settings, 'core_cancel_parquet_scan'),
  scanParquet: (settings: LocalCoreSettings, directory: string, onBatch: (event: ParquetDiscoveryEvent) => void) => {
    const channel = createChannel(onBatch);
    return invokeCore<ParquetDiscoverySummary>(settings, 'core_scan_parquet', { directory, onBatch: channel });
  },
  parquetMetadata: (settings: LocalCoreSettings, paths: string[], verifyFrequency: boolean) => invokeCore<{ files: ParquetFileMetadata[] }>(settings, 'core_parquet_metadata', { paths, verifyFrequency }),
  previewParquet: (settings: LocalCoreSettings, path: string, columns: string[]) => invokeCore<ParquetPreviewData>(settings, 'core_preview_parquet', { path, columns }),
};

export const localCommandTransport = (settings: LocalCoreSettings): CommandTransport => ({
  cacheKey: `stock-command-pending.local.${settings.projectDir}`,
  catalog: () => localResearchBridge.catalog(settings),
  submit: (request) => localResearchBridge.submit(settings, request),
  runs: () => localResearchBridge.runs(settings),
  run: (runId) => localResearchBridge.run(settings, runId),
  logs: (runId) => localResearchBridge.logs(settings, runId),
});
