// AI_GENERATE_START---

import { useMemo, useState } from 'react';
import { Empty, Segmented } from 'antd';
import ReactECharts from 'echarts-for-react';
import type { EChartsOption } from 'echarts';
import { useAppTheme } from '../theme/AppThemeProvider';
import { formatPercent, type ResearchBacktest } from './types';
import { PagedTable } from './WorkspaceViews';

interface ChartSeries {
  backtest: ResearchBacktest;
  label: string;
  slot: number;
}

export default function ResearchChart({ series }: { series: ChartSeries[] }) {
  const { mode } = useAppTheme();
  const [view, setView] = useState<'chart' | 'table'>('chart');
  const colors = useMemo(() => mode === 'dark' ? ['#338ced', '#e76624'] : ['#257de0', '#f47230'], [mode]);
  const dates = useMemo(() => {
    const observed = [...new Set(series.flatMap((item) => item.backtest.grossCurve.map((point) => point.date)))].sort();
    if (!observed.length) return [];
    const [firstYear, firstMonth] = observed[0].split('-').map(Number);
    const [lastYear, lastMonth] = observed[observed.length - 1].split('-').map(Number);
    const months: string[] = [];
    for (let index = firstYear * 12 + firstMonth - 1; index <= lastYear * 12 + lastMonth - 1; index += 1) {
      months.push(`${Math.floor(index / 12)}-${String(index % 12 + 1).padStart(2, '0')}`);
    }
    return months;
  }, [series]);
  const values = useMemo(() => series.map((item) => new Map(item.backtest.grossCurve.map((point) => [point.date, point.return]))), [series]);
  const option = useMemo<EChartsOption>(() => {
    const text = mode === 'dark' ? '#aab8ce' : '#63728a';
    const ink = mode === 'dark' ? '#e7edf7' : '#24334b';
    const grid = mode === 'dark' ? '#37465d' : '#e1e7f0';
    return {
      animation: false,
      aria: { enabled: true, description: '基于真实回测月末已实现毛本金归一化的累计毛收益。可切换数据表查看每个观察点。' },
      textStyle: { fontFamily: 'Microsoft YaHei UI, Microsoft YaHei, Segoe UI, sans-serif', fontSize: 11 },
      grid: { left: 15, right: '21%', top: 26, bottom: 24, containLabel: true },
      tooltip: { trigger: 'axis', renderMode: 'richText', valueFormatter: (value) => typeof value === 'number' ? formatPercent(value) : '—', axisPointer: { type: 'line' } },
      xAxis: { type: 'category', data: dates, boundaryGap: false, axisLine: { lineStyle: { color: grid } }, axisTick: { show: false }, axisLabel: { color: text, fontSize: 11, hideOverlap: true } },
      yAxis: { type: 'value', axisLabel: { color: text, fontSize: 11, formatter: (value: number) => `${(value * 100).toFixed(0)}%` }, splitLine: { lineStyle: { color: grid } } },
      series: series.map((item, index) => ({
        type: 'line',
        name: item.label,
        data: dates.map((date) => values[index].get(date) ?? null),
        connectNulls: false,
        showSymbol: false,
        symbolSize: 8,
        lineStyle: { width: 2, type: item.slot === 1 ? 'dashed' : 'solid', color: colors[item.slot] },
        itemStyle: { color: colors[item.slot], borderWidth: 2, borderColor: mode === 'dark' ? '#202b3b' : '#ffffff' },
        endLabel: { show: true, color: ink, fontSize: 11, formatter: (params) => `${item.slot === 0 ? 'A' : 'B'}\n${typeof params.value === 'number' ? formatPercent(params.value) : '—'}` },
        labelLayout: { moveOverlap: 'shiftY' },
        emphasis: { focus: 'series' },
      })),
    };
  }, [colors, dates, mode, series, values]);

  return <div className="rw-chart">
    <div className="rw-chart-toolbar"><strong>月末累计毛收益</strong><Segmented<'chart' | 'table'> size="small" aria-label="收益显示方式" value={view} options={[{ label: '曲线', value: 'chart' }, { label: '数据表', value: 'table' }]} onChange={setView} /></div>
    <div className="rw-chart-legend">{series.map((item) => <span key={item.backtest.backtestId} title={`${item.label} / ${item.backtest.backtestId}`}><i className={`rw-swatch ${item.slot === 1 ? 'b' : ''}`} />{item.slot === 0 ? 'A' : 'B'} · {item.backtest.modelId}</span>)}</div>
    {!dates.length ? <Empty description="尚无已实现毛本金序列" /> : view === 'chart' ? <div className="rw-chart-plot"><ReactECharts option={option} style={{ height: '100%', width: '100%' }} notMerge /></div> : <PagedTable<Record<string, string | number | null>> rowKey="date" dataSource={dates.map((date) => Object.fromEntries([['date', date], ...series.map((item, index) => [item.backtest.backtestId, values[index].get(date) ?? null])]))} columns={[{ title: '月份', dataIndex: 'date' }, ...series.map((item) => ({ title: `${item.slot === 0 ? 'A' : 'B'} · ${item.backtest.modelId}`, ellipsis: true, dataIndex: item.backtest.backtestId, render: (value: number | null) => formatPercent(value) }))]} />}
    <p className="rw-chart-note">按月末已闭环毛本金归一化；缺失月不补值。最大毛回撤以回测摘要为准。</p>
  </div>;
}

// AI_GENERATE_END---
