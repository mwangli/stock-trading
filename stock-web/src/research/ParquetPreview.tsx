// AI_GENERATE_START---

import { useEffect, useMemo, useRef, useState } from 'react';
import { Button, Empty, Input, Modal, Select, Space, Typography } from 'antd';
import { ArrowLeftOutlined, FileTextOutlined, ReloadOutlined } from '@ant-design/icons';
import { commandError, invokeLocalCore, type LocalCoreSettings } from '../commands/transport';
import { formatTime, type ParquetInventory, type ParquetPreviewData, type ResearchDataFile } from './types';
import { PagedTable, TextPages } from './WorkspaceViews';

type PreviewRow = { index: number; values: Record<string, unknown> };
interface ParquetPreviewProps {
  inventory: ParquetInventory | null;
  settings: LocalCoreSettings;
  scanning: boolean;
  connected: boolean;
  scanError: string;
  onScan: () => void;
  onSettings: () => void;
}

const cellText = (value: unknown): string => typeof value === 'string' ? value : JSON.stringify(value, null, 2) ?? 'undefined';
const fileSize = (value: number) => value < 1024 ? `${value} B` : value < 1024 * 1024 ? `${(value / 1024).toFixed(1)} KiB` : `${(value / 1024 / 1024).toFixed(1)} MiB`;
const fileName = (path: string) => path.split(/[\\/]/).pop() ?? path;

export default function ParquetPreview({ inventory, settings, scanning, connected, scanError, onScan, onSettings }: ParquetPreviewProps) {
  const [category, setCategory] = useState('');
  const [query, setQuery] = useState('');
  const [selectedPath, setSelectedPath] = useState<string | null>(null);
  const [previewing, setPreviewing] = useState(false);
  const [preview, setPreview] = useState<ParquetPreviewData | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const [columnGroup, setColumnGroup] = useState(0);
  const [fullValue, setFullValue] = useState<{ title: string; text: string } | null>(null);
  const request = useRef(0);

  useEffect(() => {
    request.current += 1;
    setCategory('');
    setQuery('');
    setSelectedPath(null);
    setPreviewing(false);
    setPreview(null);
    setLoading(false);
    setError('');
    setColumnGroup(0);
    setFullValue(null);
    return () => { request.current += 1; };
  }, [inventory?.generatedAt, settings.projectDir]);

  const allFiles = useMemo(() => inventory?.files ?? [], [inventory?.files]);
  const categories = useMemo(() => {
    const counts = new Map<string, { key: string; label: string; count: number }>();
    for (const file of allFiles) {
      const item = counts.get(file.categoryKey);
      if (item) item.count += 1;
      else counts.set(file.categoryKey, { key: file.categoryKey, label: file.categoryLabel, count: 1 });
    }
    return [...counts.values()].sort((left, right) => left.label.localeCompare(right.label, 'zh-CN'));
  }, [allFiles]);
  const files = useMemo(() => allFiles.filter((file) => (!category || file.categoryKey === category) && file.path.toLowerCase().includes(query.trim().toLowerCase())), [allFiles, category, query]);
  const selected = allFiles.find((file) => file.path === selectedPath);
  const categoryLabel = preview?.categoryLabel ?? selected?.categoryLabel;
  const columns = preview?.columns ?? [];
  const groupCount = Math.max(1, Math.ceil(columns.length / 4));
  const group = Math.min(columnGroup, groupCount - 1);
  const rows = useMemo(() => preview?.rows.map((values, index) => ({ index, values })) ?? [], [preview]);

  const returnToFiles = () => {
    request.current += 1;
    setPreviewing(false);
    setLoading(false);
    setError('');
    setFullValue(null);
  };
  const changeFilter = (nextCategory: string, nextQuery: string) => {
    returnToFiles();
    setCategory(nextCategory);
    setQuery(nextQuery);
    if (selected && ((nextCategory && selected.categoryKey !== nextCategory) || !selected.path.toLowerCase().includes(nextQuery.trim().toLowerCase()))) {
      setSelectedPath(null);
      setPreview(null);
    }
  };
  const selectFile = (path: string) => {
    returnToFiles();
    if (path !== selectedPath) setPreview(null);
    setSelectedPath(path);
    setColumnGroup(0);
  };
  const openFile = async (path: string) => {
    const current = ++request.current;
    setSelectedPath(path);
    setPreviewing(true);
    setPreview(null);
    setLoading(true);
    setError('');
    setColumnGroup(0);
    setFullValue(null);
    try {
      const value = await invokeLocalCore<ParquetPreviewData>(settings, 'core_preview_parquet', { path });
      if (request.current === current) setPreview(value);
    } catch (failure) {
      if (request.current === current) setError(commandError(failure));
    } finally {
      if (request.current === current) setLoading(false);
    }
  };
  const emptyText = !connected ? '连接本机 Python 后浏览数据' : scanning ? '正在发现 Parquet 文件，清单返回后即可预览' : scanError ? '扫描未完成，请重新扫描或查看错误' : query || category ? '没有匹配的文件，请调整分类或搜索条件' : inventory ? '所选目录内未发现 Parquet 文件' : '尚未扫描数据';

  return <div className="rw-data-browser">
    <section className="rw-surface rw-data-workspace">
      <div className="rw-file-toolbar">
        <Select className="rw-file-category" aria-label="Parquet 数据分类" value={category} onChange={(value) => changeFilter(value, query)} options={[{ value: '', label: '全部分类' }, ...categories.map((item) => ({ value: item.key, label: `${item.label} (${item.count.toLocaleString('zh-CN')})` }))]} />
        <Input.Search className="rw-search" aria-label="搜索 Parquet 文件" placeholder="搜索文件名或相对路径" value={query} onChange={(event) => changeFilter(category, event.target.value)} allowClear />
        <Button icon={<ReloadOutlined />} loading={scanning} disabled={!connected} onClick={onScan}>{inventory ? '重新扫描' : '扫描数据'}</Button>
      </div>
      <div className="rw-scan-scope"><span className="rw-caption">扫描范围</span><Typography.Text ellipsis title={inventory?.root ?? settings.projectDir}>{inventory?.root ?? settings.projectDir}</Typography.Text><Button type="text" onClick={onSettings}>切换目录</Button></div>
      {previewing ? <>
        <div className="rw-section-head"><Button icon={<ArrowLeftOutlined />} onClick={returnToFiles}>返回文件</Button><Typography.Text className="rw-preview-path" ellipsis title={selectedPath ?? undefined}>{selectedPath ? fileName(selectedPath) : '数据预览'}</Typography.Text></div>
        {loading ? <div className="rw-empty" role="status"><span>正在读取数据预览，总量未知</span><div className="rw-indeterminate" role="progressbar" aria-label="正在读取数据，总量未知"><span /></div></div> : error ? <div className="rw-preview-error"><div className="rw-section-head"><h2>无法预览此文件</h2><Button disabled={!connected || !selectedPath} onClick={() => selectedPath && void openFile(selectedPath)}>重新读取</Button></div><TextPages label="数据预览错误" text={error} /></div> : preview && <>
          <div className="rw-preview-summary"><span className="rw-caption">前 {preview.rows.length} 行 / 总计 {preview.rowCount.toLocaleString('zh-CN')} 行；字段 {columns.length ? group * 4 + 1 : 0}–{Math.min((group + 1) * 4, columns.length)} / {columns.length}</span><Space><Button disabled={group === 0} onClick={() => setColumnGroup(group - 1)}>上一组字段</Button><Button disabled={group + 1 >= groupCount} onClick={() => setColumnGroup(group + 1)}>下一组字段</Button></Space></div>
          <PagedTable<PreviewRow> key={selectedPath} rowKey="index" dataSource={rows} columns={[
            { title: '行', dataIndex: 'index', width: 55, render: (value: number) => value + 1 },
            ...columns.slice(group * 4, (group + 1) * 4).map((column) => ({ title: <Button type="text" className="rw-cell-link" title={column.name} onClick={() => setFullValue({ title: '字段名称', text: column.name })}>{column.name}</Button>, key: column.name, ellipsis: true, render: (_: unknown, row: PreviewRow) => {
              const text = cellText(row.values[column.name]);
              return <Button type="link" className="rw-cell-link rw-data-cell" onClick={() => setFullValue({ title: `第 ${row.index + 1} 行 · ${column.name}`, text })}>{text === '' ? '（空字符串）' : text}</Button>;
            } })),
          ]} locale={{ emptyText: '文件中没有可预览的数据行' }} />
          <p className="rw-caption">只读预览前 100 行。点击单元格查看完整值，0、false、null 与空字符串分别保留。</p>
        </>}
      </> : <>
        <PagedTable<ResearchDataFile> key={`${category}:${query}`} rowKey="path" dataSource={files} rowClassName={(file) => file.path === selectedPath ? 'rw-file-selected' : ''} columns={[
          { title: '文件', key: 'file', ellipsis: true, render: (_: unknown, file: ResearchDataFile) => <Button type="link" className="rw-cell-link" title={file.path} onClick={() => selectFile(file.path)}>{fileName(file.path)}<small>{file.path}</small></Button> },
          { title: '识别分类', dataIndex: 'categoryLabel', width: 140, ellipsis: true },
          { title: '数据', width: 100, render: (_: unknown, file: ResearchDataFile) => <Button type="link" disabled={!connected} onClick={() => void openFile(file.path)}>预览数据</Button> },
        ]} locale={{ emptyText: <div className="rw-empty"><Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description={emptyText} />{!connected ? <Button type="primary" onClick={onSettings}>设置数据目录</Button> : !inventory && !scanning && !scanError ? <Button onClick={onScan}>扫描数据</Button> : null}</div> }} />
        <div className="rw-section-head"><p className="rw-caption">只读识别，文件分类与数量不代表覆盖率或质量通过。{inventory && ` 扫描时间 ${formatTime(inventory.generatedAt)}`}</p>{scanError && <Button type="link" onClick={() => setFullValue({ title: '扫描错误', text: scanError })}>查看扫描错误</Button>}</div>
      </>}
    </section>
    <aside className="rw-data-inspector">
      <h2>数据检查器</h2>
      {selected ? <>
        <div className="rw-inspector-file"><div className="rw-inspector-symbol"><FileTextOutlined /></div><Button type="text" className="rw-cell-link rw-inspector-path" title={selected.path} onClick={() => setFullValue({ title: '文件相对路径', text: selected.path })}>{fileName(selected.path)}</Button></div>
        <dl className="rw-inspector-meta"><div><dt>识别分类</dt><dd title={categoryLabel}>{categoryLabel}</dd></div><div><dt>文件大小</dt><dd>{fileSize(selected.size)}</dd></div><div><dt>数据行数</dt><dd>{preview ? preview.rowCount.toLocaleString('zh-CN') : selected.rowCount === null ? selected.categoryKey === 'pending' ? '未读取' : '未识别' : selected.rowCount.toLocaleString('zh-CN')}</dd></div><div><dt>最近修改</dt><dd title={formatTime(selected.modified)}>{formatTime(selected.modified)}</dd></div></dl>
        {selected.error && !preview && <Button onClick={() => setFullValue({ title: '文件识别错误', text: selected.error! })}>查看识别错误</Button>}
        {preview ? <div className="rw-schema-panel"><h3>字段与类型</h3><PagedTable<ParquetPreviewData['columns'][number]> key={selected.path} rowKey="name" dataSource={columns} columns={[
          { title: '字段', dataIndex: 'name', ellipsis: true, render: (value: string) => <Button type="link" className="rw-cell-link" onClick={() => setFullValue({ title: '字段名称', text: value })}>{value}</Button> },
          { title: '类型', dataIndex: 'type', ellipsis: true, render: (value: string) => <Button type="link" className="rw-cell-link" onClick={() => setFullValue({ title: '数据类型', text: value })}>{value}</Button> },
        ]} locale={{ emptyText: '文件中没有字段' }} /></div> : <p className="rw-caption" role="status">{loading ? '正在读取字段与类型' : error ? '预览未成功，字段信息尚不可用' : '预览后查看字段与类型'}</p>}
        {!previewing && <Button type="primary" disabled={!connected} onClick={() => void openFile(selected.path)}>预览数据</Button>}
      </> : <div className="rw-empty"><FileTextOutlined /><p className="rw-caption">选择文件查看元信息，预览后检查真实记录及字段类型。</p></div>}
    </aside>
    <Modal className="rw-dialog rw-detail" title={<Typography.Text ellipsis title={fullValue?.title}>{fullValue?.title ?? '完整值'}</Typography.Text>} width={760} centered open={fullValue !== null} onCancel={() => setFullValue(null)} footer={<Button onClick={() => setFullValue(null)}>关闭</Button>}>
      <TextPages key={fullValue?.title} label={fullValue?.title ?? '完整值'} text={fullValue?.text ?? ''} />
    </Modal>
  </div>;
}

// AI_GENERATE_END---
