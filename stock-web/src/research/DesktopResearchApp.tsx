// AI_GENERATE_START----------

import { useState, type ReactNode } from 'react';
import { Button, ConfigProvider, Descriptions, Empty, Input, Modal, Progress, Select, Space, Tag, Tooltip, Typography } from 'antd';
import { ArrowLeftOutlined, DatabaseOutlined, DownOutlined, DownloadOutlined, ExperimentOutlined, HistoryOutlined, LineChartOutlined, MoonOutlined, PlusOutlined, ReloadOutlined, SettingOutlined, SunOutlined, ToolOutlined, UnorderedListOutlined, UpOutlined } from '@ant-design/icons';
import { isRunning, type CommandRun, type ParameterValue, type RunStatus } from '../commands/contracts';
import { DEFAULT_RESEARCH_DIR, type CoreActivity, type LocalCoreSettings } from './localBridge';
import { useAppTheme } from '../theme/AppThemeProvider';
import ParquetPreview from './ParquetPreview';
import ResearchChart from './ResearchChart';
import { DataCommandDialog, EnvironmentDrawer, LevelChoices, ResearchWizard } from './ResearchDialogs';
import { DATA_LEVELS, comparisonIssue, formatAmount, formatPercent, formatTime, type DataLevel, type ResearchBacktest, type ResearchModel, type ResearchPage } from './types';
import { useResearchCore } from './useResearchCore';
import { PagedTable, TextPages } from './WorkspaceViews';
import './workspace.css';

const SETTINGS_KEY = 'stock-research-core-settings';
const NAVIGATION: { key: ResearchPage; label: string; icon: ReactNode }[] = [
  { key: 'overview', label: '研究结果', icon: <LineChartOutlined /> },
  { key: 'records', label: '历史对比', icon: <HistoryOutlined /> },
  { key: 'files', label: '数据浏览', icon: <DatabaseOutlined /> },
  { key: 'assets', label: '模型资产', icon: <ExperimentOutlined /> },
  { key: 'plan', label: '数据处理', icon: <ToolOutlined /> },
  { key: 'delivery', label: '模型交付', icon: <DownloadOutlined /> },
  { key: 'tasks', label: '任务中心', icon: <UnorderedListOutlined /> },
];
const PAGE_HINTS: Record<ResearchPage, string> = { overview: '当前模型与已闭环研究证据', records: '在相同口径下比较历史研究', files: '本机 Parquet 索引、分类与按需预览', assets: '发现制品，并保留复用证据', plan: '按需要采集、派生与准备样本', delivery: '将选定模型交付服务器推理', tasks: '本地任务、执行阶段与原始结果' };
const RUN_LABELS: Record<RunStatus, string> = { PENDING: '等待执行', RUNNING: '执行中', SUCCEEDED: '执行完成', PARTIAL: '部分完成', FAILED: '执行失败', INTERRUPTED: '执行中断' };
const PHASES = [{ key: 'collect', label: '采集行情' }, { key: 'generate', label: '派生数据' }, { key: 'prepare', label: '准备样本' }, { key: 'train', label: '模型训练' }, { key: 'backtest', label: '毛收益回测' }];

const readSettings = (): LocalCoreSettings => {
  try {
    const value = JSON.parse(window.localStorage.getItem(SETTINGS_KEY) ?? 'null') as Partial<LocalCoreSettings> | null;
    return { projectDir: typeof value?.projectDir === 'string' && value.projectDir.trim() ? value.projectDir : DEFAULT_RESEARCH_DIR };
  } catch { return { projectDir: DEFAULT_RESEARCH_DIR }; }
};

function RunTag({ status }: { status: RunStatus }) {
  return <Tag color={status === 'SUCCEEDED' ? 'success' : status === 'FAILED' || status === 'INTERRUPTED' ? 'error' : status === 'PARTIAL' ? 'warning' : 'processing'}>{RUN_LABELS[status]}</Tag>;
}

function ActivityProgress({ label, completed, total, active = true, failed = false }: { label: string; completed?: number | null; total?: number | null; active?: boolean; failed?: boolean }) {
  const known = typeof total === 'number' && total > 0 && typeof completed === 'number' && completed >= 0;
  return <div className="rw-activity" role="status" aria-live="polite">
    <div className="rw-activity-label"><span title={label}>{label}</span>{known && <span>{completed.toLocaleString('zh-CN')} / {total.toLocaleString('zh-CN')}</span>}</div>
    {known ? <Progress percent={Math.min(100, completed / total * 100)} status={failed ? 'exception' : active ? 'active' : 'normal'} showInfo={false} size="small" /> : <div className="rw-indeterminate" role="progressbar" aria-label={`${label}，总量未知`}><span /></div>}
  </div>;
}

function ModelDetails({ model }: { model: ResearchModel }) {
  return <Descriptions size="small" column={1} items={[
    { key: 'id', label: '模型', children: <Typography.Text className="rw-id" copyable={{ text: model.modelId }} ellipsis={{ tooltip: model.modelId }}>{model.modelId}</Typography.Text> },
    { key: 'algorithm', label: '算法 / 目标', children: `${model.algorithm} / ${model.trainingObjective}` },
    { key: 'features', label: '特征', children: model.featureSet },
    { key: 'range', label: '样本日历', children: model.preparedRange ? `${model.preparedRange.start} 至 ${model.preparedRange.end}` : '尚未准备' },
  ]} />;
}

export default function DesktopResearchApp() {
  const [settings, setSettings] = useState<LocalCoreSettings>(readSettings);
  const { mode } = useAppTheme();
  const dark = mode === 'dark';
  return <ConfigProvider theme={{ cssVar: { key: 'stock-research' }, token: { colorPrimary: dark ? '#9ebcf6' : '#3d6bd2', colorLink: dark ? '#9ebcf6' : '#3d6bd2', colorLinkHover: dark ? '#bdd1fa' : '#2c55ae', colorBorderSecondary: dark ? '#39475c' : '#dfe6f0', colorBgLayout: dark ? '#182231' : '#f1f4f9', colorBgContainer: dark ? '#222e40' : '#ffffff', colorBgElevated: dark ? '#222e40' : '#ffffff', colorText: dark ? '#e7edf7' : '#283750', colorTextSecondary: dark ? '#aebbd0' : '#68768c', colorBorder: dark ? '#39475c' : '#dce3ef', colorSplit: dark ? '#39475c' : '#e2e8f1', borderRadius: 8, fontSize: 14, fontFamily: 'Microsoft YaHei UI, Microsoft YaHei, Segoe UI, sans-serif' }, components: { Button: { fontSizeSM: 14 }, Table: { headerBg: dark ? '#273447' : '#f6f8fc', rowHoverBg: dark ? '#2b3a50' : '#f1f5fd', cellFontSize: 14, cellFontSizeSM: 14 } } }}>
    <ResearchWorkspace key={settings.projectDir} settings={settings} onConnected={(next) => { window.localStorage.setItem(SETTINGS_KEY, JSON.stringify(next)); setSettings(next); }} />
  </ConfigProvider>;
}

function ResearchWorkspace({ settings, onConnected }: { settings: LocalCoreSettings; onConnected: (settings: LocalCoreSettings) => void }) {
  const core = useResearchCore(settings);
  const { mode, toggleMode } = useAppTheme();
  const [page, setPage] = useState<ResearchPage>('overview');
  const [dockCollapsed, setDockCollapsed] = useState(false);
  const [taskPanel, setTaskPanel] = useState('progress');
  const [taskOpen, setTaskOpen] = useState(false);
  const [comparing, setComparing] = useState(false);
  const [environmentOpen, setEnvironmentOpen] = useState(false);
  const [wizardOpen, setWizardOpen] = useState(false);
  const [dataAction, setDataAction] = useState<'data-collect' | 'data-generate' | 'model-prepare' | null>(null);
  const [modelId, setModelId] = useState<string>();
  const [level, setLevel] = useState<DataLevel>('L1');
  const [query, setQuery] = useState('');
  const [slots, setSlots] = useState<[string | null, string | null]>([null, null]);
  const [detail, setDetail] = useState<ResearchBacktest | null>(null);
  const [detailPanel, setDetailPanel] = useState('summary');
  const [textDetail, setTextDetail] = useState<{ title: string; text: string } | null>(null);
  const models = core.snapshot?.models ?? [];
  const backtests = core.snapshot?.backtests ?? [];
  const currentModel = models.find((model) => model.modelId === modelId) ?? models.find((model) => model.modelId === core.snapshot?.activeModelId) ?? models[0];
  const dataModel = currentModel?.dataLevel === level ? currentModel : models.find((model) => model.dataLevel === level);
  const currentBacktest = backtests.find((item) => item.modelId === currentModel?.modelId && item.modelArtifactHash === currentModel?.artifactHash) ?? backtests.find((item) => item.modelId === currentModel?.modelId);
  const selected = slots.flatMap((id, slot) => {
    const backtest = backtests.find((item) => item.backtestId === id);
    return backtest ? [{ backtest, slot, label: `${slot === 0 ? 'A' : 'B'} · ${backtest.modelId}` }] : [];
  });
  const issue = comparisonIssue(selected.map((item) => item.backtest));
  const disabled = !core.ready || core.loading || core.hasRunning || core.submitting || Boolean(core.pending);
  const taskLabel = (run: CommandRun) => typeof run.parameters.name === 'string' ? run.parameters.name : core.catalog?.commands.find((item) => item.action === run.action)?.label ?? run.action;
  const showTask = (id: string) => { core.setSelectedId(id); setTaskOpen(true); setTaskPanel('progress'); setPage('tasks'); };
  const submit = async (action: string, parameters: Record<string, ParameterValue>) => {
    const run = await core.submit(action, parameters);
    if (!run) return false;
    showTask(run.runId);
    return true;
  };
  const resolvePending = async () => { await core.findPending(); setWizardOpen(false); setDataAction(null); setPage('tasks'); setTaskOpen(false); };
  const chooseComparison = (keys: string[]) => {
    setSlots((previous) => {
      const next = previous.map((id) => id && keys.includes(id) ? id : null) as [string | null, string | null];
      keys.filter((id) => !next.includes(id)).forEach((id) => { const empty = next.indexOf(null); if (empty >= 0) next[empty] = id; });
      return next;
    });
  };
  const openBacktest = (item: ResearchBacktest) => { setDetail(item); setDetailPanel('summary'); };
  const warnings = [...new Set([core.error, core.scanError, !core.environment?.available && core.environment?.message, ...(core.snapshot?.warnings ?? []), ...(core.inventory?.warnings ?? [])].filter((value): value is string => Boolean(value)))];
  const lastExport = core.runs.find((run) => run.action === 'model-export' && run.parameters.model === currentModel?.modelId && run.status === 'SUCCEEDED');
  const selectedRun = core.selectedRun;
  const phases = PHASES.filter((phase) => phase.key !== 'collect' || selectedRun?.parameters.collect === true);
  const completedPhases = phases.filter((phase) => core.logs.some((line) => line.includes(`RESEARCH_STEP ${phase.key} DONE`))).length;
  const activities: CoreActivity[] = core.activities.filter((item) => item.status === 'RUNNING' && (item.kind === 'environment' ? core.loading : item.kind === 'dependencies' ? core.submitting || core.readingFiles : false));
  if (core.loading && !activities.some((item) => item.kind === 'environment')) activities.push({ kind: 'environment', status: 'RUNNING', label: '正在连接本机研究环境' });
  if (core.indexing) activities.push({ kind: 'scan', status: 'RUNNING', label: '正在建立 Parquet 索引，只读取变化文件的内部信息', completed: core.indexStatus?.indexedCount, total: core.indexStatus?.fileCount });
  else if (core.scanning) activities.push({ kind: 'scan', status: 'RUNNING', label: `仅发现文件，已返回 ${(core.inventory?.files.length ?? 0).toLocaleString('zh-CN')} 个；总量未知` });
  if (core.submitting && !activities.some((item) => item.kind === 'dependencies')) activities.push({ kind: 'dependencies', status: 'RUNNING', label: '正在准备并提交请求' });

  const backtestColumns = [
    { title: '模型 / 回测记录', key: 'model', ellipsis: true, render: (_: unknown, item: ResearchBacktest) => <Button className="rw-cell-link" type="link" onClick={() => openBacktest(item)} title={`${item.modelId} / ${item.backtestId}`}>{item.modelId}<small>{item.backtestId}</small></Button> },
    { title: '毛收益率', dataIndex: 'grossReturn', width: 120, render: (value: number | null) => formatPercent(value) },
    { title: '最大毛回撤', dataIndex: 'maxDrawdown', width: 130, render: (value: number | null) => formatPercent(value) },
    { title: '记录时间', dataIndex: 'createdAt', width: 190, ellipsis: true, render: (value: string) => formatTime(value) },
  ];
  const empty = (description: string) => <div className="rw-empty"><Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description={description} />{!core.ready ? <Button type="primary" onClick={() => setEnvironmentOpen(true)}>设置数据目录</Button> : <Button type="primary" disabled={disabled} onClick={() => setWizardOpen(true)}>新建研究</Button>}</div>;
  const modelSelector = <Select aria-label="当前研究模型" value={currentModel?.modelId} onChange={setModelId} className="rw-model-select" placeholder="连接后选择模型" options={models.map((model) => ({ label: `${model.dataLevel} / ${model.algorithm} / ${model.trainingObjective}`, value: model.modelId }))} />;

  const resultView = <section className="rw-surface">
    <div className="rw-section-head"><h2>最近研究结果</h2>{currentBacktest && <Button onClick={() => openBacktest(currentBacktest)}>查看详情</Button>}</div>
    {currentBacktest ? <>
      <div className="rw-metrics">{[['累计毛收益率', formatPercent(currentBacktest.grossReturn)], ['最大毛回撤', formatPercent(currentBacktest.maxDrawdown)], ['已闭环交易', `${formatAmount(currentBacktest.closedTrades)} 笔`]].map(([label, value]) => <dl key={label}><dt>{label}</dt><dd>{value}</dd></dl>)}</div>
      {(currentBacktest.modelArtifactHash !== currentModel?.artifactHash || !currentModel?.artifactHash) && <div className="rw-inline-note">历史制品结果，不代表当前模型。</div>}
      {comparisonIssue([currentBacktest]) ? <div className="rw-empty"><Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description={comparisonIssue([currentBacktest])} /></div> : <ResearchChart series={[{ backtest: currentBacktest, label: currentBacktest.modelId, slot: 0 }]} />}
    </> : empty('还没有回测结果，连接环境后开始第一项研究')}
  </section>;

  const recordsView = <section className="rw-surface">
    <div className="rw-section-head">{comparing ? <><Button icon={<ArrowLeftOutlined />} onClick={() => setComparing(false)}>返回记录</Button><span className="rw-caption">相同本金、区间和策略合同</span></> : <><Input.Search aria-label="搜索实验" placeholder="搜索模型或回测记录" value={query} onChange={(event) => setQuery(event.target.value)} allowClear className="rw-search" /><Space><span className="rw-caption">已选 {selected.length} / 2</span><Button disabled={!selected.length} onClick={() => setComparing(true)}>对比所选</Button></Space></>}</div>
    {comparing ? issue ? <div className="rw-empty"><Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description={issue} /></div> : <><div className="rw-comparison-summary">{selected.map((item) => <button key={item.backtest.backtestId} onClick={() => openBacktest(item.backtest)}><strong>{item.slot === 0 ? 'A' : 'B'} · {formatPercent(item.backtest.grossReturn)}</strong><span>最大毛回撤 {formatPercent(item.backtest.maxDrawdown)}</span></button>)}</div><ResearchChart series={selected} /></> : <PagedTable<ResearchBacktest> key={query} rowKey="backtestId" dataSource={backtests.filter((item) => `${item.modelId} ${item.backtestId}`.toLowerCase().includes(query.trim().toLowerCase()))} columns={backtestColumns} rowSelection={{ preserveSelectedRowKeys: true, selectedRowKeys: slots.filter((id): id is string => Boolean(id)), onChange: (keys) => chooseComparison(keys.map(String)), getCheckboxProps: (item) => ({ disabled: selected.length >= 2 && !slots.includes(item.backtestId) }) }} locale={{ emptyText: query ? '没有匹配记录' : '尚无真实回测记录' }} />}
  </section>;

  const modelView = <section className="rw-surface">
    <div className="rw-section-head"><h2>交付选定模型</h2>{currentModel && <Button onClick={() => setTextDetail({ title: '模型合同与位置', text: `模型：${currentModel.modelId}\n模型指纹：${currentModel.artifactHash ?? '未记录'}\n信号时点：${currentModel.signalTiming}\n退出合同：${currentModel.holdingPolicy}\n标签合同：${currentModel.labelContract}\n训练比例：${currentModel.trainSplit?.join(' : ') ?? '未记录，以实际区间为准'}\n训练区间：${JSON.stringify(currentModel.trainSegments, null, 2)}\n导出目录：${core.snapshot?.exportsPath ?? '—'}` })}>查看模型合同</Button>}</div>
    {!currentModel ? empty('连接环境后读取模型配置') : <div className="rw-model-layout"><div><ModelDetails model={currentModel} /></div><div className="rw-delivery"><DownloadOutlined /><p>导出制品、策略合同与必要推理上下文，不包含本地数据库、券商密钥或全部历史行情。</p><p className="rw-caption">{currentModel.trained ? '已检测到模型文件，导出时仍由核心校验完整性与研究证据。' : '尚未训练，请先完成研究。'}</p><Button type="primary" icon={<DownloadOutlined />} disabled={disabled} loading={core.submitting} onClick={() => void submit('model-export', { model: currentModel.modelId })}>导出模型包</Button>{lastExport && <Button type="link" onClick={() => showTask(lastExport.runId)}>查看最近导出结果</Button>}<span className="rw-caption">导出不激活模型；上线仍由服务器 Web 导入。</span></div></div>}
  </section>;

  const assetsView = <section className="rw-surface"><div className="rw-section-head"><h2>已有研究资产</h2><Button onClick={() => setTextDetail({ title: '资产发现与复用', text: `当前研究根目录：${core.snapshot?.researchRoot ?? settings.projectDir}\n\n连接、手动刷新及任务结束后只读检查模型制品和历史登记，不自动搬迁数据。数据浏览首次连接自动建立本机 Parquet 索引，后续直接载入分类与文件数量；当前目录仍按操作系统实时读取，仅选中文件才读取结构与预览记录。\n\n日历范围仅表示已发现样本日历，不等于行情覆盖或数据质量通过。模型文件齐全也不等于可复用。\n执行研究时默认复用：数据核对范围与合同，模型核对制品、训练区间及比例，回测核对模型指纹、本金、区间与策略配置。不兼容则按现有流程重建；勾选强制重建时不复用。\n历史回测按登记的模型指纹展示，不自动代表同名模型的当前制品。` })}>复用规则</Button></div><PagedTable<ResearchModel> rowKey="modelId" dataSource={models} columns={[
    { title: '模型', dataIndex: 'modelId', ellipsis: true },
    { title: '制品发现', width: 180, render: (_: unknown, item: ResearchModel) => !item.missingFiles.length ? '齐全，待执行校验' : item.trained ? '制品不完整' : '未发现模型' },
    { title: '样本日历', width: 235, render: (_: unknown, item: ResearchModel) => item.preparedRange ? `${item.preparedRange.start} 至 ${item.preparedRange.end}` : '未发现' },
    { title: '历史记录', width: 100, render: (_: unknown, item: ResearchModel) => backtests.filter((record) => record.modelId === item.modelId).length },
    { title: '详情', width: 80, render: (_: unknown, item: ResearchModel) => <Button type="link" onClick={() => setTextDetail({ title: item.modelId, text: `制品目录：${item.artifactPath}\n模型指纹：${item.artifactHash ?? '未记录'}\n缺少或为空的文件：${item.missingFiles.join('、') || '未发现缺失，完整性与合同仍待执行时校验'}\n\n训练区间：\n${JSON.stringify(item.trainSegments, null, 2)}\n训练比例：${item.trainSplit?.join(' : ') ?? '未记录'}\n\n历史回测请通过底部的历史对比入口查看。` })}>查看</Button> },
  ]} locale={{ emptyText: '连接本地核心后读取已有资产' }} /><p className="rw-caption">仅列当前支持的模型；文件齐全不代表可复用或评估通过。历史数量统计最近 100 条登记。</p></section>;

  const filesView = <ParquetPreview inventory={core.inventory} settings={settings} indexStatus={core.indexStatus} indexing={core.indexing} browsing={core.browsing} connected={core.environment?.available === true} scanError={core.scanError} onBrowse={core.browseDirectory} onBuildIndex={core.buildParquetIndex} onInspect={core.inspectFile} onPreview={core.previewFile} onSettings={() => setEnvironmentOpen(true)} />;

  const dataPlanView = <section className="rw-surface"><LevelChoices value={level} onChange={setLevel} /><div className="rw-data-plan"><div><h2>{DATA_LEVELS[level].name}</h2><p>{DATA_LEVELS[level].input}</p><p>{DATA_LEVELS[level].timing}</p><div className="rw-inline-note">采集层级分别对应原始日线、5 分钟、1 分钟，不会逐级补齐；完整研究按模型组合所需数据。</div></div><div className="rw-data-actions"><Button disabled={disabled} onClick={() => setDataAction('data-collect')}>采集行情</Button><Button disabled={disabled} onClick={() => setDataAction('data-generate')}>更新派生数据</Button><Select aria-label="准备样本的模型" value={dataModel?.modelId} onChange={setModelId} placeholder="选择模型" options={models.filter((item) => item.dataLevel === level).map((item) => ({ value: item.modelId, label: item.modelId }))} /><Button disabled={disabled || !dataModel} onClick={() => setDataAction('model-prepare')}>准备研究样本</Button></div></div></section>;

  const taskView = taskOpen ? selectedRun ? <section className="rw-surface">
    <div className="rw-section-head"><Space><Button icon={<ArrowLeftOutlined />} onClick={() => setTaskOpen(false)}>返回任务</Button><h2 className="rw-ellipsis" title={taskLabel(selectedRun)}>{taskLabel(selectedRun)}</h2></Space><RunTag status={selectedRun.status} /></div>
    <div className="rw-switcher" role="group" aria-label="任务详情内容">{[{ key: 'progress', label: '执行进度' }, { key: 'parameters', label: '输入参数' }, { key: 'result', label: '执行结果' }, { key: 'logs', label: '任务日志' }].map((item) => <Button type="text" key={item.key} className={taskPanel === item.key ? 'selected' : ''} aria-pressed={taskPanel === item.key} onClick={() => setTaskPanel(item.key)}>{item.label}</Button>)}</div>
    {taskPanel === 'progress' ? <div className="rw-task-progress">
      {selectedRun.action === 'model-research' ? <>
        <ActivityProgress label="阶段进度（不估算总耗时）" completed={completedPhases} total={phases.length} active={isRunning(selectedRun.status)} failed={selectedRun.status === 'FAILED' || selectedRun.status === 'INTERRUPTED'} />
        <div className="rw-task-timeline">{phases.map((phase) => {
          const done = core.logs.some((line) => line.includes(`RESEARCH_STEP ${phase.key} DONE`));
          const started = core.logs.some((line) => line.includes(`RESEARCH_STEP ${phase.key} START`));
          return <div key={phase.key} className={done ? 'done' : started && isRunning(selectedRun.status) ? 'running' : ''}><strong>{phase.label}</strong><span>{done ? '已完成' : started && isRunning(selectedRun.status) ? '执行中' : started ? '未完成' : '未见阶段日志'}</span></div>;
        })}</div>
      </> : isRunning(selectedRun.status) ? <ActivityProgress label={`${taskLabel(selectedRun)}：${RUN_LABELS[selectedRun.status]}`} /> : <div className="rw-inline-note">{RUN_LABELS[selectedRun.status]}，可查看执行结果或任务日志。</div>}
      <Descriptions size="small" column={2} items={[{ key: 'created', label: '提交时间', children: formatTime(selectedRun.createdAt) }, { key: 'finished', label: '结束时间', children: formatTime(selectedRun.finishedAt) }]} />
      <p className="rw-caption">阶段与状态来自实际日志；无总量时仅展示活动状态。关闭窗口不停止已受理任务。</p>
      {selectedRun.error && <Button danger className="rw-task-error" onClick={() => setTextDetail({ title: '任务错误', text: selectedRun.error! })}>查看任务错误</Button>}
    </div> : taskPanel === 'parameters' ? <TextPages key={`${selectedRun.runId}:parameters`} label="输入参数" text={JSON.stringify({ runId: selectedRun.runId, requestId: selectedRun.requestId, parameters: selectedRun.parameters }, null, 2)} /> : taskPanel === 'result' ? <TextPages key={`${selectedRun.runId}:result`} label="执行结果" text={selectedRun.result == null ? '暂无执行结果' : JSON.stringify(selectedRun.result, null, 2)} /> : <TextPages key={`${selectedRun.runId}:logs`} label="任务日志" text={core.logs.join('\n') || '暂无日志输出'} />}
  </section> : <section className="rw-surface"><div className="rw-section-head"><Button icon={<ArrowLeftOutlined />} onClick={() => setTaskOpen(false)}>返回任务</Button><h2>正在读取任务详情</h2></div><div className="rw-empty">{core.detailError || '请稍候'}<div className="rw-indeterminate" role="progressbar" aria-label="正在读取任务详情"><span /></div></div></section> : <section className="rw-surface"><div className="rw-section-head"><h2>本地执行记录</h2><span className="rw-caption">不会自动重试或发起任务</span></div><PagedTable<CommandRun> rowKey="runId" dataSource={core.runs} columns={[
    { title: '任务', key: 'task', ellipsis: true, render: (_: unknown, run: CommandRun) => <Button className="rw-cell-link" type="link" onClick={() => showTask(run.runId)} title={taskLabel(run)}>{taskLabel(run)}</Button> },
    { title: '状态', dataIndex: 'status', width: 140, render: (value: RunStatus) => <RunTag status={value} /> },
    { title: '提交时间', dataIndex: 'createdAt', width: 195, ellipsis: true, render: (value: string) => formatTime(value) },
  ]} locale={{ emptyText: '尚无本地任务' }} /></section>;

  const views: Record<ResearchPage, ReactNode> = { overview: resultView, records: recordsView, files: filesView, assets: assetsView, plan: dataPlanView, delivery: modelView, tasks: taskView };
  return <div className="rw-app">
    <header className="rw-topbar">
      <div className="rw-window-title"><LineChartOutlined /><strong>T+1 研究室</strong><span>本机模型研究</span></div>
      <Space>
        <Tooltip title="数据目录与 Python 环境"><Button type="text" aria-label="数据目录与 Python 环境" icon={<SettingOutlined />} disabled={core.submitting} onClick={() => setEnvironmentOpen(true)} /></Tooltip>
        <Button type="text" aria-label={mode === 'dark' ? '切换浅色主题' : '切换深色主题'} icon={mode === 'dark' ? <SunOutlined /> : <MoonOutlined />} onClick={toggleMode} />
        <Button icon={<ReloadOutlined />} aria-label={page === 'files' ? '刷新当前目录' : '刷新研究快照'} title={page === 'files' ? '刷新当前目录' : '刷新研究快照'} loading={page === 'files' ? core.browsing : core.loading} disabled={page === 'files' ? !core.configured || core.scanning : !core.configured || core.submitting} onClick={() => void (page === 'files' ? core.browseDirectory(core.inventory?.directory ?? '') : core.refresh())} />
        <Button type="primary" icon={<PlusOutlined />} disabled={disabled} onClick={() => setWizardOpen(true)}>新建研究</Button>
      </Space>
    </header>
    <main className={`rw-main ${page === 'files' ? 'rw-main-wide' : ''}`}>
      {(core.pending || warnings.length > 0 || core.detailError || core.hasRunning) && <div className="rw-notice"><span>{core.pending ? '上次请求尚未确认，不会自动重试' : warnings.length ? `本地核心有 ${warnings.length} 项提示` : core.detailError ? '任务详情读取失败' : '本地任务执行中'}</span><Space>{core.pending ? <Button size="small" loading={core.submitting} onClick={() => void resolvePending()}>查询原请求</Button> : warnings.length || core.detailError ? <Button size="small" onClick={() => setTextDetail({ title: '本地核心提示', text: [...warnings, core.detailError].filter(Boolean).join('\n\n') })}>查看详情</Button> : <Button size="small" onClick={() => { setPage('tasks'); setTaskOpen(false); }}>查看任务</Button>}</Space></div>}
      {activities.length > 0 && <div className="rw-activity-strip">{activities.map((activity) => <ActivityProgress key={activity.kind} label={activity.label} completed={activity.completed} total={activity.total} />)}</div>}
      <div className="rw-screen" key={page}>
        <header className="rw-page-heading"><div><h1>{NAVIGATION.find((item) => item.key === page)!.label}</h1><p>{PAGE_HINTS[page]}</p></div>{(page === 'overview' || page === 'delivery') && <div className="rw-model-toolbar"><span className="rw-caption">当前模型</span>{modelSelector}</div>}</header>
        {views[page]}
      </div>
    </main>
    <div className={`rw-dock-wrap ${dockCollapsed ? 'compact' : ''}`}>
      <nav className={`rw-dock ${dockCollapsed ? 'compact' : ''}`} aria-label="研究工作区">
        {NAVIGATION.map((item) => <Tooltip key={item.key} title={item.label} placement="top"><button type="button" className={`rw-dock-button ${page === item.key ? 'active' : ''}`} aria-label={item.label} aria-current={page === item.key ? 'page' : undefined} onClick={() => setPage(item.key)}><span className="rw-dock-icon">{item.icon}</span><span className="rw-dock-label">{item.label}</span>{item.key === 'tasks' && core.hasRunning && <i className="rw-dock-task-dot" aria-label="有运行任务" />}</button></Tooltip>)}
        <Tooltip title={dockCollapsed ? '展开导航' : '收起导航'} placement="top"><button type="button" className="rw-dock-toggle" aria-label={dockCollapsed ? '展开导航' : '收起导航'} aria-expanded={!dockCollapsed} onClick={() => setDockCollapsed(!dockCollapsed)}>{dockCollapsed ? <UpOutlined /> : <DownOutlined />}</button></Tooltip>
      </nav>
    </div>
    <footer className="rw-statusbar"><button onClick={() => setEnvironmentOpen(true)}>{core.ready ? `Python ${core.environment?.pythonVersion} · ${core.environment?.ready ? '依赖已就绪' : '依赖按需安装'}` : core.loading ? '正在检测本机 Python' : '本地核心未连接'}</button><button onClick={() => setTextDetail({ title: '研究口径', text: '研究以完整买入、卖出闭环形成的毛收益评价，不扣固定费用或假设滑点。\n实盘净收益另按券商实际成交及真实费用核算，不将浮盈、持仓市值、入出金作为盈利。\n月度曲线可能含边界非完整月，最大毛回撤以回测摘要为准，不能从月末曲线反推。\n执行完成不等于模型评估通过，也不等于真实交易验证。' })}>本机研究 · 已闭环毛收益口径 · 不连接券商</button><span>快照 {formatTime(core.snapshot?.generatedAt)}</span></footer>
    <EnvironmentDrawer open={environmentOpen} onClose={() => setEnvironmentOpen(false)} settings={settings} environment={core.environment} onConnected={onConnected} />
    <ResearchWizard open={wizardOpen} onClose={() => setWizardOpen(false)} models={models} initialModel={currentModel?.modelId} submitting={core.submitting} error={core.error} onSubmit={submit} pending={Boolean(core.pending)} onFindPending={resolvePending} />
    <DataCommandDialog action={dataAction} onClose={() => setDataAction(null)} level={level} model={dataModel} submitting={core.submitting} error={core.error} onSubmit={submit} pending={Boolean(core.pending)} onFindPending={resolvePending} />
    <Modal className="rw-dialog rw-detail" title="回测记录详情" width={760} centered open={detail !== null} onCancel={() => setDetail(null)} footer={<Button onClick={() => setDetail(null)}>关闭</Button>}>
      {detail && <><div className="rw-switcher" role="group" aria-label="回测详情内容"><Button type="text" className={detailPanel === 'summary' ? 'selected' : ''} aria-pressed={detailPanel === 'summary'} onClick={() => setDetailPanel('summary')}>结果摘要</Button><Button type="text" className={detailPanel === 'contracts' ? 'selected' : ''} aria-pressed={detailPanel === 'contracts'} onClick={() => setDetailPanel('contracts')}>指纹与制品</Button></div>{detailPanel === 'summary' ? <Descriptions size="small" column={2} items={[{ key: 'return', label: '毛收益率', children: formatPercent(detail.grossReturn) }, { key: 'drawdown', label: '最大毛回撤', children: formatPercent(detail.maxDrawdown) }, { key: 'cash', label: '初始资金', children: `¥ ${formatAmount(detail.initialCash)}` }, { key: 'closed', label: '闭环交易', children: formatAmount(detail.closedTrades) }, { key: 'start', label: '测试开始', children: detail.testStart ?? '—' }, { key: 'end', label: '测试结束', children: detail.testEnd ?? '—' }, { key: 'fee', label: '固定费用 / 滑点', children: `${formatAmount(detail.orderFee)} 元 / ${formatAmount(detail.slippageBps)} bps` }, { key: 'months', label: '月度观察点', children: `${detail.monthCount}（可能含非完整月）` }]} /> : <TextPages label="回测指纹与制品" text={`回测 ID：${detail.backtestId}\n模型：${detail.modelId}\n登记状态：${detail.status}\n模型指纹：${detail.modelArtifactHash}\n策略合同：${detail.strategyContractHash}\n回测配置：${detail.backtestContractHash}\n制品位置：${detail.artifactPath}\n\n历史结果对应当时的模型指纹，不自动代表同名模型的当前制品。`} />}</>}
    </Modal>
    <Modal className="rw-dialog rw-detail" title={<Typography.Text ellipsis title={textDetail?.title}>{textDetail?.title}</Typography.Text>} width={760} centered open={textDetail !== null} onCancel={() => setTextDetail(null)} footer={<Button onClick={() => setTextDetail(null)}>关闭</Button>}><TextPages key={textDetail?.title} label={textDetail?.title ?? '详情'} text={textDetail?.text ?? ''} /></Modal>
  </div>;
}

// AI_GENERATE_END----------
