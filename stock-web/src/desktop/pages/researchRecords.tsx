// AI_GENERATE_START-

import React, { useCallback, useEffect, useRef, useState } from 'react';
import { Alert, Button, Card, Descriptions, Drawer, Empty, Input, Modal, Space, Spin, Table } from 'antd';
import type { ColumnsType } from 'antd/es/table';
import request from '@shared/utils/request';
import { getApiErrorMessage, readApiData, type ApiResponse } from '@shared/utils/api';
import { formatDateTime } from '@shared/utils/dateTime';
import { usePageHeader } from '../layouts/PageHeaderContext';

interface ResearchRecord {
  research_id: string;
  topic: string;
  model_id?: string | null;
  status?: string | null;
  decision?: string | null;
  conclusion?: string | null;
  created_at?: string | null;
  artifact_path?: string | null;
  config?: Record<string, unknown> | null;
  summary?: Record<string, unknown> | null;
  results?: Record<string, unknown>[] | null;
}

interface ResearchList {
  count: number;
  total: number;
  items: ResearchRecord[];
}

const renderValue = (value: unknown): React.ReactNode => {
  if (value === null || value === undefined || value === '') return '未知';
  if (typeof value === 'string' || typeof value === 'number' || typeof value === 'boolean') return String(value);
  return <pre style={{ margin: 0, whiteSpace: 'pre-wrap', overflowWrap: 'anywhere' }}>{JSON.stringify(value, null, 2)}</pre>;
};

const ResearchRecords: React.FC = () => {
  const [keyword, setKeyword] = useState('');
  const [query, setQuery] = useState('');
  const [records, setRecords] = useState<ResearchRecord[]>([]);
  const [page, setPage] = useState(1);
  const [total, setTotal] = useState(0);
  const [importing, setImporting] = useState(false);
  const [importMessage, setImportMessage] = useState<string | null>(null);
  const [importError, setImportError] = useState<string | null>(null);
  const fileInput = useRef<HTMLInputElement>(null);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [detail, setDetail] = useState<ResearchRecord | null>(null);
  const [detailLoading, setDetailLoading] = useState(false);
  const [detailError, setDetailError] = useState<string | null>(null);
  const listRequest = useRef(0);
  usePageHeader('查询研究结论、证据范围与历史回测摘要');

  const loadRecords = useCallback(async () => {
    const requestId = ++listRequest.current;
    setLoading(true);
    setLoadError(null);
    try {
      const response = await request.get<unknown, ApiResponse<ResearchList>>('/research/list', {
        params: { keyword: query || undefined, limit: 20, offset: (page - 1) * 20 },
      });
      const result = readApiData(response, '研究记录读取失败');
      if (!result || !Array.isArray(result.items)) throw new Error('研究记录数据格式不正确');
      if (requestId === listRequest.current) {
        setRecords(result.items);
        setTotal(result.total);
      }
    } catch (error) {
      if (requestId === listRequest.current) {
        setRecords([]);
        setLoadError(getApiErrorMessage(error, '研究记录读取失败'));
      }
    } finally {
      if (requestId === listRequest.current) setLoading(false);
    }
  }, [query, page]);

  useEffect(() => {
    void loadRecords();
    return () => { listRequest.current += 1; };
  }, [loadRecords]);

  useEffect(() => {
    if (!selectedId) return undefined;
    let active = true;
    setDetail(null);
    setDetailError(null);
    setDetailLoading(true);
    const loadDetail = async () => {
      try {
        const response = await request.get<unknown, ApiResponse<ResearchRecord>>(`/research/${encodeURIComponent(selectedId)}`);
        const result = readApiData(response, '研究详情读取失败');
        if (active) setDetail(result);
      } catch (error) {
        if (active) setDetailError(getApiErrorMessage(error, '研究详情读取失败'));
      } finally {
        if (active) setDetailLoading(false);
      }
    };
    void loadDetail();
    return () => { active = false; };
  }, [selectedId]);

  const prepareImport = async (file: File) => {
    setImportMessage(null);
    setImportError(null);
    try {
      if (file.size > 20 * 1024 * 1024) throw new Error('摘要文件不能超过 20 MiB');
      const payload: unknown = JSON.parse(await file.text());
      if (!payload || typeof payload !== 'object' || !('records' in payload) || !Array.isArray(payload.records) || !payload.records.length) {
        throw new Error('文件中没有可导入的研究摘要');
      }
      const records: unknown[] = payload.records;
      const errors = 'errors' in payload && Array.isArray(payload.errors) ? payload.errors.length : 0;
      Modal.confirm({
        title: '导入研究摘要',
        content: `将向服务器登记 ${records.length} 条摘要，${errors} 个源文件未能读取。不会上传模型或行情文件；相同记录重复提交不会覆盖。`,
        okText: '确认导入',
        cancelText: '取消',
        onOk: async () => {
          setImporting(true);
          let inserted = 0;
          let reused = 0;
          try {
            for (let index = 0; index < records.length; index += 20) {
              const batch = records.slice(index, index + 20);
              if (new TextEncoder().encode(JSON.stringify({ records: batch })).length > 1_048_576) {
                throw new Error('单批摘要超过 1 MiB，请缩小文件后重试');
              }
              const response = await request.post<unknown, ApiResponse<{ inserted: number; reused: number }>>('/research/import', { records: batch });
              const result = readApiData(response, '研究摘要导入失败');
              inserted += result.inserted;
              reused += result.reused;
            }
            setImportMessage(`已新增 ${inserted} 条，已存在 ${reused} 条；未能读取 ${errors} 个源文件。`);
          } catch (error) {
            setImportError(`已确认新增 ${inserted} 条、已存在 ${reused} 条；${getApiErrorMessage(error, '请检查后重试')}`);
          } finally {
            setImporting(false);
            setPage(1);
            void loadRecords();
          }
        },
      });
    } catch (error) {
      setImportError(getApiErrorMessage(error, '无法读取摘要文件'));
    }
  };

  const columns: ColumnsType<ResearchRecord> = [
    {
      title: '研究主题', dataIndex: 'topic', key: 'topic',
      render: (value: string, record) => <Button type="link" style={{ paddingInline: 0 }} onClick={() => setSelectedId(record.research_id)}>{value || '未知'}</Button>,
    },
    { title: '模型', dataIndex: 'model_id', key: 'model_id', render: renderValue },
    { title: '记录状态', dataIndex: 'status', key: 'status', render: renderValue },
    { title: '结论', dataIndex: 'conclusion', key: 'conclusion', ellipsis: true, render: renderValue },
    { title: '登记时间', dataIndex: 'created_at', key: 'created_at', render: (value: string | null) => value ? formatDateTime(value) : '未知' },
  ];
  const config = detail?.config ?? {};
  const summary = detail?.summary ?? {};

  return (
    <div className="app-page">
      <Card className="surface-card" title="研究记录" extra={<><input ref={fileInput} type="file" accept="application/json,.json" hidden onChange={(event) => { const file = event.target.files?.[0]; event.target.value = ''; if (file) void prepareImport(file); }} /><Button loading={importing} onClick={() => fileInput.current?.click()}>导入研究摘要</Button></>}>
        <Space.Compact style={{ width: 'min(100%, 420px)', marginBottom: 16 }}>
          <Input
            aria-label="搜索研究记录"
            placeholder="搜索主题、模型、标签或结论"
            value={keyword}
            onChange={(event) => setKeyword(event.target.value)}
            onPressEnter={() => { setPage(1); setQuery(keyword.trim()); }}
            allowClear
          />
          <Button type="primary" onClick={() => { setPage(1); setQuery(keyword.trim()); }}>搜索</Button>
        </Space.Compact>
        {importMessage && <Alert type="success" showIcon message={importMessage} style={{ marginBottom: 16 }} />}
        {importError && <Alert type="error" showIcon message="研究摘要导入未完成" description={importError} style={{ marginBottom: 16 }} />}
        {loadError && <Alert type="error" showIcon message="无法读取研究记录" description={loadError} action={<Button onClick={() => void loadRecords()}>重试</Button>} style={{ marginBottom: 16 }} />}
        {!loadError && <Table<ResearchRecord>
          rowKey="research_id"
          columns={columns}
          dataSource={records}
          loading={loading}
          pagination={{ current: page, pageSize: 20, total, showSizeChanger: false, onChange: setPage }}
          scroll={{ x: 760 }}
          locale={{ emptyText: <Empty description={query ? '没有匹配的研究记录' : '暂无研究记录'} /> }}
        />}
      </Card>
      <Drawer title="研究详情" open={selectedId !== null} onClose={() => setSelectedId(null)} width="min(720px, 100vw)">
        {detailLoading && <Spin tip="正在读取研究详情"><div style={{ minHeight: 100 }} /></Spin>}
        {detailError && <Alert type="error" showIcon message="无法读取研究详情" description={detailError} />}
        {detail && !detailLoading && (
          <Space direction="vertical" size="large" style={{ width: '100%' }}>
            <Descriptions title={detail.topic || '研究记录'} bordered column={1} size="small">
              <Descriptions.Item label="研究 ID">{renderValue(detail.research_id)}</Descriptions.Item>
              <Descriptions.Item label="模型">{renderValue(detail.model_id)}</Descriptions.Item>
              <Descriptions.Item label="状态">{renderValue(detail.status)}</Descriptions.Item>
              <Descriptions.Item label="证据等级">{renderValue(config.evidenceLevel)}</Descriptions.Item>
              <Descriptions.Item label="研究日期">{renderValue(config.researchDate)}</Descriptions.Item>
              <Descriptions.Item label="标签">{renderValue(config.label)}</Descriptions.Item>
              <Descriptions.Item label="交易时间合同">{renderValue(config.timeContract ?? config.researchContract)}</Descriptions.Item>
              <Descriptions.Item label="数据与切分">{renderValue(config.data)}</Descriptions.Item>
              <Descriptions.Item label="研究结论">{renderValue(detail.conclusion ?? config.conclusion)}</Descriptions.Item>
              <Descriptions.Item label="本地制品位置（仅供定位）">{renderValue(config.artifacts ?? detail.artifact_path)}</Descriptions.Item>
            </Descriptions>
            <Alert type="info" showIcon message="研究评价和回测属于历史研究证据，不代表真实交易收益。" />
            <Descriptions title="研究摘要" bordered column={1} size="small">
              <Descriptions.Item label="指标与结果">{Object.keys(summary).length ? renderValue(summary) : '未知'}</Descriptions.Item>
              <Descriptions.Item label="分段结果">{detail.results?.length ? renderValue(detail.results) : '未知'}</Descriptions.Item>
            </Descriptions>
            <Descriptions title="研究配置" bordered column={1} size="small">
              <Descriptions.Item label="配置与来源">{Object.keys(config).length ? renderValue(config) : '未知'}</Descriptions.Item>
            </Descriptions>
          </Space>
        )}
      </Drawer>
    </div>
  );
};

export default ResearchRecords;
// AI_GENERATE_END-
