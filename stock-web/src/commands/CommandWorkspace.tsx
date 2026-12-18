// AI_GENERATE_START---

import { useCallback, useEffect, useMemo, useState } from 'react';
import { Alert, Button, Card, Col, Descriptions, Empty, Form, Input, InputNumber, Row, Select, Space, Switch, Table, Tabs, Tag, Typography } from 'antd';
import { ReloadOutlined, UploadOutlined } from '@ant-design/icons';
import { commandError, isRunning, type CommandCatalog, type CommandDefinition, type CommandRequest, type CommandRun, type CommandTransport, type ParameterValue, type RunStatus } from './contracts';
import './styles.css';

const STATUS: Record<RunStatus, { text: string; color: string }> = {
  PENDING: { text: '已接受', color: 'processing' },
  RUNNING: { text: '运行中', color: 'processing' },
  SUCCEEDED: { text: '执行完成', color: 'success' },
  PARTIAL: { text: '部分完成', color: 'warning' },
  FAILED: { text: '执行失败', color: 'error' },
  INTERRUPTED: { text: '执行中断', color: 'warning' },
};

const displayTime = (value?: string | null) => value ? new Date(value).toLocaleString('zh-CN', { hour12: false }) : '—';
const json = (value: unknown) => JSON.stringify(value, null, 2) ?? '暂无结果';
const requestId = () => {
  const bytes = crypto.getRandomValues(new Uint8Array(16));
  bytes[6] = (bytes[6] & 15) | 64;
  bytes[8] = (bytes[8] & 63) | 128;
  const value = Array.from(bytes, (byte) => byte.toString(16).padStart(2, '0')).join('');
  return `${value.slice(0, 8)}-${value.slice(8, 12)}-${value.slice(12, 16)}-${value.slice(16, 20)}-${value.slice(20)}`;
};
const readPending = (key: string): CommandRequest | null => {
  try {
    const value = JSON.parse(window.sessionStorage.getItem(key) ?? 'null') as CommandRequest | null;
    return value && typeof value.requestId === 'string' && typeof value.action === 'string' && value.parameters ? value : null;
  } catch {
    return null;
  }
};

function ParameterFields({ definition, disabled }: { definition: CommandDefinition; disabled: boolean }) {
  return definition.parameters.map((parameter) => {
    let input;
    if (parameter.options?.length) {
      input = <Select disabled={disabled} options={parameter.options.map((option) => typeof option === 'object' ? option : { value: option, label: String(option) })} />;
    } else if (parameter.type === 'boolean') {
      input = <Switch disabled={disabled} />;
    } else if (parameter.type === 'integer') {
      input = <InputNumber disabled={disabled} precision={0} style={{ width: '100%' }} />;
    } else {
      input = <Input disabled={disabled} type={parameter.type === 'date' ? 'date' : 'text'} />;
    }
    return (
      <Form.Item
        key={parameter.name}
        name={parameter.name}
        label={parameter.label}
        valuePropName={parameter.type === 'boolean' ? 'checked' : 'value'}
        rules={parameter.required && parameter.type !== 'boolean' ? [{ required: true, message: `请填写${parameter.label}` }] : []}
      >
        {input}
      </Form.Item>
    );
  });
}

export default function CommandWorkspace({ transport, local = false }: { transport: CommandTransport; local?: boolean }) {
  const [form] = Form.useForm<Record<string, ParameterValue>>();
  const [catalog, setCatalog] = useState<CommandCatalog | null>(null);
  const [action, setAction] = useState<string>();
  const [activeTab, setActiveTab] = useState('commands');
  const [runs, setRuns] = useState<CommandRun[]>([]);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [selectedRun, setSelectedRun] = useState<CommandRun | null>(null);
  const [logs, setLogs] = useState<string[]>([]);
  const [pending, setPending] = useState<CommandRequest | null>(() => readPending(transport.cacheKey));
  const [loading, setLoading] = useState(true);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState('');
  const [detailError, setDetailError] = useState('');
  const [packageFile, setPackageFile] = useState<File | null>(null);
  const [uploading, setUploading] = useState(false);
  const [uploadedPackage, setUploadedPackage] = useState<{ packageId: string; modelId?: string } | null>(null);
  const definition = catalog?.commands.find((item) => item.action === action);
  const hasRunning = useMemo(() => runs.some((run) => isRunning(run.status)), [runs]);
  const liveAction = action === 'trade-buy' || action === 'trade-sell';

  const rememberPending = (value: CommandRequest | null) => {
    setPending(value);
    if (value) window.sessionStorage.setItem(transport.cacheKey, JSON.stringify(value));
    else window.sessionStorage.removeItem(transport.cacheKey);
  };

  const refresh = useCallback(async () => {
    const response = await transport.runs();
    setRuns(response.runs);
    setSelectedId((current) => current ?? response.runs[0]?.runId ?? null);
  }, [transport]);

  useEffect(() => {
    let active = true;
    const load = async () => {
      setLoading(true);
      try {
        const [nextCatalog, nextRuns] = await Promise.all([transport.catalog(), transport.runs()]);
        if (!active) return;
        setCatalog(nextCatalog);
        setRuns(nextRuns.runs);
        setSelectedId(nextRuns.runs[0]?.runId ?? null);
        setAction((current) => pending?.action ?? current ?? nextCatalog.commands[0]?.action);
        setError('');
      } catch (failure) {
        if (active) setError(commandError(failure));
      } finally {
        if (active) setLoading(false);
      }
    };
    void load();
    return () => { active = false; };
  }, [transport]);

  useEffect(() => {
    form.resetFields();
    if (!definition) return;
    const initial = Object.fromEntries(definition.parameters.filter((item) => item.default !== undefined).map((item) => [item.name, item.default]));
    form.setFieldsValue(pending?.action === definition.action ? pending.parameters : initial);
  }, [definition, form, pending]);

  useEffect(() => {
    if (!selectedId) {
      setSelectedRun(null);
      setLogs([]);
      return;
    }
    let active = true;
    setSelectedRun(null);
    setLogs([]);
    setDetailError('');
    const load = async () => {
      try {
        const [run, snapshot] = await Promise.all([transport.run(selectedId), transport.logs(selectedId)]);
        if (!active) return;
        setSelectedRun(run);
        setLogs(snapshot.lines);
      } catch (failure) {
        if (active) setDetailError(commandError(failure));
      }
    };
    void load();
    return () => { active = false; };
  }, [selectedId, transport]);

  useEffect(() => {
    if (!hasRunning && !(selectedRun && isRunning(selectedRun.status))) return;
    let active = true;
    let timer: number | undefined;
    const poll = async () => {
      try {
        const [list, detail, snapshot] = await Promise.all([
          transport.runs(),
          selectedId ? transport.run(selectedId) : Promise.resolve(null),
          selectedId ? transport.logs(selectedId) : Promise.resolve(null),
        ]);
        if (!active) return;
        setRuns(list.runs);
        if (detail) setSelectedRun(detail);
        if (snapshot) setLogs(snapshot.lines);
        setDetailError('');
      } catch (failure) {
        if (active) setDetailError(commandError(failure));
      }
      if (active) timer = window.setTimeout(() => void poll(), 2500);
    };
    timer = window.setTimeout(() => void poll(), 2500);
    return () => { active = false; window.clearTimeout(timer); };
  }, [hasRunning, selectedId, selectedRun?.status, transport]);

  const execute = async (value: CommandRequest) => {
    setSubmitting(true);
    setError('');
    rememberPending(value);
    try {
      const run = await transport.submit(value);
      rememberPending(null);
      setRuns((current) => [run, ...current.filter((item) => item.runId !== run.runId)]);
      setSelectedId(run.runId);
      setSelectedRun(run);
      setActiveTab('runs');
    } catch (failure) {
      const status = (failure as { response?: { status?: number } } | null)?.response?.status;
      if (status && [400, 401, 403, 404, 409, 422].includes(status)) rememberPending(null);
      setError(commandError(failure));
    } finally {
      setSubmitting(false);
    }
  };

  const findPending = async () => {
    if (!pending || !transport.byRequestId) return;
    setSubmitting(true);
    setError('');
    try {
      const run = await transport.byRequestId(pending.requestId);
      rememberPending(null);
      setRuns((current) => [run, ...current.filter((item) => item.runId !== run.runId)]);
      setSelectedId(run.runId);
      setSelectedRun(run);
      setActiveTab('runs');
    } catch (failure) {
      setError(commandError(failure));
    } finally {
      setSubmitting(false);
    }
  };

  const submit = async (parameters: Record<string, ParameterValue>) => {
    if (!definition || pending || submitting) return;
    const nonEmpty = Object.fromEntries(Object.entries(parameters).filter(([, value]) => value !== undefined && value !== null && value !== ''));
    await execute({ requestId: requestId(), action: definition.action, parameters: nonEmpty });
  };

  const upload = async () => {
    if (!packageFile || !transport.upload || pending || submitting || uploading) return;
    if (!catalog?.commands.some((item) => item.action === 'model-import')) {
      setError('当前环境不支持导入模型包');
      return;
    }
    if (packageFile.size > 512 * 1024 * 1024) {
      setError('模型包不能超过 512 MiB');
      return;
    }
    setUploading(true);
    setError('');
    try {
      const result = await transport.upload(packageFile);
      setUploadedPackage(result);
      setAction('model-import');
      await execute({ requestId: requestId(), action: 'model-import', parameters: { packageId: result.packageId } });
    } catch (failure) {
      setError(commandError(failure));
    } finally {
      setUploading(false);
    }
  };

  useEffect(() => {
    if (action === 'model-import' && uploadedPackage && !pending) form.setFieldValue('packageId', uploadedPackage.packageId);
  }, [action, form, uploadedPackage, pending]);

  return (
    <div className="command-workspace">
      <Alert type="info" showIcon title={local ? '本地研究环境' : '线上业务操作'} description={local ? '只调用本地研究与数据能力，不执行真实交易。交付包需另行上传到线上控制台。' : '只执行已登记的业务命令，不接受 Shell。任务完成、券商委托终态与交易收益闭环是不同状态。'} />
      {error && <Alert type="error" showIcon title="操作未完成" description={error} />}
      {pending && <Alert type="warning" showIcon title="上一次提交结果尚未确认" description={<Space orientation="vertical"><span>请求标识：{pending.requestId}。不会自动重试；重新查询使用相同标识提交，仍属于同一次请求，若原请求未被接受则可能开始执行。</span>{transport.byRequestId && <Button loading={submitting} onClick={() => void findPending()}>仅查询原请求</Button>}<Button loading={submitting} onClick={() => void execute(pending)}>使用原标识重新提交</Button></Space>} />}
      <Tabs activeKey={activeTab} onChange={setActiveTab} items={[
        { key: 'commands', label: '业务命令', forceRender: true, children: (
          <Card title="选择业务命令" loading={loading} extra={<Tag>{catalog?.environment ?? (local ? 'local' : 'server')}</Tag>}>
            {catalog?.commands.length ? <>
              <Form.Item label="业务动作">
                <Select value={action} disabled={submitting || !!pending} onChange={setAction} options={catalog.commands.map((item) => ({ value: item.action, label: item.label }))} />
              </Form.Item>
              {liveAction && <Alert className="command-inline-alert" type="warning" showIcon title="此操作会即时执行当天真实交易流程" description="Python 将依据上海时区交易窗口和券商实时事实执行；页面不会自动重试，不提供任意价格和数量下单。" />}
              {definition && <Form form={form} layout="vertical" onFinish={(values) => void submit(values)}>
                <ParameterFields definition={definition} disabled={submitting || !!pending} />
                <Button type="primary" danger={liveAction} htmlType="submit" loading={submitting} disabled={!!pending}>{liveAction ? '立即执行真实交易流程' : '执行命令'}</Button>
              </Form>}
            </> : <Empty description="暂无可用命令；请检查 Python 环境或服务配置" />}
          </Card>
        ) },
        { key: 'runs', label: '执行记录', children: (
          <Row gutter={[16, 16]}>
            <Col xs={24} xl={12}>
              <Card title="最近执行" extra={<Button icon={<ReloadOutlined />} onClick={() => void refresh().catch((failure) => setError(commandError(failure)))}>刷新</Button>}>
            <Table<CommandRun>
              size="small"
              rowKey="runId"
              dataSource={runs}
              pagination={{ pageSize: 6, showSizeChanger: false }}
              scroll={{ x: 580 }}
              onRow={(run) => ({ onClick: () => setSelectedId(run.runId), tabIndex: 0, onKeyDown: (event) => { if (event.key === 'Enter') setSelectedId(run.runId); }, 'aria-selected': run.runId === selectedId })}
              rowClassName={(run) => run.runId === selectedId ? 'command-selected-row' : ''}
              columns={[
                { title: '动作', dataIndex: 'action', render: (value: string, run) => <Button type="link" size="small" onClick={() => setSelectedId(run.runId)}>{catalog?.commands.find((item) => item.action === value)?.label ?? value}</Button> },
                { title: '状态', dataIndex: 'status', render: (value: RunStatus) => <Tag color={STATUS[value]?.color}>{STATUS[value]?.text ?? value}</Tag> },
                { title: '开始时间', dataIndex: 'startedAt', render: (value: string | null, run) => displayTime(value ?? run.createdAt) },
              ]}
            />
              </Card>
            </Col>
            <Col xs={24} xl={12}>
          <Card title="执行详情">
            {detailError && <Alert type="error" title="任务详情读取失败" description={detailError} />}
            {selectedRun ? <Space orientation="vertical" style={{ width: '100%' }}>
              <Descriptions size="small" column={1} items={[
                { key: 'runId', label: '任务标识', children: <Typography.Text copyable>{selectedRun.runId}</Typography.Text> },
                { key: 'requestId', label: '请求标识', children: selectedRun.requestId },
                { key: 'status', label: '状态', children: <Tag color={STATUS[selectedRun.status]?.color}>{STATUS[selectedRun.status]?.text ?? selectedRun.status}</Tag> },
                { key: 'startedAt', label: '开始', children: displayTime(selectedRun.startedAt) },
                { key: 'finishedAt', label: '结束', children: displayTime(selectedRun.finishedAt) },
                { key: 'source', label: '来源', children: [selectedRun.source, selectedRun.requestedBy].filter(Boolean).join(' / ') || '—' },
              ]} />
              {selectedRun.error && <Alert type="error" title="执行说明" description={selectedRun.error} />}
              <Typography.Text strong>参数与结果</Typography.Text>
              <pre className="command-json">{json({ parameters: selectedRun.parameters, result: selectedRun.result })}</pre>
              <Typography.Text strong>任务日志</Typography.Text>
              <pre className="command-log" aria-live="polite">{logs.length ? logs.join('\n') : '暂无日志'}</pre>
            </Space> : <Empty description={selectedId ? '正在读取任务详情' : '选择一条执行记录查看结果'} />}
          </Card>
            </Col>
          </Row>
        ) },
        ...(transport.upload ? [{ key: 'package', label: '模型包交付', children: (
          <Card title="模型包交付">
            <Space orientation="vertical" style={{ width: '100%' }}>
              <Typography.Text type="secondary">仅接受可信本地研究环境导出的 ZIP；上传后提交导入任务，导入成功后为待激活状态，不会切换当前模型。</Typography.Text>
              <label className="command-file-label">选择模型包（最大 512 MiB）<input type="file" accept=".zip,application/zip" disabled={uploading || submitting || !!pending} onChange={(event) => { setPackageFile(event.target.files?.[0] ?? null); setUploadedPackage(null); }} /></label>
              <Button icon={<UploadOutlined />} disabled={!packageFile || submitting || !!pending} loading={uploading} onClick={() => void upload()}>上传并导入</Button>
              {uploadedPackage && <Alert type="info" title="模型包已上传" description={<><div>包标识：{uploadedPackage.packageId}</div><div>导入结果以执行记录为准；导入不会激活模型。</div><Button onClick={() => setActiveTab('runs')}>查看执行记录</Button></>} />}
            </Space>
          </Card>
        ) }] : []),
      ]} />
    </div>
  );
}

// AI_GENERATE_END---
