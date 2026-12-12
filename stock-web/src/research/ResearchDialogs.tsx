// AI_GENERATE_START-----

import { useEffect, useState } from 'react';
import { Alert, Button, Checkbox, Descriptions, Form, Input, InputNumber, Modal, Select, Space, Steps, Typography } from 'antd';
import { commandError, type ParameterValue } from '../commands/contracts';
import { DEFAULT_RESEARCH_DIR, type CoreEnvironment, type LocalCoreSettings } from './localBridge';
import { DATA_LEVELS, type DataLevel, type ResearchModel } from './types';
import { TextPages } from './WorkspaceViews';

interface ResearchDraft {
  name: string;
  model: string;
  start: string;
  end: string;
  train: number;
  valid: number;
  test: number;
  capital: number;
  collect: boolean;
  force: boolean;
}

type SubmitCommand = (action: string, parameters: Record<string, ParameterValue>) => Promise<boolean>;

function RequestError({ error, pending, submitting, onFindPending }: { error: string; pending: boolean; submitting: boolean; onFindPending: () => Promise<void> }) {
  if (!error) return null;
  return <div className="rw-request-error">
    <div className="rw-dialog-error"><TextPages text={error} label="请求未确认受理" /></div>
    {pending && <Button loading={submitting} onClick={() => void onFindPending()}>查询原请求</Button>}
  </div>;
}

export function LevelChoices({ value, onChange }: { value: DataLevel; onChange: (value: DataLevel) => void }) {
  return <div className="rw-data-levels" role="group" aria-label="研究数据方案">{(Object.keys(DATA_LEVELS) as DataLevel[]).map((key) => <button key={key} type="button" className={`rw-level-card ${value === key ? 'selected' : ''}`} aria-pressed={value === key} onClick={() => onChange(key)}><span className="rw-level-label">{key}</span><strong className="rw-level-name">{DATA_LEVELS[key].name}</strong></button>)}</div>;
}

export function ResearchWizard({ open, onClose, models, initialModel, submitting, error, onSubmit, pending, onFindPending }: { open: boolean; onClose: () => void; models: ResearchModel[]; initialModel?: string; submitting: boolean; error: string; onSubmit: SubmitCommand; pending: boolean; onFindPending: () => Promise<void> }) {
  const [form] = Form.useForm<ResearchDraft>();
  const [step, setStep] = useState(0);
  const [level, setLevel] = useState<DataLevel>('L1');
  const draft = Form.useWatch([], { form, preserve: true }) as Partial<ResearchDraft> | undefined;
  const selected = models.find((model) => model.modelId === draft?.model);

  useEffect(() => {
    if (!open) return;
    const model = models.find((item) => item.modelId === initialModel) ?? models[0];
    const end = new Intl.DateTimeFormat('en-CA', { timeZone: 'Asia/Shanghai' }).format(new Date());
    const start = new Date(Date.UTC(Number(end.slice(0, 4)) - 5, Number(end.slice(5, 7)) - 1, Number(end.slice(8, 10)))).toISOString().slice(0, 10);
    form.resetFields();
    form.setFieldsValue({ name: `研究-${end.replaceAll('-', '')}`, model: model?.modelId, start: model?.preparedRange?.start ?? start, end: model?.preparedRange?.end ?? end, train: 70, valid: 15, test: 15, capital: 10000, collect: false, force: false });
    setLevel(model?.dataLevel ?? 'L1');
    setStep(0);
  }, [form, initialModel, models, open]);

  const next = async () => {
    try {
      const fields = step === 0 ? ['model'] : step === 1 ? ['start', 'end'] : step === 2 ? ['name', 'train', 'valid', 'test', 'capital'] : undefined;
      await form.validateFields(fields);
    } catch { return; }
    const value = form.getFieldsValue(true);
    if (step >= 2 && value.train + value.valid + value.test !== 100) {
      form.setFields([{ name: 'test', errors: ['训练、验证与测试占比合计必须为 100%'] }]);
      setStep(2);
      return;
    }
    if (step < 3) { setStep(step + 1); return; }
    const accepted = await onSubmit('model-research', { name: value.name.trim(), model: value.model, date: `${value.start}:${value.end}`, split: `${value.train}:${value.valid}:${value.test}`, capital: value.capital, collect: value.collect, force: value.force });
    if (accepted) onClose();
  };

  return <Modal className="rw-dialog rw-wizard" title="新建研究" centered width={740} open={open} onCancel={onClose} mask={{ closable: !submitting }} closable={!submitting} forceRender footer={<Space><Button onClick={onClose} disabled={submitting}>取消</Button>{step > 0 && <Button onClick={() => setStep(step - 1)} disabled={submitting}>上一步</Button>}<Button type="primary" loading={submitting} disabled={pending} onClick={() => void next()}>{step === 3 ? '开始研究' : '下一步'}</Button></Space>}>
    <Steps current={step} size="small" items={[{ title: '方案' }, { title: '数据' }, { title: '训练' }, { title: '确认' }]} className="rw-wizard-steps" />
    <Form form={form} layout="vertical" disabled={submitting} className="rw-wizard-form">
      <div hidden={step !== 0} className="rw-wizard-step">
        <LevelChoices value={level} onChange={(value) => { setLevel(value); form.setFieldValue('model', models.find((model) => model.dataLevel === value)?.modelId); }} />
        <Form.Item name="model" label="模型方案" rules={[{ required: true, message: '请选择模型方案' }]}><Select options={models.filter((model) => model.dataLevel === level).map((model) => ({ value: model.modelId, label: `${model.algorithm} / ${model.trainingObjective} / ${model.modelId}` }))} /></Form.Item>
        <div className="rw-inline-note"><p>{DATA_LEVELS[level].input}</p><p>{DATA_LEVELS[level].timing}</p></div>
      </div>
      <div hidden={step !== 1} className="rw-wizard-step">
        <div className="rw-form-grid"><Form.Item name="start" label="数据开始日期" rules={[{ required: true, message: '请选择开始日期' }]}><Input type="date" /></Form.Item><Form.Item name="end" label="数据结束日期" dependencies={['start']} rules={[{ required: true, message: '请选择结束日期' }, ({ getFieldValue }) => ({ validator: (_, value: string) => !value || !getFieldValue('start') || value > getFieldValue('start') ? Promise.resolve() : Promise.reject(new Error('结束日期必须晚于开始日期')) })]}><Input type="date" /></Form.Item></div>
        <Form.Item name="collect" valuePropName="checked"><Checkbox>先采集所需日线与分钟行情</Checkbox></Form.Item>
        <p className="rw-caption">采集可能耗时较长。不勾选时仅复用本地原始行情，缺少数据会报错，不自动补采。</p>
      </div>
      <div hidden={step !== 2} className="rw-wizard-step">
        <div className="rw-form-grid"><Form.Item name="name" label="实验名称" rules={[{ required: true, whitespace: true, message: '请输入实验名称' }, { max: 80, message: '实验名称不能超过 80 个字符' }]}><Input maxLength={80} /></Form.Item><Form.Item name="capital" label="回测初始资金（元）" rules={[{ required: true, type: 'number', min: 1, message: '请输入正整数本金' }]}><InputNumber precision={0} min={1} max={Number.MAX_SAFE_INTEGER} style={{ width: '100%' }} /></Form.Item></div>
        <div className="rw-form-grid three">{(['train', 'valid', 'test'] as const).map((key, index) => <Form.Item key={key} name={key} label={['训练集 %', '验证集 %', '测试集 %'][index]} rules={[{ required: true, type: 'number', min: 1, max: 98, message: '请输入 1 至 98 的整数' }]}><InputNumber precision={0} min={1} max={98} style={{ width: '100%' }} /></Form.Item>)}</div>
        <Form.Item name="force" valuePropName="checked"><Checkbox>重建样本并重新训练，不复用已有结果</Checkbox></Form.Item>
        <p className="rw-caption">特征：{selected?.featureSet ?? '—'}。按交易日顺序切分并隔离 T+1 标签；研究不扣固定费用与假设滑点。</p>
      </div>
      <div hidden={step !== 3} className="rw-wizard-step">
        <Descriptions column={2} size="small" items={[{ key: 'name', label: '实验名称', span: 2, children: draft?.name }, { key: 'model', label: '模型', span: 2, children: <Typography.Text ellipsis title={draft?.model}>{draft?.model}</Typography.Text> }, { key: 'date', label: '数据范围', span: 2, children: `${draft?.start ?? ''} 至 ${draft?.end ?? ''}` }, { key: 'split', label: '训练 : 验证 : 测试', children: `${draft?.train} : ${draft?.valid} : ${draft?.test}` }, { key: 'capital', label: '初始资金', children: `¥ ${draft?.capital?.toLocaleString('zh-CN') ?? '—'}` }, { key: 'collect', label: '行情来源', children: draft?.collect ? '先采集所需行情' : '复用本地行情' }, { key: 'force', label: '已有制品', children: draft?.force ? '重建并重新训练' : '允许复用' }]} />
        <Alert type="warning" showIcon title="将写入本地研究目录并更新当前模型制品" description="执行派生、准备、训练与回测；保留历史回测记录，不连接券商或执行交易。关闭界面不会停止已受理任务。" />
      </div>
    </Form>
    <RequestError error={error} pending={pending} submitting={submitting} onFindPending={onFindPending} />
  </Modal>;
}

export function EnvironmentDrawer({ open, onClose, settings, environment, onConnected }: { open: boolean; onClose: () => void; settings: LocalCoreSettings; environment: CoreEnvironment | null; onConnected: (settings: LocalCoreSettings) => void }) {
  const [form] = Form.useForm<LocalCoreSettings>();
  const [connecting, setConnecting] = useState(false);
  const [error, setError] = useState('');
  useEffect(() => { if (open) { form.setFieldsValue(settings); setError(''); } }, [form, open, settings]);
  const connect = async (value: LocalCoreSettings) => {
    const next = { projectDir: value.projectDir.trim() };
    setConnecting(true);
    setError('');
    try {
      onConnected(next);
      onClose();
    } catch (failure) { setError(commandError(failure)); } finally { setConnecting(false); }
  };
  return <Modal className="rw-dialog rw-environment" title="数据存储目录" centered width={640} open={open} onCancel={onClose} forceRender closable={!connecting} mask={{ closable: !connecting }} footer={<Space><Button onClick={onClose} disabled={connecting}>取消</Button><Button type="primary" onClick={() => form.submit()} loading={connecting}>保存并连接</Button></Space>}>
    <Form form={form} layout="vertical" onFinish={(value) => void connect(value)} disabled={connecting}>
      <Form.Item name="projectDir" label="研究根目录（绝对路径）" rules={[{ required: true, whitespace: true, message: '请输入数据存储目录' }]}><Input placeholder={DEFAULT_RESEARCH_DIR} /></Form.Item>
    </Form>
    <div className="rw-inline-note">自动发现本机 Python 并优先复用可用环境。缺少的依赖在使用相应能力时安装到该解释器的默认库，不创建应用专用环境。{environment && <p>项目版本要求：{environment.requiredPython}；当前 Python {environment.pythonVersion ?? '未发现'} · {environment.ready ? '依赖齐全' : environment.available ? '依赖按需安装' : '没有兼容环境'}</p>}</div>
    {environment && <div className="rw-environment-candidates"><TextPages label="自动发现的解释器" text={environment.interpreters.map((item) => `${item.pythonVersion} · ${item.compatible ? item.ready ? '可用' : '缺少依赖，按需安装' : '不符合项目版本要求'}\n${item.pythonExecutable}`).join('\n\n') || '尚未发现可用的 Python 安装'} /></div>}
    <p className="rw-caption">保存后立即返回，检测在后台进行。研究产物写入所选根目录的 data 子目录；数据浏览会递归扫描所选根目录内全部 Parquet。切换目录不搬迁或清除原文件，也不停止已受理任务。</p>
    {error && <div className="rw-dialog-error"><TextPages text={error} label="连接错误" /></div>}
  </Modal>;
}

export function DataCommandDialog({ action, onClose, level, model, submitting, error, onSubmit, pending, onFindPending }: { action: 'data-collect' | 'data-generate' | 'model-prepare' | null; onClose: () => void; level: DataLevel; model?: ResearchModel; submitting: boolean; error: string; onSubmit: SubmitCommand; pending: boolean; onFindPending: () => Promise<void> }) {
  const [form] = Form.useForm<{ start: string; end: string; frequency: number }>();
  useEffect(() => {
    if (!action) return;
    const today = new Intl.DateTimeFormat('en-CA', { timeZone: 'Asia/Shanghai' }).format(new Date());
    form.resetFields();
    form.setFieldsValue({ start: model?.preparedRange?.start ?? today, end: model?.preparedRange?.end ?? today, frequency: Number(level.slice(1)) });
  }, [action, form, level, model]);
  const submit = async () => {
    let value;
    try { value = await form.validateFields(); } catch { return; }
    if (!action || (action === 'model-prepare' && !model)) return;
    const parameters: Record<string, ParameterValue> = { date: `${value.start}:${value.end}` };
    if (action === 'model-prepare') parameters.model = model!.modelId;
    else parameters.level = value.frequency;
    if (await onSubmit(action, parameters)) onClose();
  };
  return <Modal className="rw-dialog rw-data-command" title={action === 'data-collect' ? '采集行情' : action === 'data-generate' ? '更新派生数据' : '准备研究样本'} centered width={620} open={action !== null} onCancel={onClose} forceRender mask={{ closable: !submitting }} closable={!submitting} onOk={() => void submit()} confirmLoading={submitting} okButtonProps={{ disabled: pending }} okText="开始执行" cancelText="取消">
    <Form form={form} layout="vertical" disabled={submitting}>
      {action !== 'model-prepare' && <Form.Item name="frequency" label={action === 'data-collect' ? '采集内容' : '派生内容'} rules={[{ required: true }]}><Select options={[{ value: 1, label: action === 'data-collect' ? '日线行情（采集层级 1）' : '日线派生（层级 1）' }, { value: 2, label: action === 'data-collect' ? '5 分钟行情（采集层级 2）' : '日线与 5 分钟摘要（层级 2）' }, { value: 3, label: action === 'data-collect' ? '1 分钟行情（采集层级 3）' : '日线与 1 分钟摘要（层级 3）' }]} /></Form.Item>}
      {action === 'model-prepare' && <Typography.Paragraph ellipsis={{ rows: 1, tooltip: model?.modelId }}>{model?.modelId ?? '请先选择模型'}</Typography.Paragraph>}
      <div className="rw-form-grid"><Form.Item name="start" label="开始日期" rules={[{ required: true, message: '请选择开始日期' }]}><Input type="date" /></Form.Item><Form.Item name="end" label="结束日期" dependencies={['start']} rules={[{ required: true, message: '请选择结束日期' }, ({ getFieldValue }) => ({ validator: (_, value: string) => !value || value >= getFieldValue('start') ? Promise.resolve() : Promise.reject(new Error('结束日期不得早于开始日期')) })]}><Input type="date" /></Form.Item></div>
    </Form>
    <Alert type="info" showIcon title={action === 'data-collect' ? '将连接行情数据源并写入本机' : '将复用本地行情并写入研究制品'} description="采集频率不等于研究方案。此操作不交易，也不自动启动训练或回测。" />
    <RequestError error={error} pending={pending} submitting={submitting} onFindPending={onFindPending} />
  </Modal>;
}

// AI_GENERATE_END-----
