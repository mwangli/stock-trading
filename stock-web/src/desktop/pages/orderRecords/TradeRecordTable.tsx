// AI_GENERATE_START -----
import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import dayjs from 'dayjs';
import { Button, DatePicker, Empty, Input, Pagination, Space, Spin, Table, Typography } from 'antd';
import type { ColumnsType } from 'antd/es/table';
import { SearchOutlined } from '@ant-design/icons';
import request from '@shared/utils/request';
import type { ApiResponse } from '@shared/utils/api';
import { formatDateTime } from '@shared/utils/dateTime';
import { localizedText } from '@shared/utils/localizedText';
import { useTranslation } from 'react-i18next';
import StockDetailDrawer, { type StockDetailSelection } from '../../components/StockDetailDrawer';

const { Text } = Typography;

interface TradeRecord {
  tradeKey: string;
  stockCode: string;
  stockName: string;
  buyTime: string;
  firstSellTime?: string;
  lastSellTime?: string;
  buyQuantity: number;
  soldQuantity: number;
  remainingQuantity: number;
  buyPrice: number;
  averageSellPrice?: number;
  buyAmount: number;
  sellAmount?: number;
  totalFee?: number;
  grossProfit: number;
  netProfit: number;
  grossReturnRate: number;
  returnRate: number;
  holdingDays?: number;
  dailyReturnRate: number;
  grossDailyReturnRate: number;
}

interface TradeFilters {
  keyword: string;
  startDate: string;
  endDate: string;
}

interface PageState {
  current: number;
  pageSize: number;
  total: number;
}

const formatLocalDate = (date: Date) => {
  const year = date.getFullYear();
  const month = String(date.getMonth() + 1).padStart(2, '0');
  const day = String(date.getDate()).padStart(2, '0');
  return `${year}-${month}-${day}`;
};

const DATE_FORMAT = 'YYYY-MM-DD';
const MOBILE_MEDIA_QUERY = '(max-width: 991px)';

const buildDefaultFilters = (): TradeFilters => {
  const endDate = new Date();
  const startDate = new Date(endDate);
  startDate.setFullYear(startDate.getFullYear() - 5);
  return {
    keyword: '',
    startDate: formatLocalDate(startDate),
    endDate: formatLocalDate(endDate),
  };
};

const money = (value?: number) => value == null ? '-' : `¥${Number(value).toFixed(2)}`;
const timestamp = (value?: string) => {
  const parsed = value ? Date.parse(value) : Number.NaN;
  return Number.isFinite(parsed) ? parsed : 0;
};
const percent = (value?: number) => value == null ? '-' : `${(Number(value) * 100).toFixed(2)}%`;
const days = (value?: number) => value == null ? '-' : `${Math.trunc(Number(value))} 天`;
const compactDateTime = (value?: string) => value && dayjs(value).isValid()
  ? dayjs(value).format('MM-DD HH:mm')
  : '-';
const dailyReturn = (returnRate: number, holdingDays?: number) => {
  if (!holdingDays || holdingDays <= 0 || returnRate <= -1) return returnRate;
  return Math.pow(1 + returnRate, 1 / holdingDays) - 1;
};

const TradeRecordTable: React.FC = () => {
  const { t } = useTranslation();
  const defaultFilters = useMemo(buildDefaultFilters, []);
  const [draftFilters, setDraftFilters] = useState<TradeFilters>(defaultFilters);
  const [filters, setFilters] = useState<TradeFilters>(defaultFilters);
  const [records, setRecords] = useState<TradeRecord[]>([]);
  const [allRecords, setAllRecords] = useState<TradeRecord[]>([]);
  const [page, setPage] = useState<PageState>({ current: 1, pageSize: 10, total: 0 });
  const [loading, setLoading] = useState(false);
  const [loadingMore, setLoadingMore] = useState(false);
  const [isMobile, setIsMobile] = useState(() => (
    typeof window !== 'undefined' && window.matchMedia(MOBILE_MEDIA_QUERY).matches
  ));
  const [, setError] = useState<string | null>(null);
  const [detailStock, setDetailStock] = useState<StockDetailSelection | null>(null);
  const loadMoreTriggerRef = useRef<HTMLDivElement | null>(null);
  const loadingMoreRef = useRef(false);
  const mobileLoadedPageRef = useRef(1);

  const loadRecords = useCallback(async (targetPage: number, append: boolean) => {
    if (append) {
      setLoadingMore(true);
    } else {
      setLoading(true);
    }
    setError(null);
    try {
      const response = await request.get('/trading/trades', {
        params: { limit: 500 },
      }) as ApiResponse<Array<Record<string, unknown>>>;
      if (!response.success) {
        throw new Error(response.message || '交易记录读取失败');
      }
      const keyword = filters.keyword.toLowerCase();
      const mappedRecords: TradeRecord[] = (response.data ?? []).map((item) => {
        const quantity = Number(item.quantity ?? 0);
        const buyTime = String(item.buy_time ?? item.buy_date ?? '');
        const sellTime = String(item.sell_time ?? item.sell_date ?? '') || undefined;
        const netReturn = Number(item.net_return ?? 0);
        const grossReturn = Number(item.gross_return ?? 0);
        const holdingDays = item.holding_days == null
          ? undefined
          : Math.max(0, Math.trunc(Number(item.holding_days)));
        return {
          tradeKey: String(item.trade_key ?? `${item.buy_order_id ?? ''}:${item.sell_order_id ?? ''}`),
          stockCode: String(item.instrument ?? ''),
          stockName: String(item.stock_name ?? ''),
          buyTime,
          firstSellTime: sellTime,
          lastSellTime: sellTime,
          buyQuantity: quantity,
          soldQuantity: sellTime ? quantity : 0,
          remainingQuantity: sellTime ? 0 : quantity,
          buyPrice: Number(item.buy_price ?? 0),
          averageSellPrice: item.sell_price == null ? undefined : Number(item.sell_price),
          buyAmount: Number(item.cost_basis ?? 0),
          sellAmount: item.sell_amount == null ? undefined : Number(item.sell_amount),
          totalFee: sellTime ? Number(item.buy_fee ?? 0) + Number(item.sell_fee ?? 0) : undefined,
          grossProfit: Number(item.gross_profit ?? 0),
          netProfit: Number(item.net_profit ?? 0),
          grossReturnRate: grossReturn,
          returnRate: netReturn,
          holdingDays,
          dailyReturnRate: dailyReturn(netReturn, holdingDays),
          grossDailyReturnRate: dailyReturn(grossReturn, holdingDays),
        };
      });
      const filteredRecords = mappedRecords.filter((item) => {
        const matchesKeyword = !keyword
          || item.stockCode.toLowerCase().includes(keyword)
          || item.stockName.toLowerCase().includes(keyword);
        const recordDate = (item.lastSellTime ?? item.buyTime).slice(0, 10);
        const matchesStart = !filters.startDate || recordDate >= filters.startDate;
        const matchesEnd = !filters.endDate || recordDate <= filters.endDate;
        return matchesKeyword && matchesStart && matchesEnd;
      }).sort((left, right) => (
        timestamp(right.lastSellTime ?? right.buyTime) - timestamp(left.lastSellTime ?? left.buyTime)
      ));
      const offset = (targetPage - 1) * page.pageSize;
      const nextRecords = filteredRecords.slice(offset, offset + page.pageSize);
      setAllRecords(filteredRecords);
      setRecords((current) => append ? [...current, ...nextRecords] : nextRecords);
      mobileLoadedPageRef.current = append ? targetPage : 1;
      setPage((current) => ({ ...current, total: filteredRecords.length }));
    } catch (cause) {
      if (!append) {
        setRecords([]);
        setAllRecords([]);
        setPage((current) => ({ ...current, total: 0 }));
      }
      setError(cause instanceof Error ? cause.message : '交易记录读取失败');
    } finally {
      if (append) {
        setLoadingMore(false);
      } else {
        setLoading(false);
      }
    }
  }, [filters, page.pageSize]);

  useEffect(() => {
    void loadRecords(isMobile ? 1 : page.current, false);
  }, [isMobile, loadRecords]);

  useEffect(() => {
    if (isMobile) return;
    const offset = (page.current - 1) * page.pageSize;
    setRecords(allRecords.slice(offset, offset + page.pageSize));
  }, [allRecords, isMobile, page.current, page.pageSize]);

  useEffect(() => {
    const mediaQuery = window.matchMedia(MOBILE_MEDIA_QUERY);
    const handleViewportChange = (event: MediaQueryListEvent) => {
      mobileLoadedPageRef.current = 1;
      setPage((current) => ({ ...current, current: 1 }));
      setIsMobile(event.matches);
    };
    mediaQuery.addEventListener('change', handleViewportChange);
    return () => mediaQuery.removeEventListener('change', handleViewportChange);
  }, []);

  useEffect(() => {
    loadingMoreRef.current = loadingMore;
  }, [loadingMore]);

  const loadNextMobilePage = useCallback(async () => {
    if (!isMobile || loadingMoreRef.current || records.length >= page.total) {
      return;
    }
    loadingMoreRef.current = true;
    try {
      await loadRecords(mobileLoadedPageRef.current + 1, true);
    } finally {
      loadingMoreRef.current = false;
    }
  }, [isMobile, loadRecords, page.total, records.length]);

  useEffect(() => {
    const trigger = loadMoreTriggerRef.current;
    if (!isMobile || !trigger || records.length >= page.total) {
      return undefined;
    }
    const observer = new IntersectionObserver((entries) => {
      if (entries.some((entry) => entry.isIntersecting)) {
        void loadNextMobilePage();
      }
    }, { rootMargin: '160px 0px' });
    observer.observe(trigger);
    return () => observer.disconnect();
  }, [isMobile, loadNextMobilePage, page.total, records.length]);

  const applyFilters = () => {
    if (draftFilters.startDate && draftFilters.endDate && draftFilters.startDate > draftFilters.endDate) {
      setError('开始日期不能晚于结束日期');
      return;
    }
    setPage((current) => ({ ...current, current: 1 }));
    setFilters({ ...draftFilters, keyword: draftFilters.keyword.trim() });
  };

  const changePage = (current: number, pageSize: number) => {
    setPage((previous) => ({
      ...previous,
      current: previous.pageSize === pageSize ? current : 1,
      pageSize,
    }));
  };

  const profit = (value?: number) => value == null
    ? '-'
    : <Text type={value >= 0 ? 'danger' : 'success'}>{money(value)}</Text>;

  const rate = (value?: number) => value == null
    ? '-'
    : <Text type={value >= 0 ? 'danger' : 'success'}>{percent(value)}</Text>;

  const openTradeDetail = (item: TradeRecord) => {
    const hasSell = item.soldQuantity > 0;
    setDetailStock({
      code: item.stockCode,
      name: item.stockName,
      businessTitle: localizedText('交易详情', 'Trade details'),
      businessItems: [
        { key: 'tradeKey', label: localizedText('交易编号', 'Trade ID'), value: item.tradeKey || '-' },
        { key: 'buyTime', label: localizedText('买入时间', 'Buy time'), value: formatDateTime(item.buyTime) },
        { key: 'sellTime', label: localizedText('卖出时间', 'Sell time'), value: item.lastSellTime ? formatDateTime(item.lastSellTime) : localizedText('尚未卖出', 'Not sold') },
        { key: 'buyQuantity', label: localizedText('买入数量', 'Buy quantity'), value: item.buyQuantity },
        { key: 'soldQuantity', label: localizedText('卖出数量', 'Sold quantity'), value: item.soldQuantity || '-' },
        { key: 'remainingQuantity', label: localizedText('剩余数量', 'Remaining quantity'), value: item.remainingQuantity },
        { key: 'buyPrice', label: localizedText('买入价格', 'Buy price'), value: money(item.buyPrice) },
        { key: 'sellPrice', label: localizedText('卖出价格', 'Sell price'), value: money(item.averageSellPrice) },
        { key: 'buyAmount', label: localizedText('买入金额', 'Buy amount'), value: money(item.buyAmount) },
        { key: 'sellAmount', label: localizedText('卖出金额', 'Sell amount'), value: money(item.sellAmount) },
        { key: 'totalFee', label: localizedText('手续费', 'Fees'), value: money(item.totalFee) },
        { key: 'grossProfit', label: localizedText('收益', 'Profit'), value: hasSell ? profit(item.grossProfit) : '-' },
        { key: 'netProfit', label: localizedText('净收益', 'Net profit'), value: hasSell ? profit(item.netProfit) : '-' },
        { key: 'grossReturnRate', label: localizedText('收益率', 'Return'), value: hasSell ? rate(item.grossReturnRate) : '-' },
        { key: 'returnRate', label: localizedText('净收益率', 'Net return'), value: hasSell ? rate(item.returnRate) : '-' },
        { key: 'holdingDays', label: localizedText('持仓时间', 'Holding period'), value: days(item.holdingDays) },
        { key: 'grossDailyReturnRate', label: localizedText('日收益率', 'Daily return'), value: hasSell ? rate(item.grossDailyReturnRate) : '-' },
        { key: 'dailyReturnRate', label: localizedText('净日收益率', 'Net daily return'), value: hasSell ? rate(item.dailyReturnRate) : '-' },
      ],
    });
  };

  const columns: ColumnsType<TradeRecord> = [
    {
      title: t('tradeRecords.columns.stockCode'),
      dataIndex: 'stockCode',
      key: 'stockCode',
      fixed: 'left',
      width: 110,
      render: (code: string, item) => (
        <button
          type="button"
          className="order-records-stock-code"
          aria-label={localizedText(`查看 ${item.stockName || code}（${code}）详情`, `View details for ${item.stockName || code} (${code})`)}
          onClick={(event) => {
            event.stopPropagation();
            openTradeDetail(item);
          }}
        >
          {code}
        </button>
      ),
    },
    {
      title: t('tradeRecords.columns.stockName'),
      dataIndex: 'stockName',
      key: 'stockName',
      width: 130,
      ellipsis: true,
      render: (name?: string) => <span className="order-records-stock-name">{name || '-'}</span>,
    },
    { title: '买入时间', dataIndex: 'buyTime', key: 'buyTime', width: 180, render: formatDateTime },
    { title: '卖出时间', dataIndex: 'lastSellTime', key: 'lastSellTime', width: 180, render: (value?: string) => value ? formatDateTime(value) : '-' },
    { title: '买入价格', dataIndex: 'buyPrice', key: 'buyPrice', width: 120, className: 'trade-record-number', render: money },
    { title: '卖出价格', dataIndex: 'averageSellPrice', key: 'averageSellPrice', width: 120, className: 'trade-record-number', render: money },
    { title: '收益', dataIndex: 'grossProfit', key: 'grossProfit', width: 125, className: 'trade-record-number', render: (value: number, item) => item.soldQuantity > 0 ? <strong className="trade-record-result">{profit(value)}</strong> : '-' },
    { title: '收益率', dataIndex: 'grossReturnRate', key: 'grossReturnRate', width: 120, className: 'trade-record-number', render: (value: number, item) => item.soldQuantity > 0 ? <strong className="trade-record-result">{rate(value)}</strong> : '-' },
    { title: '净收益', dataIndex: 'netProfit', key: 'netProfit', width: 125, className: 'trade-record-number', render: (value: number, item) => item.soldQuantity > 0 ? <strong className="trade-record-result">{profit(value)}</strong> : '-' },
    { title: '净收益率', dataIndex: 'returnRate', key: 'returnRate', width: 120, className: 'trade-record-number', render: (value: number, item) => item.soldQuantity > 0 ? <strong className="trade-record-result">{rate(value)}</strong> : '-' },
  ];

  return (
    <div className="order-records-table-view">
        <Space wrap className="order-records-filters mb-4">
          <Input
            prefix={<SearchOutlined />}
            placeholder={t('tradeRecords.searchPlaceholder')}
            value={draftFilters.keyword}
            onChange={(event) => setDraftFilters((current) => ({ ...current, keyword: event.target.value }))}
            onPressEnter={applyFilters}
            allowClear
          />
          <DatePicker.RangePicker
            className="history-date-range"
            value={[
              draftFilters.startDate ? dayjs(draftFilters.startDate) : null,
              draftFilters.endDate ? dayjs(draftFilters.endDate) : null,
            ]}
            format={DATE_FORMAT}
            allowClear
            allowEmpty={[true, true]}
            placeholder={[localizedText('开始日期', 'Start date'), localizedText('结束日期', 'End date')]}
            presets={[
              { label: localizedText('最近 7 天', 'Last 7 days'), value: [dayjs().subtract(6, 'day'), dayjs()] },
              { label: localizedText('最近 30 天', 'Last 30 days'), value: [dayjs().subtract(29, 'day'), dayjs()] },
              { label: localizedText('今年以来', 'Year to date'), value: [dayjs().startOf('year'), dayjs()] },
            ]}
            onChange={(dates) => setDraftFilters((current) => ({
              ...current,
              startDate: dates?.[0]?.format(DATE_FORMAT) ?? '',
              endDate: dates?.[1]?.format(DATE_FORMAT) ?? '',
            }))}
          />
          <Button icon={<SearchOutlined />} onClick={applyFilters}>{t('common.search')}</Button>
        </Space>
        <div className="order-records-desktop-table">
          <Table
            rowKey="tradeKey"
            columns={columns}
            dataSource={records}
            loading={loading}
            locale={{ emptyText: <Empty description={t('tradeRecords.empty')} /> }}
            className="trade-records-table"
            tableLayout="fixed"
            scroll={{ x: 'max-content' }}
            pagination={false}
          />
        </div>
        <div className="order-records-mobile-list" aria-live="polite">
          {loading && records.length === 0 ? (
            <div className="order-records-mobile-state"><Spin /></div>
          ) : records.length > 0 ? (
            <>
              {records.map((item) => (
                <article className="order-records-mobile-card" key={item.tradeKey}>
              <header className="order-records-mobile-card-header">
                <div className="order-records-mobile-security">
                  <button
                    type="button"
                    className="order-records-stock-code"
                    aria-label={localizedText(`查看 ${item.stockName || item.stockCode}（${item.stockCode}）详情`, `View details for ${item.stockName || item.stockCode} (${item.stockCode})`)}
                    onClick={() => openTradeDetail(item)}
                  >
                    {item.stockCode}
                  </button>
                  <strong>{item.stockName || '-'}</strong>
                  <span className={`trade-record-mobile-status${item.soldQuantity > 0 ? ' is-closed' : ''}`}>
                    {item.soldQuantity > 0 ? '已卖出' : '持仓中'}
                  </span>
                </div>
                <div className="order-records-mobile-result">
                  <span className="order-records-mobile-result-line">
                    <small>收益</small>
                    <strong>{item.soldQuantity > 0 ? profit(item.grossProfit) : '-'}</strong>
                    <span>{item.soldQuantity > 0 ? rate(item.grossReturnRate) : '-'}</span>
                  </span>
                  <span className="order-records-mobile-result-line">
                    <small>净收益</small>
                    <strong>{item.soldQuantity > 0 ? profit(item.netProfit) : '-'}</strong>
                    <span>{item.soldQuantity > 0 ? rate(item.returnRate) : '-'}</span>
                  </span>
                </div>
              </header>
              <div className="order-records-mobile-grid">
                <div><span>买入价</span><strong>{money(item.buyPrice)}</strong></div>
                <div><span>卖出价</span><strong>{money(item.averageSellPrice)}</strong></div>
                <div><span>买 / 卖</span><strong>{item.buyQuantity} / {item.soldQuantity || '-'}</strong></div>
                <div><span>持仓时间</span><strong>{days(item.holdingDays)}</strong></div>
              </div>
              <footer className="order-records-mobile-card-footer">
                <span>买 {compactDateTime(item.buyTime)}</span>
                <span>{item.lastSellTime ? `卖 ${compactDateTime(item.lastSellTime)}` : '尚未卖出'}</span>
                <span>费用 {money(item.totalFee)}</span>
              </footer>
                </article>
              ))}
              {(records.length < page.total || loadingMore) && (
                <div
                  ref={loadMoreTriggerRef}
                  className="order-records-mobile-load-more"
                  aria-label={loadingMore ? localizedText('正在加载更多', 'Loading more') : undefined}
                >
                  {loadingMore && <Spin size="small" />}
                </div>
              )}
            </>
          ) : (
            <div className="order-records-mobile-state"><Empty description={t('tradeRecords.empty')} /></div>
          )}
        </div>
        <div className="order-records-desktop-pagination mt-4 overflow-x-auto pb-1">
          <div className="flex min-w-max justify-end">
            <Pagination
              current={page.current}
              pageSize={page.pageSize}
              total={page.total}
              showSizeChanger
              showQuickJumper
              responsive
              pageSizeOptions={[10, 20, 50, 100]}
              showTotal={(total, range) => `第 ${range[0]}-${range[1]} 条，共 ${total} 条`}
              onChange={changePage}
            />
          </div>
        </div>
        <StockDetailDrawer stock={detailStock} onClose={() => setDetailStock(null)} />
    </div>
  );
};

export default TradeRecordTable;
// AI_GENERATE_END -----
