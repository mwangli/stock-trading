// AI_GENERATE_START------

import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { commandError, invokeLocalCore, isRunning, localCommandTransport, type CommandCatalog, type CommandRequest, type CommandRun, type CoreActivity, type CoreEnvironment, type LocalCoreSettings, type ParameterValue } from '../commands/transport';
import type { ParquetFileMetadata, ParquetInventory, ResearchSnapshot } from './types';

const readPending = (key: string): CommandRequest | null => {
  try {
    const value = JSON.parse(window.sessionStorage.getItem(key) ?? 'null') as CommandRequest | null;
    return value && typeof value.requestId === 'string' && typeof value.action === 'string' && value.parameters ? value : null;
  } catch {
    return null;
  }
};

const createRequestId = () => {
  const bytes = crypto.getRandomValues(new Uint8Array(16));
  bytes[6] = (bytes[6] & 15) | 64;
  bytes[8] = (bytes[8] & 63) | 128;
  const hex = Array.from(bytes, (value) => value.toString(16).padStart(2, '0')).join('');
  return `${hex.slice(0, 8)}-${hex.slice(8, 12)}-${hex.slice(12, 16)}-${hex.slice(16, 20)}-${hex.slice(20)}`;
};

export function useResearchCore(settings: LocalCoreSettings) {
  const transport = useMemo(() => localCommandTransport(settings), [settings]);
  const configured = Boolean(settings.projectDir);
  const [connected, setConnected] = useState(false);
  const [environment, setEnvironment] = useState<CoreEnvironment | null>(null);
  const [catalog, setCatalog] = useState<CommandCatalog | null>(null);
  const [snapshot, setSnapshot] = useState<ResearchSnapshot | null>(null);
  const [inventory, setInventory] = useState<ParquetInventory | null>(null);
  const [scanning, setScanning] = useState(false);
  const [metadataProgress, setMetadataProgress] = useState<{ completed: number; total: number } | null>(null);
  const [scanError, setScanError] = useState('');
  const [activities, setActivities] = useState<CoreActivity[]>([]);
  const [runs, setRuns] = useState<CommandRun[]>([]);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [selectedRun, setSelectedRun] = useState<CommandRun | null>(null);
  const [logs, setLogs] = useState<string[]>([]);
  const [pending, setPending] = useState<CommandRequest | null>(() => readPending(transport.cacheKey));
  const [loading, setLoading] = useState(configured);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState('');
  const [detailError, setDetailError] = useState('');
  const mounted = useRef(true);
  const previouslyRunning = useRef(false);
  const scanInFlight = useRef(false);
  const scanGeneration = useRef(0);
  const hasRunning = runs.some((run) => isRunning(run.status));
  const ready = connected && configured && environment?.available === true && catalog?.environment === 'local' && snapshot !== null;

  useEffect(() => {
    mounted.current = true;
    return () => { mounted.current = false; scanGeneration.current += 1; };
  }, []);

  const rememberPending = (value: CommandRequest | null) => {
    setPending(value);
    if (value) window.sessionStorage.setItem(transport.cacheKey, JSON.stringify(value));
    else window.sessionStorage.removeItem(transport.cacheKey);
  };

  const refresh = useCallback(async () => {
    if (!configured) return;
    scanGeneration.current += 1;
    scanInFlight.current = false;
    setScanning(false);
    setMetadataProgress(null);
    setLoading(true);
    try {
      const nextEnvironment = await invokeLocalCore<CoreEnvironment>(settings, 'core_environment', { refresh: true });
      if (!mounted.current) return;
      setEnvironment(nextEnvironment);
      setInventory(null);
      setScanError('');
      if (!nextEnvironment.available) {
        setConnected(false);
        setCatalog(null);
        setSnapshot(null);
        setRuns([]);
        setError(nextEnvironment.message);
        return;
      }
      const [nextCatalog, nextSnapshot, nextRuns] = await Promise.all([
        transport.catalog(),
        invokeLocalCore<ResearchSnapshot>(settings, 'core_research_snapshot'),
        transport.runs(),
      ]);
      if (!mounted.current) return;
      if (nextCatalog.environment !== 'local') throw new Error('研究工作台只能连接本地研究环境');
      setCatalog(nextCatalog);
      setConnected(true);
      setSnapshot(nextSnapshot);
      setRuns(nextRuns.runs);
      setSelectedId((current) => current ?? nextRuns.runs.find((run) => isRunning(run.status))?.runId ?? nextRuns.runs[0]?.runId ?? null);
      setError('');
    } catch (failure) {
      if (mounted.current) { setConnected(false); setError(commandError(failure)); }
    } finally {
      if (mounted.current) setLoading(false);
    }
  }, [configured, settings, transport]);

  const scanFiles = useCallback(async () => {
    if (!connected || scanInFlight.current) return;
    scanInFlight.current = true;
    const generation = ++scanGeneration.current;
    const isCurrent = () => mounted.current && generation === scanGeneration.current;
    let listed = false;
    setScanning(true);
    setMetadataProgress(null);
    setScanError('');
    try {
      const value = await invokeLocalCore<ParquetInventory>(settings, 'core_scan_parquet');
      if (!isCurrent()) return;
      listed = true;
      setInventory(value);
      const positions = new Map(value.files.map((file, index) => [file.path, index]));
      for (let offset = 0; offset < value.files.length; offset += 256) {
        if (!isCurrent()) return;
        setMetadataProgress({ completed: offset, total: value.files.length });
        const paths = value.files.slice(offset, offset + 256).map((file) => file.path);
        const result = await invokeLocalCore<{ files: ParquetFileMetadata[] }>(settings, 'core_parquet_metadata', { paths });
        if (!isCurrent()) return;
        setInventory((current) => {
          if (!current || generation !== scanGeneration.current) return current;
          const files = current.files.slice();
          for (const metadata of result.files) {
            const index = positions.get(metadata.path)!;
            files[index] = { ...files[index], ...metadata };
          }
          return { ...current, files };
        });
        setMetadataProgress({ completed: offset + paths.length, total: value.files.length });
      }
    } catch (failure) {
      if (isCurrent()) setScanError(`${listed ? '文件清单已可用，后台识别未完成：' : ''}${commandError(failure)}`);
    } finally {
      if (isCurrent()) {
        scanInFlight.current = false;
        setScanning(false);
        setMetadataProgress(null);
      }
    }
  }, [connected, settings]);

  useEffect(() => {
    if (!configured || !(loading || scanning || submitting)) return;
    let active = true;
    let timer: number | undefined;
    const poll = async () => {
      try {
        const value = await invokeLocalCore<CoreActivity[]>(settings, 'core_progress');
        if (active) setActivities(value);
      } catch { /* 进度读取失败不改变已受理操作的状态. */ }
      if (active) timer = window.setTimeout(() => void poll(), 1000);
    };
    void poll();
    return () => { active = false; window.clearTimeout(timer); };
  }, [configured, loading, scanning, settings, submitting]);

  useEffect(() => { void refresh(); }, [refresh]);

  useEffect(() => {
    if (!selectedId) return;
    let active = true;
    setSelectedRun(null);
    setLogs([]);
    setDetailError('');
    void Promise.all([transport.run(selectedId), transport.logs(selectedId)])
      .then(([run, output]) => {
        if (!active) return;
        setSelectedRun(run);
        setLogs(output.lines);
      })
      .catch((failure) => { if (active) setDetailError(commandError(failure)); });
    return () => { active = false; };
  }, [selectedId, transport]);

  useEffect(() => {
    if (!hasRunning && !(selectedRun && isRunning(selectedRun.status))) return;
    let active = true;
    let timer: number | undefined;
    const poll = async () => {
      try {
        const [list, detail, output] = await Promise.all([
          transport.runs(),
          selectedId ? transport.run(selectedId) : Promise.resolve(null),
          selectedId ? transport.logs(selectedId) : Promise.resolve(null),
        ]);
        if (!active) return;
        setRuns(list.runs);
        if (detail) setSelectedRun(detail);
        if (output) setLogs(output.lines);
        setDetailError('');
      } catch (failure) {
        if (active) setDetailError(commandError(failure));
      }
      if (active) timer = window.setTimeout(() => void poll(), 2500);
    };
    timer = window.setTimeout(() => void poll(), 2500);
    return () => { active = false; window.clearTimeout(timer); };
  }, [hasRunning, selectedId, selectedRun?.status, transport]);

  useEffect(() => {
    if (previouslyRunning.current && !hasRunning) void refresh();
    previouslyRunning.current = hasRunning;
  }, [hasRunning, refresh]);

  const acceptRun = (run: CommandRun) => {
    rememberPending(null);
    setRuns((current) => [run, ...current.filter((item) => item.runId !== run.runId)]);
    setSelectedId(run.runId);
    setSelectedRun(run);
    if (!isRunning(run.status)) void refresh();
  };

  const submit = async (action: string, parameters: Record<string, ParameterValue>): Promise<CommandRun | null> => {
    if (!ready || pending || submitting || hasRunning) return null;
    if (!catalog.commands.some((command) => command.action === action)) {
      setError('当前本地核心尚未提供此能力，请更新核心与桌面端后再操作');
      return null;
    }
    const request = { requestId: createRequestId(), action, parameters };
    setSubmitting(true);
    setError('');
    try {
      rememberPending(request);
      const run = await transport.submit(request);
      if (mounted.current) acceptRun(run);
      return run;
    } catch (failure) {
      if (mounted.current) setError(`${commandError(failure)}。请仅查询原请求确认是否受理，不会自动重试。`);
      return null;
    } finally {
      if (mounted.current) setSubmitting(false);
    }
  };

  const findPending = async () => {
    if (!pending || submitting) return;
    setSubmitting(true);
    try {
      const run = await invokeLocalCore<CommandRun | null>(settings, 'core_by_request', { requestId: pending.requestId });
      if (!mounted.current) return;
      if (run) acceptRun(run);
      else rememberPending(null);
      setError(run ? '' : '原请求未被受理，可重新发起；尚未执行任何自动重试。');
    } catch (failure) {
      if (mounted.current) setError(commandError(failure));
    } finally {
      if (mounted.current) setSubmitting(false);
    }
  };

  return { configured, connected, environment, ready, catalog, snapshot, inventory, scanning, metadataProgress, scanError, activities, scanFiles, runs, selectedId, selectedRun, logs, loading, submitting, error, detailError, pending, hasRunning, refresh, submit, findPending, setSelectedId };
}

// AI_GENERATE_END------
