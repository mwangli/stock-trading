// AI_GENERATE_START-----

import { useEffect, useMemo, useRef, useState } from 'react';
import { Button, Empty, Input, Modal, Select, Space, Typography } from 'antd';
import { ArrowLeftOutlined, FileTextOutlined, FolderOutlined, ReloadOutlined } from '@ant-design/icons';
import { commandError } from '../commands/contracts';
import type { LocalCoreSettings } from './localBridge';
import { formatTime, type ParquetFileMetadata, type ParquetIndexStatus, type ParquetInventory, type ParquetPreviewData, type ResearchDataFile } from './types';
import { PagedTable, TextPages } from './WorkspaceViews';

type PreviewRow = { index: number; values: Record<string, unknown> };
type BrowserItem = { key: string; path: string } & ({ kind: 'directory' } | { kind: 'file'; file: ResearchDataFile });
interface ParquetPreviewProps {
  inventory: ParquetInventory | null;
  settings: LocalCoreSettings;
  indexStatus: ParquetIndexStatus | null;
  indexing: boolean;
  browsing: boolean;
  connected: boolean;
  scanError: string;
  onBrowse: (directory: string) => Promise<void>;
  onBuildIndex: () => Promise<void>;
  onInspect: (file: ResearchDataFile, verifyFrequency?: boolean) => Promise<ParquetFileMetadata>;
  onPreview: (file: ResearchDataFile, columns: string[]) => Promise<ParquetPreviewData>;
  onSettings: () => void;
}

const cellText = (value: unknown): string => typeof value === 'string' ? value : JSON.stringify(value, null, 2) ?? 'undefined';
const fileSize = (value: number) => value < 1024 ? `${value} B` : value < 1024 * 1024 ? `${(value / 1024).toFixed(1)} KiB` : `${(value / 1024 / 1024).toFixed(1)} MiB`;
const fileName = (path: string) => path.split(/[\\/]/).pop() ?? path;

export default function ParquetPreview({ inventory, settings, indexStatus, indexing, browsing, connected, scanError, onBrowse, onBuildIndex, onInspect, onPreview, onSettings }: ParquetPreviewProps) {
  const [category, setCategory] = useState('');
  const [query, setQuery] = useState('');
  const [selectedPath, setSelectedPath] = useState<string | null>(null);
  const [metadata, setMetadata] = useState<ParquetFileMetadata | null>(null);
  const [metadataLoading, setMetadataLoading] = useState(false);
  const [metadataError, setMetadataError] = useState('');
  const [previewing, setPreviewing] = useState(false);
  const [preview, setPreview] = useState<ParquetPreviewData | null>(null);
  const [previewLoading, setPreviewLoading] = useState(false);
  const [previewError, setPreviewError] = useState('');
  const [columnGroup, setColumnGroup] = useState(0);
  const [fullValue, setFullValue] = useState<{ title: string; text: string } | null>(null);
  const metadataRequest = useRef(0);
  const previewRequest = useRef(0);

  useEffect(() => {
    metadataRequest.current += 1;
    previewRequest.current += 1;
    setCategory('');
    setQuery('');
    setSelectedPath(null);
    setMetadata(null);
    setMetadataLoading(false);
    setMetadataError('');
    setPreviewing(false);
    setPreview(null);
    setPreviewLoading(false);
    setPreviewError('');
    setColumnGroup(0);
    setFullValue(null);
    return () => { metadataRequest.current += 1; previewRequest.current += 1; };
  }, [inventory?.generatedAt, inventory?.directory, settings.projectDir]);

  const allFiles = useMemo(() => inventory?.files ?? [], [inventory?.files]);
  const selected = allFiles.find((file) => file.path === selectedPath);
  useEffect(() => {
    const current = ++metadataRequest.current;
    setMetadata(null);
    setMetadataError('');
    setMetadataLoading(Boolean(selected && connected));
    if (selected && connected) {
      void onInspect(selected).then((value) => {
        if (metadataRequest.current === current) setMetadata(value);
      }).catch((failure) => {
        if (metadataRequest.current === current) setMetadataError(commandError(failure));
      }).finally(() => {
        if (metadataRequest.current === current) setMetadataLoading(false);
      });
    }
    return () => { metadataRequest.current += 1; };
  }, [selected?.path, selected?.size, selected?.modifiedNs, connected, onInspect]);

  const categories = useMemo(() => {
    const indexed = inventory?.categories ?? indexStatus?.categories;
    if (indexed) return indexed;
    const counts = new Map<string, { key: string; label: string; count: number }>();
    for (const file of allFiles) {
      const item = counts.get(file.categoryKey);
      if (item) item.count += 1;
      else counts.set(file.categoryKey, { key: file.categoryKey, label: file.categoryLabel, count: 1 });
    }
    return [...counts.values()].sort((left, right) => left.label.localeCompare(right.label, 'zh-CN'));
  }, [allFiles, indexStatus?.categories, inventory?.categories]);
  const items = useMemo<BrowserItem[]>(() => {
    const needle = query.trim().toLowerCase();
    const directories: BrowserItem[] = category ? [] : (inventory?.directories ?? []).filter((directory) => directory.path.toLowerCase().includes(needle)).map((directory) => ({ key: `directory:${directory.path}`, kind: 'directory', path: directory.path }));
    const files: BrowserItem[] = allFiles.filter((file) => (!category || file.categoryKey === category) && file.path.toLowerCase().includes(needle)).map((file) => ({ key: `file:${file.path}`, kind: 'file', path: file.path, file }));
    return [...directories, ...files];
  }, [inventory?.directories, allFiles, category, query]);
  const categoryLabel = metadata?.categoryLabel ?? selected?.categoryLabel;
  const columns = metadata?.columns ?? preview?.columns ?? selected?.columns ?? [];
  const groupCount = Math.max(1, Math.ceil(columns.length / 4));
  const group = Math.min(columnGroup, groupCount - 1);
  const rows = useMemo(() => preview?.rows.map((values, index) => ({ index, values })) ?? [], [preview]);
  const directory = inventory?.directory ?? '';
  const currentIndex = inventory?.indexStatus ?? indexStatus;
  const scope = currentIndex?.status === 'READY'
    ? `索引已就绪：全库 ${currentIndex.fileCount.toLocaleString('zh-CN')} 个 Parquet，当前目录 ${allFiles.length.toLocaleString('zh-CN')} 个文件`
    : indexing || currentIndex?.status === 'INDEXING'
      ? `正在建立索引，当前目录可直接浏览；已识别 ${currentIndex?.indexedCount.toLocaleString('zh-CN') ?? '0'} 个文件`
      : currentIndex?.status === 'FAILED'
        ? `索引更新未完成，仍可浏览当前目录；已保留上次可用分类`
        : `尚未建立索引，当前目录 ${allFiles.length.toLocaleString('zh-CN')} 个 Parquet 可直接浏览`;
  const inspectionError = metadataError || metadata?.error || selected?.error || '';

  const returnToFiles = () => {
    previewRequest.current += 1;
    setPreviewing(false);
    setPreviewLoading(false);
    setPreviewError('');
    setFullValue(null);
  };
  const changeFilter = (nextCategory: string, nextQuery: string) => {
    returnToFiles();
    setCategory(nextCategory);
    setQuery(nextQuery);
  };
  const selectFile = (file: ResearchDataFile) => {
    returnToFiles();
    if (file.path !== selectedPath) {
      setMetadata(null);
      setMetadataError('');
      setPreview(null);
    }
    setSelectedPath(file.path);
    setColumnGroup(0);
  };
  const openFile = async (file: ResearchDataFile, nextGroup = 0) => {
    const current = ++previewRequest.current;
    if (file.path !== selectedPath) { setMetadata(null); setMetadataError(''); }
    setSelectedPath(file.path);
    setPreviewing(true);
    setPreview(null);
    setPreviewLoading(true);
    setPreviewError('');
    setFullValue(null);
    try {
      const details = await onInspect(file);
      if (previewRequest.current !== current) return;
      setMetadata((previous) => previous ?? details);
      if (details.error) throw new Error(details.error);
      const availableColumns = details.columns ?? [];
      const next = Math.min(nextGroup, Math.max(0, Math.ceil(availableColumns.length / 4) - 1));
      setColumnGroup(next);
      const value = await onPreview(file, availableColumns.slice(next * 4, (next + 1) * 4).map((column) => column.name));
      if (previewRequest.current === current) setPreview(value);
    } catch (failure) {
      if (previewRequest.current === current) setPreviewError(commandError(failure));
    } finally {
      if (previewRequest.current === current) setPreviewLoading(false);
    }
  };
  const readMetadata = async (verifyFrequency = false) => {
    if (!selected) return;
    const current = ++metadataRequest.current;
    setMetadataLoading(true);
    setMetadataError('');
    try {
      const value = await onInspect(selected, verifyFrequency);
      if (metadataRequest.current === current) setMetadata(value);
    } catch (failure) {
      if (metadataRequest.current === current) setMetadataError(commandError(failure));
    } finally {
      if (metadataRequest.current === current) setMetadataLoading(false);
    }
  };
  const emptyText = browsing ? '正在读取当前目录，不检查子目录或文件内容' : indexing ? '正在建立索引，当前目录会在读取后显示' : scanError ? '目录读取或索引更新未完成，请刷新或查看错误' : query || category ? '没有匹配的目录或文件，请调整条件' : inventory ? '当前范围没有目录或 Parquet 文件' : '设置研究根目录后浏览本机文件';

  return <div className="rw-data-browser">
    <section className="rw-surface rw-data-workspace">
      <div className="rw-file-toolbar">
        <Select className="rw-file-category" aria-label="Parquet 数据分类" value={category} onChange={(value) => changeFilter(value, query)} options={[{ value: '', label: '全部目录与文件' }, ...categories.map((item) => ({ value: item.key, label: `${item.label} (${item.count.toLocaleString('zh-CN')})` }))]} />
        <Input.Search className="rw-search" aria-label="搜索当前清单" placeholder="搜索当前目录" value={query} onChange={(event) => changeFilter(category, event.target.value)} allowClear />
        <Button icon={<ReloadOutlined />} aria-label="刷新当前目录" title="刷新当前目录，不递归" loading={browsing} disabled={!settings.projectDir} onClick={() => void onBrowse(directory)} />
        <Button loading={indexing} disabled={!connected || browsing} onClick={() => void onBuildIndex()}>{currentIndex?.status === 'FAILED' ? '重新建立索引' : '检查并更新索引'}</Button>
      </div>
      <div className="rw-scan-scope">
        <Button type="text" size="small" disabled={!directory || browsing} onClick={() => void onBrowse('')}>根目录</Button>
        <Button type="text" size="small" icon={<ArrowLeftOutlined />} aria-label="返回上一级目录" disabled={!directory || browsing} onClick={() => void onBrowse(directory.split('/').slice(0, -1).join('/'))} />
        <Typography.Text ellipsis title={`${inventory?.root ?? settings.projectDir}${directory ? ` / ${directory}` : ''}`}>{directory || inventory?.root || settings.projectDir}</Typography.Text>
        <Button type="text" size="small" onClick={onSettings}>切换根目录</Button>
      </div>
      {previewing ? <>
        <div className="rw-section-head"><Button icon={<ArrowLeftOutlined />} onClick={returnToFiles}>返回文件</Button><Typography.Text className="rw-preview-path" ellipsis title={selectedPath ?? undefined}>{selectedPath ? fileName(selectedPath) : '数据预览'}</Typography.Text></div>
        {previewLoading ? <div className="rw-empty" role="status"><span>正在按需读取当前四列，最多前 100 行</span><div className="rw-indeterminate" role="progressbar" aria-label="正在读取数据，总量未知"><span /></div></div> : previewError ? <div className="rw-preview-error"><div className="rw-section-head"><h2>无法预览此文件</h2><Button disabled={!connected || !selected} onClick={() => selected && void openFile(selected, group)}>重新读取</Button></div><TextPages label="数据预览错误" text={previewError} /></div> : preview && <>
          <div className="rw-preview-summary"><span className="rw-caption">前 {preview.rows.length} 行 / 总计 {preview.rowCount.toLocaleString('zh-CN')} 行；字段 {columns.length ? group * 4 + 1 : 0}–{Math.min((group + 1) * 4, columns.length)} / {columns.length}</span><Space><Button disabled={group === 0 || !selected || !connected} onClick={() => selected && void openFile(selected, group - 1)}>上一组字段</Button><Button disabled={group + 1 >= groupCount || !selected || !connected} onClick={() => selected && void openFile(selected, group + 1)}>下一组字段</Button></Space></div>
          <PagedTable<PreviewRow> key={selectedPath} rowKey="index" dataSource={rows} columns={[
            { title: '行', dataIndex: 'index', width: 55, render: (value: number) => value + 1 },
            ...columns.slice(group * 4, (group + 1) * 4).map((column) => ({ title: <Button type="text" className="rw-cell-link" title={column.name} onClick={() => setFullValue({ title: '字段名称', text: column.name })}>{column.name}</Button>, key: column.name, ellipsis: true, render: (_: unknown, row: PreviewRow) => {
              const text = cellText(row.values[column.name]);
              return <Button type="link" className="rw-cell-link rw-data-cell" onClick={() => setFullValue({ title: `第 ${row.index + 1} 行 · ${column.name}`, text })}>{text === '' ? '（空字符串）' : text}</Button>;
            } })),
          ]} locale={{ emptyText: '文件中没有可预览的数据行' }} />
          <p className="rw-caption">仅解码当前字段组，最多前 100 行。点击单元格查看完整值。</p>
        </>}
      </> : <>
        <PagedTable<BrowserItem> key={`${directory}:${category}:${query}`} rowKey="key" loading={browsing} dataSource={items} rowClassName={(item) => item.kind === 'file' && item.path === selectedPath ? 'rw-file-selected' : ''} columns={[
          { title: '名称与最近修改', key: 'file', ellipsis: true, render: (_: unknown, item: BrowserItem) => <Button type="link" className="rw-cell-link" title={item.path} onClick={() => item.kind === 'directory' ? void onBrowse(item.path) : selectFile(item.file)}>{item.kind === 'directory' && <FolderOutlined />} {fileName(item.path)}<small>{item.kind === 'directory' ? item.path : `${item.path} · ${formatTime(item.file.modified)}`}</small></Button> },
          { title: '内部信息', key: 'category', width: 120, ellipsis: true, render: (_: unknown, item: BrowserItem) => item.kind === 'directory' ? '目录' : item.file.categoryLabel },
          { title: '大小', key: 'size', width: 80, render: (_: unknown, item: BrowserItem) => item.kind === 'directory' ? '—' : fileSize(item.file.size) },
          { title: '操作', key: 'action', width: 90, render: (_: unknown, item: BrowserItem) => item.kind === 'directory' ? <Button type="link" onClick={() => void onBrowse(item.path)}>进入目录</Button> : <Button type="link" disabled={!connected} onClick={() => void openFile(item.file)}>预览数据</Button> },
        ]} locale={{ emptyText: <div className="rw-empty"><Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description={emptyText} />{!settings.projectDir ? <Button type="primary" onClick={onSettings}>设置研究目录</Button> : null}</div> }} />
        <div className="rw-section-head"><Typography.Text className="rw-caption rw-file-summary" ellipsis title={`${scope}。分类来自已验证文件索引，文件变化后需更新索引；不代表数据覆盖率或质量通过。`}>{scope}</Typography.Text>{(scanError || currentIndex?.error) && <Button type="link" onClick={() => setFullValue({ title: '文件索引或目录读取错误', text: scanError || currentIndex?.error || '' })}>查看错误</Button>}</div>
      </>}
    </section>
    <aside className="rw-data-inspector">
      <h2>数据检查器</h2>
      {selected ? <>
        <div className="rw-inspector-file"><div className="rw-inspector-symbol"><FileTextOutlined /></div><Button type="text" className="rw-cell-link rw-inspector-path" title={selected.path} onClick={() => setFullValue({ title: '文件相对路径', text: selected.path })}>{fileName(selected.path)}</Button></div>
        <dl className="rw-inspector-meta"><div><dt>识别分类</dt><dd title={categoryLabel}>{categoryLabel}</dd></div><div><dt>文件大小</dt><dd>{fileSize(selected.size)}</dd></div><div><dt>数据行数</dt><dd>{(metadata?.rowCount ?? selected.rowCount)?.toLocaleString('zh-CN') ?? '未读取'}</dd></div><div><dt>最近修改</dt><dd title={formatTime(selected.modified)}>{formatTime(selected.modified)}</dd></div></dl>
        {metadataLoading && <span className="rw-caption" role="status">正在读取该文件的字段与行数</span>}
        {inspectionError && <Space><Button onClick={() => setFullValue({ title: '文件内部信息读取错误', text: inspectionError })}>查看错误</Button><Button disabled={!connected || metadataLoading} onClick={() => void readMetadata()}>重试读取</Button></Space>}
        {metadata || selected.columns ? <div className="rw-schema-panel"><h3>字段与类型</h3><PagedTable<ParquetPreviewData['columns'][number]> key={selected.path} rowKey="name" dataSource={columns} columns={[
          { title: '字段', dataIndex: 'name', ellipsis: true, render: (value: string) => <Button type="link" className="rw-cell-link" onClick={() => setFullValue({ title: '字段名称', text: value })}>{value}</Button> },
          { title: '类型', dataIndex: 'type', ellipsis: true, render: (value: string) => <Button type="link" className="rw-cell-link" onClick={() => setFullValue({ title: '数据类型', text: value })}>{value}</Button> },
        ]} locale={{ emptyText: inspectionError ? '字段信息不可用' : '文件中没有字段' }} /></div> : !metadataLoading && <p className="rw-caption">{!connected ? '目录浏览无需 Python；连接后读取字段与内容。' : inspectionError ? '字段信息读取失败，可重新选择此文件或刷新目录。' : '仅所选文件会读取内部信息。'}</p>}
        {(!previewing || categoryLabel?.includes('频率未核实')) && <Space>
          {!previewing && (connected ? <Button type="primary" onClick={() => void openFile(selected)}>预览数据</Button> : <Button onClick={onSettings}>连接 Python</Button>)}
          {categoryLabel?.includes('频率未核实') && <Button size="small" loading={metadataLoading} disabled={!connected} onClick={() => void readMetadata(true)}>核实频率</Button>}
        </Space>}
      </> : <div className="rw-empty"><FileTextOutlined /><p className="rw-caption">选择文件读取该文件的行数与字段；预览时只加载当前四列的前 100 行。</p></div>}
    </aside>
    <Modal className="rw-dialog rw-detail" title={<Typography.Text ellipsis title={fullValue?.title}>{fullValue?.title ?? '完整值'}</Typography.Text>} width={760} centered open={fullValue !== null} onCancel={() => setFullValue(null)} footer={<Button onClick={() => setFullValue(null)}>关闭</Button>}>
      <TextPages key={fullValue?.title} label={fullValue?.title ?? '完整值'} text={fullValue?.text ?? ''} />
    </Modal>
  </div>;
}

// AI_GENERATE_END-----
