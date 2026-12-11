// AI_GENERATE_START-

import { useLayoutEffect, useMemo, useRef, useState } from 'react';
import { Pagination, Table, Typography, type TableProps } from 'antd';

function useBounds() {
  const ref = useRef<HTMLDivElement>(null);
  const [bounds, setBounds] = useState({ width: 0, height: 0 });
  useLayoutEffect(() => {
    const node = ref.current;
    if (!node) return;
    const observer = new ResizeObserver(([entry]) => setBounds({ width: entry.contentRect.width, height: entry.contentRect.height }));
    observer.observe(node);
    return () => observer.disconnect();
  }, []);
  return { ref, ...bounds };
}

export function PagedTable<T extends object>({ dataSource = [], ...props }: Omit<TableProps<T>, 'pagination' | 'scroll'>) {
  const { ref, height } = useBounds();
  const [page, setPage] = useState(1);
  const pageSize = Math.max(1, Math.floor((height - 94) / 56));
  const current = Math.min(page, Math.max(1, Math.ceil(dataSource.length / pageSize)));
  return <div className="rw-paged-table" ref={ref}>
    <Table<T> {...props} tableLayout="fixed" size="small" pagination={false} dataSource={dataSource.slice((current - 1) * pageSize, current * pageSize)} />
    <div className="rw-pager"><span>共 {dataSource.length} 条</span><Pagination size="small" simple current={current} pageSize={pageSize} total={dataSource.length} showSizeChanger={false} onChange={setPage} /></div>
  </div>;
}

export function TextPages({ text, label }: { text: string; label: string }) {
  const { ref, width, height } = useBounds();
  const [page, setPage] = useState(1);
  const lines = useMemo(() => {
    const context = document.createElement('canvas').getContext('2d')!;
    context.font = '12px Consolas, "Microsoft YaHei", monospace';
    const available = Math.max(12, width - 24);
    return text.split('\n').flatMap((line) => {
      const parts: string[] = [];
      let rest = line.replaceAll('\t', '  ');
      while (rest && context.measureText(rest).width > available) {
        let low = 1;
        let high = rest.length;
        while (low < high) {
          const middle = Math.ceil((low + high) / 2);
          if (context.measureText(rest.slice(0, middle)).width <= available) low = middle;
          else high = middle - 1;
        }
        parts.push(rest.slice(0, low));
        rest = rest.slice(low);
      }
      return [...parts, rest];
    });
  }, [text, width]);
  const pageSize = Math.max(1, Math.floor((height - 24) / 20));
  const current = Math.min(page, Math.max(1, Math.ceil(lines.length / pageSize)));
  return <div className="rw-text-pages">
    <div ref={ref} className="rw-text-body"><pre aria-label={label}>{lines.slice((current - 1) * pageSize, current * pageSize).join('\n')}</pre></div>
    <div className="rw-pager"><Typography.Text copyable={{ text }}>复制全文</Typography.Text><Pagination size="small" simple current={current} pageSize={pageSize} total={lines.length} showSizeChanger={false} onChange={setPage} /></div>
  </div>;
}

// AI_GENERATE_END-
