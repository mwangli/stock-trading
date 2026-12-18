// AI_GENERATE_START ----------------
import './styles.css';
import React, { useCallback, useEffect, useMemo, useState } from 'react';
import { Alert, Descriptions, Drawer, Empty, Input, Modal, Statistic, Table, Tag, Typography } from 'antd';
import type { ColumnsType } from 'antd/es/table';
import request from '@shared/utils/request';
import type { ApiResponse } from '@shared/utils/api';
import { formatDateTime } from '@shared/utils/dateTime';
import { commandError, isRunning } from '@shared/commands/contracts';
import { webCommandTransport } from '@shared/commands/webTransport';
import { usePageHeader } from '../../layouts/PageHeaderContext';
import ResearchRecords from '../researchRecords';

const { Text } = Typography;

interface ModelVersion {
  id: number;
  model_id: string;
  model_name: string;
  feature_set: string;
  status: string;
  artifact_hash?: string;
  artifact_path?: string;
  metrics_json: string;
  created_at: string;
  prediction_count: number;
  realized_trade_count: number;
  gross_profit: number;
  net_profit: number;
  net_return?: number;
  last_sell_time?: string;
}

interface ModelEvaluation {
  business_key: string;
  business_date: string;
  observations: number;
  window_days: number;
  total_net_return?: number;
  total_gross_return?: number;
  max_drawdown?: number;
  decision: string;
  reason: string;
  model_name?: string;
}

interface ModelOverview {
  versions: ModelVersion[];
  evaluations: ModelEvaluation[];
}

interface MatrixDefinition {
  modelId: string;
  level: string;
  algorithm: string;
  strategyId: string;
  dataLabel: string;
}

const MATRIX: MatrixDefinition[] = [
  { modelId: 'L1_daily_DirectionLinear', level: 'L1', algorithm: 'LogisticRegression', strategyId: 'T1_AM_SELL_PM_BUY', dataLabel: '日线' },
  { modelId: 'L1_daily_LightGBM', level: 'L1', algorithm: 'LightGBM', strategyId: 'T1_ALL_SELL_ALL_BUY', dataLabel: '日线' },
  { modelId: 'L1_daily_XGBoost', level: 'L1', algorithm: 'XGBoost', strategyId: 'T1_ALL_SELL_ALL_BUY', dataLabel: '日线' },
  { modelId: 'L2_minute5_LightGBM', level: 'L2', algorithm: 'LightGBM', strategyId: 'T1_AM_SELL_PM_BUY', dataLabel: '5 分钟线' },
  { modelId: 'L2_minute5_XGBoost', level: 'L2', algorithm: 'XGBoost', strategyId: 'T1_AM_SELL_PM_BUY', dataLabel: '5 分钟线' },
];

const parseMetrics = (raw?: string): Record<string, unknown> => {
  if (!raw) return {};
  try {
    const value = JSON.parse(raw) as unknown;
    if (!value || typeof value !== 'object' || Array.isArray(value)) return {};
    const record = value as Record<string, unknown>;
    const nested = record.metrics;
    const merged = nested && typeof nested === 'object' && !Array.isArray(nested)
      ? { ...record, ...(nested as Record<string, unknown>) }
      : record;
    const backtest = merged.backtest;
    return backtest && typeof backtest === 'object' && !Array.isArray(backtest)
      ? { ...merged, ...(backtest as Record<string, unknown>) }
      : merged;
  } catch {
    return {};
  }
};

const metricNumber = (metrics: Record<string, unknown>, ...keys: string[]) => {
  for (const key of keys) {
    const value = Number(metrics[key]);
    if (Number.isFinite(value)) return value;
  }
  return undefined;
};

const percent = (value?: number) => value == null ? '-' : (value * 100).toFixed(2) + '%';
const evaluationPercent = (value: number | undefined, item: ModelEvaluation) => value == null
  ? <span className="model-evaluation-empty" title={item.reason || '有效评估样本不足'}>样本不足</span>
  : percent(value);
const decimal = (value?: number) => value == null ? '-' : value.toFixed(4);
const money = (value?: number) => 'CNY ' + Number(value ?? 0).toFixed(2);
const isReadyStatus = (status?: string) => ['READY', 'ACTIVE'].includes(String(status ?? '').toUpperCase());
const isActiveStatus = (status?: string) => String(status ?? '').toUpperCase() === 'ACTIVE';
const statusColor = (status?: string) => isActiveStatus(status) ? 'green' : isReadyStatus(status) ? 'blue' : 'default';
const artifactStatusText: Record<string, string> = {
  AVAILABLE: '文件哈希一致', MISSING: '模型文件不存在', HASH_MISMATCH: '模型文件哈希不一致',
  INVALID_PATH: '模型路径无效', UNREADABLE: '模型文件无法读取', UNKNOWN: '文件状态未知',
};
const requestId = () => {
  const bytes = crypto.getRandomValues(new Uint8Array(16));
  bytes[6] = (bytes[6] & 15) | 64;
  bytes[8] = (bytes[8] & 63) | 128;
  const value = Array.from(bytes, (byte) => byte.toString(16).padStart(2, '0')).join('');
  return `${value.slice(0, 8)}-${value.slice(8, 12)}-${value.slice(12, 16)}-${value.slice(16, 20)}-${value.slice(20)}`;
};

const modelIdOf = (model: ModelVersion) => {
  const metrics = parseMetrics(model.metrics_json);
  const rawModelId = String(model.model_id ?? metrics.modelId ?? metrics.model_id ?? '');
  if (rawModelId) return rawModelId;
  const path = model.artifact_path?.replaceAll('\\', '/').replace(/\/$/, '');
  const pathModelId = path?.split('/').slice(-2, -1)[0];
  if (pathModelId && /^L[12]_(daily|minute5)_(LightGBM|XGBoost|DirectionLinear)$/i.test(pathModelId)) return pathModelId;
  const algorithm = String(metrics.algorithm ?? model.model_name ?? '').toLowerCase().includes('xgboost') ? 'XGBoost' : 'LightGBM';
  const featureText = `${rawModelId} ${pathModelId ?? ''} ${String(metrics.featureLevel ?? '')} ${String(metrics.dataFeature ?? '')} ${model.feature_set ?? ''}`.toLowerCase();
  const level = featureText.includes('minute5') || featureText.includes('minute') || featureText.includes('l2') ? 'L2' : 'L1';
  return rawModelId || pathModelId || model.model_name ? `${level}_${level === 'L2' ? 'minute5' : 'daily'}_${algorithm}` : '';
};

const artifactPathOf = (model: ModelVersion) => {
  if (model.artifact_path) return model.artifact_path;
  const modelId = modelIdOf(model);
  return modelId ? `data/models/trained/${modelId}` : '-';
};

const ModelInfo: React.FC = () => {
  const [overview, setOverview] = useState<ModelOverview | null>(null);
  const [artifactStatuses, setArtifactStatuses] = useState<Record<string, string>>({});
  const [loading, setLoading] = useState(false);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [selectedModel, setSelectedModel] = useState<ModelVersion | null>(null);
  const [activatingVersionId, setActivatingVersionId] = useState<number | null>(null);
  const [exportingVersionId, setExportingVersionId] = useState<number | null>(null);
  const [canExport, setCanExport] = useState(false);
  const [rankModel, setRankModel] = useState<{ modelId: string; modelVersionId: number } | null>(null);
  const [rankDate, setRankDate] = useState('');
  const [rankRunning, setRankRunning] = useState(false);
  const [rankResult, setRankResult] = useState<string | null>(null);
  const [rankError, setRankError] = useState<string | null>(null);
  usePageHeader('查看模型状态、验证结果与研究记录');

  const loadOverview = useCallback(async () => {
    setLoading(true);
    setLoadError(null);
    setArtifactStatuses({});
    try {
      const response = await request.get('/models/overview') as unknown as ApiResponse<ModelOverview>;
      if (!response?.success || !response.data) {
        throw new Error(response?.message || '模型信息接口未返回有效数据');
      }
      setOverview(response.data);
      try {
        const artifactResponse = await request.get('/models/artifact-status') as unknown as ApiResponse<Record<string, string>>;
        if (!artifactResponse?.success || !artifactResponse.data) throw new Error(artifactResponse?.message || '模型文件状态查询失败');
        setArtifactStatuses(artifactResponse.data);
      } catch (error) {
        setLoadError(`${commandError(error)}；文件状态未知，暂不可操作模型。`);
      }
    } catch (error) {
      setOverview(null);
      setLoadError(error instanceof Error ? error.message : '模型信息加载失败');
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => { void loadOverview(); }, [loadOverview]);

  useEffect(() => {
    let active = true;
    void webCommandTransport.catalog().then((catalog) => {
      if (active) setCanExport(catalog.commands.some((command) => command.action === 'model-export'));
    }).catch(() => { if (active) setCanExport(false); });
    return () => { active = false; };
  }, []);

  const exportModel = useCallback(async (modelId: string, modelVersionId: number) => {
    setExportingVersionId(modelVersionId);
    setLoadError(null);
    const id = requestId();
    try {
      let run = await webCommandTransport.submit({ requestId: id, action: 'model-export', parameters: { model: modelId, modelVersionId } });
      while (isRunning(run.status)) {
        await new Promise((resolve) => window.setTimeout(resolve, 2500));
        run = await webCommandTransport.run(run.runId);
      }
      if (run.status !== 'SUCCEEDED') throw new Error(run.error || `导出任务状态：${run.status}`);
      const result = run.result as { artifactPath?: string } | null;
      if (!result?.artifactPath) throw new Error('导出任务未返回模型包路径');
      Modal.success({ title: '模型包导出成功', content: <div>本机保存路径：<Text copyable>{result.artifactPath}</Text></div> });
    } catch (error) {
      setLoadError(`${commandError(error)}；请求 ID：${id}。请先在命令中心核对任务结果，勿重复提交。`);
    } finally {
      setExportingVersionId(null);
    }
  }, []);

  const activateModel = useCallback(async (modelId: string, modelVersionId: number) => {
    setActivatingVersionId(modelVersionId);
    setLoadError(null);
    const id = requestId();
    try {
      let run = await webCommandTransport.submit({ requestId: id, action: 'model-activate', parameters: { model: modelId, modelVersionId } });
      while (isRunning(run.status)) {
        await new Promise((resolve) => window.setTimeout(resolve, 2500));
        run = await webCommandTransport.run(run.runId);
      }
      if (run.status !== 'SUCCEEDED') throw new Error(run.error || `激活任务状态：${run.status}`);
      await loadOverview();
    } catch (error) {
      setLoadError(`${commandError(error)}；请求 ID：${id}。请先在命令中心核对任务结果，勿重复提交。`);
    } finally {
      setActivatingVersionId(null);
    }
  }, [loadOverview]);

  const submitRank = async () => {
    if (!rankModel || !rankDate || rankRunning) return;
    const id = requestId();
    setRankRunning(true);
    setRankError(null);
    setRankResult(null);
    try {
      let run = await webCommandTransport.submit({ requestId: id, action: 'model-verify-rank', parameters: { model: rankModel.modelId, modelVersionId: rankModel.modelVersionId, date: rankDate } });
      while (isRunning(run.status)) {
        await new Promise((resolve) => window.setTimeout(resolve, 2500));
        run = await webCommandTransport.run(run.runId);
      }
      if (run.status !== 'SUCCEEDED') throw new Error(run.error || `排名任务状态：${run.status}`);
      setRankResult(`排名任务已完成。${run.result == null ? '' : `结果：${JSON.stringify(run.result)}`}`);
    } catch (error) {
      setRankError(`${commandError(error)}；请求 ID：${id}。请先在命令中心核对任务结果，勿重复提交。`);
    } finally {
      setRankRunning(false);
    }
  };

  const versions = overview?.versions ?? [];
  const modelRows = useMemo(() => {
    const definitions = [...MATRIX];
    for (const model of versions) {
      const modelId = modelIdOf(model);
      if (modelId && !definitions.some((item) => item.modelId === modelId)) {
        const metrics = parseMetrics(model.metrics_json);
        definitions.push({ modelId, level: String(metrics.featureLevel ?? '-'), algorithm: String(metrics.algorithm ?? model.model_name), strategyId: String(metrics.strategyId ?? '-'), dataLabel: String(model.feature_set ?? '-') });
      }
    }
    return definitions.flatMap<MatrixDefinition & { model: ModelVersion | undefined; rowKey: string }>((definition) => {
      const matches = versions.filter((model) => modelIdOf(model) === definition.modelId);
      return matches.length
        ? matches.map((model) => ({ ...definition, model, rowKey: `${definition.modelId}-${model.id}` }))
        : [{ ...definition, model: undefined, rowKey: definition.modelId }];
    });
  }, [versions]);
  const activeModel = modelRows.find((item) => isActiveStatus(item.model?.status));
  const latestEvaluation = overview?.evaluations?.reduce<ModelEvaluation | undefined>((latest, item) =>
    !latest || item.business_date > latest.business_date ? item : latest, undefined);
  const totalTrades = versions.reduce((total, item) => total + Number(item.realized_trade_count ?? 0), 0);

  const evaluationColumns: ColumnsType<ModelEvaluation> = [
    { title: '业务日期', dataIndex: 'business_date', key: 'business_date', width: 120 },
    { title: '模型', dataIndex: 'model_name', key: 'model_name', width: 190, render: (value?: string) => value || '未绑定模型' },
    { title: '样本', key: 'observations', width: 110, render: (_value, item) => item.observations + '/' + item.window_days },
    { title: '评估毛收益率', dataIndex: 'total_gross_return', key: 'total_gross_return', width: 130, render: (value: number | undefined, item) => evaluationPercent(value, item) },
    { title: '真实净收益率', dataIndex: 'total_net_return', key: 'total_net_return', width: 130, render: (value: number | undefined, item) => evaluationPercent(value, item) },
    { title: '最大回撤', dataIndex: 'max_drawdown', key: 'max_drawdown', width: 110, render: (value: number | undefined, item) => evaluationPercent(value, item) },
    { title: '结论', dataIndex: 'decision', key: 'decision', width: 120, render: (value: string) => <Tag>{value}</Tag> },
    { title: '原因', dataIndex: 'reason', key: 'reason', ellipsis: true },
  ];

  const selectedMetrics = parseMetrics(selectedModel?.metrics_json);

  return (
    <div className="app-page model-matrix-page">
      <section className="matrix-summary" aria-label="模型矩阵汇总">
        <Statistic title="当前模型" value={overview ? activeModel?.modelId ?? '未激活' : '-'} />
        <Statistic title="最近评估" value={overview ? latestEvaluation?.decision ?? '暂无评估' : '-'} />
        <Statistic title="已实现闭环交易" value={overview ? totalTrades : '-'} suffix={overview ? '笔' : undefined} />
      </section>

      <section className="model-matrix-section model-list-section">
        <div className="matrix-heading">
          <div><h2>模型列表</h2><p>比较模型状态与验证指标，完整信息可在详情中查看。</p></div>
          <div className="matrix-heading-meta"><span>当前交易合同</span><strong>T1 · 先卖后买</strong></div>
        </div>
        {loadError && (
          <div className="model-list-error" role="alert">
            <span>{loadError}</span>
            <button type="button" onClick={() => void loadOverview}>重新加载</button>
          </div>
        )}
        <Table
          className="model-list-table"
          rowKey="rowKey"
          columns={[
            { title: '数据等级', dataIndex: 'level', key: 'level', width: 100, render: (value: string, row) => <div><strong>{value}</strong><small>{row.dataLabel}</small></div> },
            { title: '状态', key: 'status', width: 190, render: (_value, row) => {
              const artifact = row.model ? artifactStatuses[String(row.model.id)] ?? 'UNKNOWN' : undefined;
              return <div><Tag color={statusColor(row.model?.status)}>{row.model?.status ?? '待同步'}</Tag>{artifact && <Tag color={artifact === 'AVAILABLE' ? 'green' : 'warning'}>{artifactStatusText[artifact] ?? artifactStatusText.UNKNOWN}</Tag>}</div>;
            } },
            { title: '模型 ID', dataIndex: 'modelId', key: 'modelId', width: 210, render: (value: string) => <span className="model-list-id">{value}</span> },
            { title: '版本', key: 'version', width: 150, render: (_value, row) => row.model ? <span title={row.model.artifact_hash}>#{row.model.id} {row.model.artifact_hash?.slice(0, 10)}</span> : '-' },
            { title: '研究证据', key: 'evidence', width: 155, render: (_value, row) => String(parseMetrics(row.model?.metrics_json).researchEvidenceStatus ?? '未知') },
            { title: 'IC 均值', key: 'icMean', width: 105, align: 'right', render: (_value, row) => decimal(metricNumber(parseMetrics(row.model?.metrics_json), 'icMean')) },
            { title: 'Rank IC', key: 'rankIcMean', width: 105, align: 'right', render: (_value, row) => decimal(metricNumber(parseMetrics(row.model?.metrics_json), 'rankIcMean')) },
            { title: '回测毛收益率', key: 'grossReturn', width: 135, align: 'right', render: (_value, row) => percent(metricNumber(parseMetrics(row.model?.metrics_json), 'grossReturn', 'gross_return', 'totalGrossReturn')) },
            { title: '操作', key: 'action', width: 300, render: (_value, row) => {
              const model = row.model;
              if (!model) return <span className="model-list-action-disabled">-</span>;
              const active = isActiveStatus(model.status);
              const ready = isReadyStatus(model.status) && artifactStatuses[String(model.id)] === 'AVAILABLE';
              return <>
                <a className={ready ? 'model-list-action' : 'model-list-action-disabled'} aria-disabled={!ready}
                   onClick={() => { if (ready) { setRankModel({ modelId: row.modelId, modelVersionId: model.id }); setRankDate(''); setRankError(null); setRankResult(null); } }}>验证排名</a>
                {active ? <Tag color="green" style={{ marginLeft: 12 }}>已激活</Tag> : <a
                  className={ready && activatingVersionId === null ? 'model-list-action' : 'model-list-action-disabled'}
                  style={{ marginLeft: 12 }} aria-disabled={!ready || activatingVersionId !== null}
                  onClick={() => {
                    if (!ready || activatingVersionId !== null) return;
                    Modal.confirm({
                      title: `确认激活 ${row.modelId} 版本 #${model.id}？`,
                      content: '激活后，后续自动交易可能使用该模型并产生真实委托。',
                      onOk: () => activateModel(row.modelId, model.id),
                    });
                  }}>
                  {activatingVersionId === model.id ? '激活中…' : '激活'}
                </a>}
                {canExport && <a
                  className={ready && exportingVersionId === null ? 'model-list-action' : 'model-list-action-disabled'}
                  style={{ marginLeft: 12 }} aria-disabled={!ready || exportingVersionId !== null}
                  onClick={() => { if (ready && exportingVersionId === null) void exportModel(row.modelId, model.id); }}>
                  {exportingVersionId === model.id ? '导出中…' : '导出'}
                </a>}
                <a className="model-list-action" style={{ marginLeft: 12 }} onClick={() => setSelectedModel(model)}>详情</a>
              </>;
            }},
          ]}
          dataSource={modelRows}
          loading={loading}
          scroll={{ x: 880 }}
          pagination={false}
          locale={{ emptyText: <Empty description="暂无模型版本" /> }}
        />
      </section>

      <section className="model-evaluation-section">
        <h2>最近评估</h2>
        <Table
          rowKey="business_key"
          columns={evaluationColumns}
          dataSource={overview?.evaluations ?? []}
          loading={loading}
          scroll={{ x: 900 }}
          pagination={{ pageSize: 10, hideOnSinglePage: true }}
          locale={{ emptyText: <Empty description="暂无模型评估记录" /> }}
        />
      </section>

      <ResearchRecords />

      <Modal
        title={`验证排名：${rankModel?.modelId ?? ''} 版本 #${rankModel?.modelVersionId ?? ''}`}
        open={rankModel !== null}
        onCancel={() => setRankModel(null)}
        onOk={() => void submitRank()}
        okText="生成排名"
        confirmLoading={rankRunning}
        closable={!rankRunning}
        maskClosable={!rankRunning}
        keyboard={!rankRunning}
        cancelButtonProps={{ disabled: rankRunning }}
        okButtonProps={{ disabled: !rankDate || !!rankResult || !!rankError }}
      >
        <Alert type="info" showIcon message="按所选日期生成独立验证文件并记录任务结果，不写入交易排名，不会激活模型或交易；此操作不能验证预测准确性或收益。" />
        <p>请选择已有完整行情数据的日期：</p>
        <Input type="date" value={rankDate} disabled={rankRunning} onChange={(event) => setRankDate(event.target.value)} />
        {rankResult && <Alert style={{ marginTop: 12 }} type="success" message={rankResult} />}
        {rankError && <Alert style={{ marginTop: 12 }} type="error" message={rankError} />}
      </Modal>

      <Drawer title="模型详情" open={selectedModel !== null} width={600} className="model-detail-drawer" onClose={() => setSelectedModel(null)}>
        {selectedModel && (
          <div className="model-detail-content">
            <div className="model-detail-heading"><div><span>模型 ID</span><strong>{modelIdOf(selectedModel)}</strong></div><Tag color={selectedModel.status === 'ACTIVE' ? 'green' : 'default'}>{selectedModel.status}</Tag></div>
            <Descriptions title="策略合同" column={1} bordered size="small">
              <Descriptions.Item label="版本 ID">{selectedModel.id}</Descriptions.Item>
              <Descriptions.Item label="制品哈希"><span className="model-detail-code">{selectedModel.artifact_hash ?? '-'}</span></Descriptions.Item>
              <Descriptions.Item label="研究证据">{String(selectedMetrics.researchEvidenceStatus ?? '未知')}</Descriptions.Item>
              <Descriptions.Item label="模型文件状态">{artifactStatusText[artifactStatuses[String(selectedModel.id)] ?? 'UNKNOWN'] ?? artifactStatusText.UNKNOWN}</Descriptions.Item>
              <Descriptions.Item label="模型制品"><span className="model-detail-code">{artifactPathOf(selectedModel)}</span></Descriptions.Item>
              <Descriptions.Item label="策略 ID">{String(selectedMetrics.strategyId ?? '-')}</Descriptions.Item>
              <Descriptions.Item label="数据等级">{String(selectedMetrics.featureLevel ?? '-')}</Descriptions.Item>
              <Descriptions.Item label="算法">{String(selectedMetrics.algorithm ?? selectedModel.model_name)}</Descriptions.Item>
              <Descriptions.Item label="标签合同">{String(selectedMetrics.labelContract ?? '-')}</Descriptions.Item>
              <Descriptions.Item label="合同哈希"><span className="model-detail-code">{String(selectedMetrics.strategyContractHash ?? '-')}</span></Descriptions.Item>
            </Descriptions>
            <Descriptions title="训练质量与真实交易" column={1} bordered size="small">
              <Descriptions.Item label="IC 均值">{decimal(metricNumber(selectedMetrics, 'icMean'))}</Descriptions.Item>
              <Descriptions.Item label="Rank IC 均值">{decimal(metricNumber(selectedMetrics, 'rankIcMean'))}</Descriptions.Item>
              <Descriptions.Item label="有效 IC 日">{metricNumber(selectedMetrics, 'validIcDays') ?? '-'}</Descriptions.Item>
              <Descriptions.Item label="训练样本">{metricNumber(selectedMetrics, 'trainRows') ?? '-'}</Descriptions.Item>
              <Descriptions.Item label="回测毛收益率">{percent(metricNumber(selectedMetrics, 'grossReturn', 'gross_return', 'totalGrossReturn'))}</Descriptions.Item>
              <Descriptions.Item label="最大回撤">{percent(metricNumber(selectedMetrics, 'maxDrawdown', 'max_drawdown'))}</Descriptions.Item>
              <Descriptions.Item label="回测交易数">{metricNumber(selectedMetrics, 'closedTrades', 'closed_trades') ?? '-'}</Descriptions.Item>
              <Descriptions.Item label="真实闭环交易">{selectedModel.realized_trade_count}</Descriptions.Item>
              <Descriptions.Item label="真实已实现毛收益"><Text type={selectedModel.gross_profit >= 0 ? 'danger' : 'success'}>{money(selectedModel.gross_profit)}</Text></Descriptions.Item>
              <Descriptions.Item label="更新时间">{formatDateTime(selectedModel.created_at)}</Descriptions.Item>
            </Descriptions>
          </div>
        )}
      </Drawer>
    </div>
  );
};

export default ModelInfo;
// AI_GENERATE_END ----------------
