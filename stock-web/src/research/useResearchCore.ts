// AI_GENERATE_START--------

import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { commandError, isRunning, type CommandCatalog, type CommandRequest, type CommandRun, type ParameterValue } from '../commands/contracts';
import { localCommandTransport, localResearchBridge, type CoreActivity, type CoreEnvironment, type LocalCoreSettings } from './localBridge';
import type { ParquetDiscoverySummary, ParquetFileMetadata, ParquetIndexStatus, ParquetInventory, ParquetPreviewData, ResearchDataFile, ResearchSnapshot } from './types';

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

const fileFingerprint = (root: string, file: ResearchDataFile) => JSON.stringify([root, file.path, file.size, file.modifiedNs]);

const cacheResult = <T,>(cache: Map<string, T>, key: string, value: T, limit: number) => {
  cache.delete(key);
  cache.set(key, value);
  while (cache.size > limit) cache.delete(cache.keys().next().value!);
};

export function useResearchCore(settings: LocalCoreSettings) {
  const transport = useMemo(() => localCommandTransport(settings), [settings]);
  const configured = Boolean(settings.projectDir);
  const [connected, setConnected] = useState(false);
  const [environment, setEnvironment] = useState<CoreEnvironment | null>(null);
  const [catalog, setCatalog] = useState<CommandCatalog | null>(null);
  const [snapshot, setSnapshot] = useState<ResearchSnapshot | null>(null);
  const [inventory, setInventory] = useState<ParquetInventory | null>(null);
  const [indexStatus, setIndexStatus] = useState<ParquetIndexStatus | null>(null);
  const [indexing, setIndexing] = useState(false);
  const [scanning, setScanning] = useState(false);
  const [browsing, setBrowsing] = useState(false);
  const [fileReads, setFileReads] = useState(0);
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
  const inventoryRef = useRef(inventory);
  inventoryRef.current = inventory;
  const indexStatusRef = useRef(indexStatus);
  indexStatusRef.current = indexStatus;
  const metadataCache = useRef(new Map<string, ParquetFileMetadata>());
  const previewCache = useRef(new Map<string, ParquetPreviewData>());
  const metadataRequests = useRef(new Map<string, Promise<ParquetFileMetadata>>());
  const previewRequests = useRef(new Map<string, Promise<ParquetPreviewData>>());
  const indexBuildRoot = useRef<string | null>(null);
  const indexInFlight = useRef(false);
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
    setLoading(true);
    try {
      const nextEnvironment = await localResearchBridge.environment(settings, true);
      if (!mounted.current) return;
      setEnvironment(nextEnvironment);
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
        localResearchBridge.snapshot(settings),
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

  const loadIndexStatus = useCallback(async (): Promise<ParquetIndexStatus | null> => {
    if (!configured) return null;
    try {
      const value = await localResearchBridge.parquetIndexStatus(settings);
      if (mounted.current) setIndexStatus(value);
      return value;
    } catch {
      return null;
    }
  }, [configured, settings]);

  const loadIndexedDirectory = useCallback(async (directory: string, generation: number): Promise<ParquetInventory | null> => {
    try {
      const indexed = await localResearchBridge.parquetIndexDirectory(settings, directory);
      if (mounted.current && generation === scanGeneration.current) {
        setIndexStatus(indexed.indexStatus ?? null);
        setInventory((current) => {
          if (!current || generation !== scanGeneration.current) return current;
          const indexedFiles = new Map(indexed.files.map((file) => [file.path, file]));
          return {
            ...current,
            files: current.files.map((file) => {
              const value = indexedFiles.get(file.path);
              return value && value.size === file.size && value.modifiedNs === file.modifiedNs ? { ...file, ...value } : file;
            }),
            categories: indexed.categories ?? indexed.indexStatus?.categories,
            indexStatus: indexed.indexStatus,
          };
        });
      }
      return indexed;
    } catch {
      return null;
    }
  }, [settings]);

  const buildParquetIndex = useCallback(async () => {
    if (!configured || indexInFlight.current) return;
    indexInFlight.current = true;
    setIndexing(true);
    setScanError('');
    try {
      const value = await localResearchBridge.buildParquetIndex(settings);
      if (mounted.current) setIndexStatus(value);
      const directory = inventoryRef.current?.directory ?? '';
      await loadIndexedDirectory(directory, scanGeneration.current);
    } catch (failure) {
      if (mounted.current) setScanError(commandError(failure));
    } finally {
      indexInFlight.current = false;
      if (mounted.current) setIndexing(false);
    }
  }, [configured, loadIndexedDirectory, settings]);

  const browseDirectory = useCallback(async (directory: string) => {
    if (!configured) return;
    const generation = ++scanGeneration.current;
    const isCurrent = () => mounted.current && generation === scanGeneration.current;
    const cancel = scanInFlight.current;
    scanInFlight.current = false;
    setScanning(false);
    setBrowsing(true);
    setScanError('');
    setInventory(null);
    try {
      if (cancel) await localResearchBridge.cancelParquetScan(settings);
      if (!isCurrent()) return;
      const value = await localResearchBridge.listDirectory(settings, directory);
      if (isCurrent()) {
        setInventory({ ...value, files: value.files.map((file) => ({ ...file, ...metadataCache.current.get(fileFingerprint(settings.projectDir, file)) })), indexStatus: indexStatusRef.current ?? undefined });
        void loadIndexedDirectory(directory, generation);
      }
    } catch (failure) {
      if (isCurrent()) setScanError(commandError(failure));
    } finally {
      if (isCurrent()) setBrowsing(false);
    }
  }, [configured, loadIndexedDirectory, settings]);

  const cancelDiscovery = useCallback(async () => {
    try {
      await localResearchBridge.cancelParquetScan(settings);
    } catch (failure) {
      if (mounted.current) setScanError(commandError(failure));
    }
  }, [settings]);

  const discoverFiles = useCallback(async () => {
    if (!configured || scanInFlight.current || browsing || !inventoryRef.current) return;
    const previous = inventoryRef.current;
    const directory = previous.directory;
    const generation = ++scanGeneration.current;
    const isCurrent = () => mounted.current && generation === scanGeneration.current;
    scanInFlight.current = true;
    setScanning(true);
    setScanError('');
    setInventory({ ...previous, recursive: true, complete: false, generatedAt: Date.now(), files: [], warnings: [] });
    let queued: ResearchDataFile[] = [];
    let timer: number | undefined;
    const flush = () => {
      window.clearTimeout(timer);
      timer = undefined;
      const files = queued;
      queued = [];
      if (isCurrent() && files.length) setInventory((current) => current && generation === scanGeneration.current ? { ...current, files: [...current.files, ...files] } : current);
    };
    try {
      let finish!: (value: ParquetDiscoverySummary) => void;
      const completed = new Promise<ParquetDiscoverySummary>((resolve) => { finish = resolve; });
      await localResearchBridge.scanParquet(settings, directory, (event) => {
        if (event.type === 'complete') {
          finish(event.summary);
          return;
        }
        if (!isCurrent()) return;
        queued.push(...event.files.map((file) => ({ ...file, ...metadataCache.current.get(fileFingerprint(settings.projectDir, file)) })));
        if (timer === undefined) timer = window.setTimeout(flush, 200);
      });
      const summary = await completed;
      flush();
      if (isCurrent()) setInventory((current) => current && generation === scanGeneration.current ? { ...current, root: summary.root, complete: !summary.cancelled, warnings: summary.warnings } : current);
    } catch (failure) {
      flush();
      if (isCurrent()) setScanError(`发现未完成，已返回的文件仍可浏览：${commandError(failure)}`);
    } finally {
      window.clearTimeout(timer);
      if (isCurrent()) {
        scanInFlight.current = false;
        setScanning(false);
      }
    }
  }, [browsing, configured, settings]);

  const inspectFile = useCallback(async (file: ResearchDataFile, verifyFrequency = false): Promise<ParquetFileMetadata> => {
    const key = fileFingerprint(settings.projectDir, file);
    const requestKey = `${key}:${verifyFrequency}`;
    const cached = metadataCache.current.get(key);
    const generation = scanGeneration.current;
    let result = !verifyFrequency ? cached : undefined;
    if (!result) {
      let pendingRequest = metadataRequests.current.get(requestKey);
      if (!pendingRequest) {
        setFileReads((count) => count + 1);
        pendingRequest = localResearchBridge.parquetMetadata(settings, [file.path], verifyFrequency)
          .then((value) => value.files[0])
          .finally(() => { if (mounted.current) setFileReads((count) => count - 1); });
        metadataRequests.current.set(requestKey, pendingRequest);
      }
      try {
        result = await pendingRequest;
        if (!result.error) cacheResult(metadataCache.current, key, result, 256);
      } finally {
        metadataRequests.current.delete(requestKey);
      }
    }
    const metadata = result;
    if (mounted.current && generation === scanGeneration.current) setInventory((current) => current && generation === scanGeneration.current ? { ...current, files: current.files.map((item) => fileFingerprint(settings.projectDir, item) === key ? { ...item, ...metadata } : item) } : current);
    return metadata;
  }, [settings]);

  const previewFile = useCallback(async (file: ResearchDataFile, columns: string[]): Promise<ParquetPreviewData> => {
    const key = JSON.stringify([fileFingerprint(settings.projectDir, file), columns]);
    const cached = previewCache.current.get(key);
    if (cached) return cached;
    let pendingRequest = previewRequests.current.get(key);
    if (!pendingRequest) {
      setFileReads((count) => count + 1);
      pendingRequest = localResearchBridge.previewParquet(settings, file.path, columns)
        .finally(() => { if (mounted.current) setFileReads((count) => count - 1); });
      previewRequests.current.set(key, pendingRequest);
    }
    try {
      const value = await pendingRequest;
      cacheResult(previewCache.current, key, value, 16);
      return value;
    } finally {
      previewRequests.current.delete(key);
    }
  }, [settings]);

  useEffect(() => {
    metadataCache.current.clear();
    previewCache.current.clear();
    metadataRequests.current.clear();
    previewRequests.current.clear();
    indexBuildRoot.current = null;
    setIndexStatus(null);
    if (configured) void browseDirectory('');
    return () => {
      scanGeneration.current += 1;
      if (scanInFlight.current) void localResearchBridge.cancelParquetScan(settings).catch(() => undefined);
      scanInFlight.current = false;
    };
  }, [browseDirectory, configured, settings]);

  useEffect(() => {
    if (!configured || !connected) return;
    let active = true;
    void loadIndexStatus().then((status) => {
      if (active && status?.status === 'MISSING' && indexBuildRoot.current !== settings.projectDir) {
        indexBuildRoot.current = settings.projectDir;
        void buildParquetIndex();
      }
    });
    return () => { active = false; };
  }, [buildParquetIndex, configured, connected, loadIndexStatus, settings.projectDir]);

  useEffect(() => {
    if (!indexing) return;
    let active = true;
    let timer: number | undefined;
    const poll = async () => {
      await loadIndexStatus();
      if (active) timer = window.setTimeout(() => void poll(), 1000);
    };
    void poll();
    return () => { active = false; window.clearTimeout(timer); };
  }, [indexing, loadIndexStatus]);

  useEffect(() => {
    if (!configured || !(loading || submitting || fileReads > 0)) return;
    let active = true;
    let timer: number | undefined;
    const poll = async () => {
      try {
        const value = await localResearchBridge.progress(settings);
        if (active) setActivities(value);
      } catch { /* 进度读取失败不改变已受理操作的状态. */ }
      if (active) timer = window.setTimeout(() => void poll(), 1000);
    };
    void poll();
    return () => { active = false; window.clearTimeout(timer); };
  }, [configured, fileReads, loading, settings, submitting]);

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
      const run = await localResearchBridge.byRequestId(settings, pending.requestId);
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

  return { configured, connected, environment, ready, catalog, snapshot, inventory, indexStatus, indexing, scanning, browsing, readingFiles: fileReads > 0, scanError, activities, browseDirectory, discoverFiles, cancelDiscovery, buildParquetIndex, inspectFile, previewFile, runs, selectedId, selectedRun, logs, loading, submitting, error, detailError, pending, hasRunning, refresh, submit, findPending, setSelectedId };
}

// AI_GENERATE_END--------
