// AI_GENERATE_START-------

export type ResearchPage = 'overview' | 'records' | 'files' | 'assets' | 'plan' | 'delivery' | 'tasks';
export type DataLevel = 'L1' | 'L2' | 'L3';

export interface ResearchModel {
  modelId: string;
  dataLevel: DataLevel;
  algorithm: string;
  trainingObjective: string;
  featureSet: string;
  signalTiming: string;
  rankReadyTime: string;
  buyWindow: string[];
  sellWindow: string[];
  holdingPolicy: string;
  labelContract: string;
  requiredFields: string[];
  algorithmParameters: Record<string, unknown>;
  trained: boolean;
  artifactPath: string;
  missingFiles: string[];
  artifactHash: string | null;
  trainSegments: Record<string, string>;
  trainSplit: number[] | null;
  preparedRange: { start: string; end: string } | null;
}

export interface ParquetFileMetadata {
  path: string;
  rowCount: number | null;
  categoryKey: string;
  categoryLabel: string;
  error: string | null;
  columns?: { name: string; type: string }[];
}

export interface ResearchDataFile extends ParquetFileMetadata {
  size: number;
  modified: number;
  modifiedNs: string;
}

export interface ParquetCategory {
  key: string;
  label: string;
  count: number;
}

export interface ParquetIndexStatus {
  status: 'MISSING' | 'INDEXING' | 'READY' | 'FAILED';
  fileCount: number;
  indexedCount: number;
  finishedAt: number | null;
  error: string | null;
  categories: ParquetCategory[];
}

export interface ParquetInventory {
  root: string;
  directory: string;
  recursive: boolean;
  complete: boolean;
  generatedAt: number;
  directories: { path: string }[];
  files: ResearchDataFile[];
  warnings: string[];
  categories?: ParquetCategory[];
  indexStatus?: ParquetIndexStatus;
}

export interface ParquetDiscoverySummary {
  root: string;
  directory: string;
  generatedAt: number;
  count: number;
  warnings: string[];
  cancelled: boolean;
}

export type ParquetDiscoveryEvent =
  | { type: 'batch'; files: ResearchDataFile[]; completed: number }
  | { type: 'complete'; summary: ParquetDiscoverySummary };

export interface ParquetPreviewData {
  path: string;
  rowCount: number;
  categoryKey: string;
  categoryLabel: string;
  columns: { name: string; type: string }[];
  rows: Record<string, unknown>[];
}

export interface GrossReturnPoint {
  date: string;
  return: number;
}

export interface ResearchBacktest {
  backtestId: string;
  modelId: string;
  modelArtifactHash: string;
  datasetId: string;
  strategyContractHash: string;
  backtestContractHash: string;
  status: string;
  createdAt: string;
  finishedAt: string | null;
  initialCash: number | null;
  testStart: string | null;
  testEnd: string | null;
  grossReturn: number | null;
  maxDrawdown: number | null;
  closedTrades: number | null;
  grossProfit: number | null;
  orderFee: number | null;
  slippageBps: number | null;
  artifactPath: string;
  grossCurve: GrossReturnPoint[];
  positiveMonths: number | null;
  monthCount: number;
}

export interface ResearchSnapshot {
  researchRoot: string;
  generatedAt: string;
  activeModelId: string;
  exportsPath: string;
  models: ResearchModel[];
  backtests: ResearchBacktest[];
  warnings: string[];
}

export const DATA_LEVELS: Record<DataLevel, { name: string; description: string; input: string; timing: string }> = {
  L1: { name: '日线基础', description: '日线、基础资料与复权因子，建立研究基线。', input: '日线基础特征；T+1 标签与回测另需 5 分钟窗口价格。', timing: '收盘信号，次日下午买入，再下一交易日上午卖出。' },
  L2: { name: '5 分钟增强', description: '在日线基础上加入 5 分钟路径特征。', input: '日线、基础资料、复权因子与 5 分钟行情。', timing: '收盘信号，次日下午买入，再下一交易日上午卖出。' },
  L3: { name: '午间 1 分钟', description: '上午分钟路径与滞后日线，午间生成信号。', input: '日线基础、上午 1 分钟特征与 5 分钟窗口行情。', timing: '午间信号，当日下午买入；下午先卖后买，退出规则以模型合同为准。' },
};

export const formatPercent = (value: number | null | undefined) => value === null || value === undefined || !Number.isFinite(value) ? '—' : `${(value * 100).toFixed(2)}%`;
export const formatAmount = (value: number | null | undefined) => value === null || value === undefined || !Number.isFinite(value) ? '—' : value.toLocaleString('zh-CN', { maximumFractionDigits: 2 });
export const formatTime = (value?: string | number | null) => value === null || value === undefined || value === '' ? '—' : new Date(value).toLocaleString('zh-CN', { hour12: false });

export const comparisonIssue = (items: ResearchBacktest[]): string => {
  if (!items.length) return '请先选择已有回测结果的实验。';
  if (items.some((item) => item.orderFee !== 0 || item.slippageBps !== 0)) return '所选记录包含非零或未知固定费用、假设滑点，不能当作统一零费率研究对比。';
  if (items.some((item) => item.grossReturn === null || !item.grossCurve.length)) return '所选记录缺少已闭环毛收益或月末毛本金，不补造收益曲线。';
  if (items.some((item) => !item.testStart || !item.testEnd || !item.initialCash || !item.strategyContractHash || !item.backtestContractHash)) return '所选记录缺少完整区间、本金或合同信息，暂不能确认可比口径。';
  const first = items[0];
  if (items.some((item) => item.initialCash !== first.initialCash || item.testStart !== first.testStart || item.testEnd !== first.testEnd || item.strategyContractHash !== first.strategyContractHash || item.backtestContractHash !== first.backtestContractHash)) return '所选实验的本金、测试区间或策略配置不同。请重新选择同口径记录，避免直接比较。';
  return '';
};

// AI_GENERATE_END-------
