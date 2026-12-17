// AI_GENERATE_START ---
import './styles.css';
import React, { useCallback, useEffect, useRef, useState } from 'react';
import { Button, Card, Empty, Input, Pagination, Select, Skeleton, Table, Tooltip, Typography } from 'antd';
import type { ColumnsType } from 'antd/es/table';
import { ReloadOutlined, SearchOutlined } from '@ant-design/icons';
import { useTranslation } from 'react-i18next';
import request from '@shared/utils/request';
import type { ApiResponse } from '@shared/utils/api';
import { usePageHeader } from '../../layouts/PageHeaderContext';

const { Text } = Typography;

interface ActiveStockItem {
  code: string;
  name: string;
  market: string;
  price?: number;
  changePercent?: number;
  volume?: number;
  volumeDisplay?: string;
  amount?: number;
  amountDisplay?: string;
  updateTime?: string;
  stableRank?: number;
  modelRank?: number;
  permissionStatus: string;
  permissionScope: string;
}

interface StockFilters {
  keyword: string;
  minPrice: string;
  maxPrice: string;
  permissionScope: string;
  permissionStatus: string;
}

const emptyFilters: StockFilters = { keyword: '', minPrice: '', maxPrice: '', permissionScope: '', permissionStatus: '' };
const permissionScopes = ['SH_MAIN', 'SZ_MAIN', 'SH_STAR', 'SZ_GEM', 'UNKNOWN'];
const permissionStatuses = ['ALLOWED', 'DENIED', 'UNKNOWN'];

interface ActiveStockPage {
  items: Array<Record<string, unknown>>;
  total: number;
  page: number;
  pageSize: number;
  asOfDate?: string | null;
  rankingDate?: string | null;
  executionDate?: string | null;
  modelId?: string | null;
}

const toText = (value: unknown) => value == null ? '' : String(value);
const toNumber = (value: unknown) => {
  if (value == null || value === '') return undefined;
  const result = Number(value);
  return Number.isFinite(result) ? result : undefined;
};
const formatDate = (value?: string | null) => value ? value.split(/[T ]/)[0] : '-';
const formatPrice = (value?: number) => value == null ? '-' : `¥${value.toFixed(2)}`;
const formatPercent = (value?: number) => value == null ? '-' : `${value > 0 ? '+' : ''}${value.toFixed(2)}%`;
const formatQuantity = (value?: number) => value == null ? '-' : value.toLocaleString('zh-CN');
const formatAmount = (value?: number) => value == null
  ? '-'
  : `¥${value.toLocaleString('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
const changeType = (value?: number): 'danger' | 'success' | 'secondary' => {
  if (value == null || value === 0) return 'secondary';
  return value > 0 ? 'danger' : 'success';
};

const StockInformation: React.FC = () => {
  const { t } = useTranslation();
  const [stocks, setStocks] = useState<ActiveStockItem[]>([]);
  const [loading, setLoading] = useState(false);
  const [loadFailed, setLoadFailed] = useState(false);
  const [filters, setFilters] = useState<StockFilters>(emptyFilters);
  const [submittedFilters, setSubmittedFilters] = useState<StockFilters>(emptyFilters);
  const [priceError, setPriceError] = useState(false);
  const [metadata, setMetadata] = useState<Pick<ActiveStockPage, 'asOfDate' | 'rankingDate' | 'executionDate' | 'modelId'>>({});
  const [pagination, setPagination] = useState({ current: 1, pageSize: 10, total: 0 });
  const requestId = useRef(0);

  usePageHeader(t('stockInformation.subtitle'));

  const loadStocks = useCallback(async (page: number, pageSize: number, nextFilters: StockFilters) => {
    const currentRequest = ++requestId.current;
    setLoading(true);
    setLoadFailed(false);
    try {
      const response = await request.get('/market/active-instruments', {
        params: {
          page,
          pageSize,
          keyword: nextFilters.keyword,
          ...(nextFilters.minPrice !== '' ? { minPrice: nextFilters.minPrice } : {}),
          ...(nextFilters.maxPrice !== '' ? { maxPrice: nextFilters.maxPrice } : {}),
          ...(nextFilters.permissionScope ? { permissionScope: nextFilters.permissionScope } : {}),
          ...(nextFilters.permissionStatus ? { permissionStatus: nextFilters.permissionStatus } : {}),
        },
      }) as ApiResponse<ActiveStockPage>;
      if (currentRequest !== requestId.current) return;
      if (!response.success || !response.data) {
        throw new Error(response.message || 'Failed to load active stocks');
      }
      const stockPage = response.data;
      setStocks(stockPage.items.map((item) => ({
        code: toText(item.code),
        name: toText(item.name),
        market: toText(item.market),
        price: toNumber(item.price),
        changePercent: toNumber(item.change_percent),
        volume: toNumber(item.volume),
        volumeDisplay: toText(item.volume_display),
        amount: toNumber(item.amount),
        amountDisplay: toText(item.amount_display),
        updateTime: toText(item.update_time),
        stableRank: toNumber(item.stable_rank),
        modelRank: toNumber(item.model_rank),
        permissionStatus: toText(item.permission_status) || 'UNKNOWN',
        permissionScope: toText(item.permission_scope) || 'UNKNOWN',
      })));
      setPagination({ current: stockPage.page, pageSize: stockPage.pageSize, total: stockPage.total });
      setMetadata({ asOfDate: stockPage.asOfDate, rankingDate: stockPage.rankingDate, executionDate: stockPage.executionDate, modelId: stockPage.modelId });
    } catch {
      if (currentRequest !== requestId.current) return;
      setStocks([]);
      setPagination({ current: page, pageSize, total: 0 });
      setMetadata({});
      setLoadFailed(true);
    } finally {
      if (currentRequest === requestId.current) setLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadStocks(1, 10, emptyFilters);
  }, [loadStocks]);

  const submitSearch = () => {
    const min = filters.minPrice.trim();
    const max = filters.maxPrice.trim();
    const invalidPrice = (value: string) => value !== '' && (!/^(?:\d+(?:\.\d*)?|\.\d+)$/.test(value) || !Number.isFinite(Number(value)));
    if (invalidPrice(min) || invalidPrice(max) || (min !== '' && max !== '' && Number(min) > Number(max))) {
      setPriceError(true);
      return;
    }
    const nextFilters = { ...filters, keyword: filters.keyword.trim(), minPrice: min, maxPrice: max };
    setPriceError(false);
    setSubmittedFilters(nextFilters);
    void loadStocks(1, pagination.pageSize, nextFilters);
  };
  const resetSearch = () => {
    setFilters(emptyFilters);
    setSubmittedFilters(emptyFilters);
    setPriceError(false);
    void loadStocks(1, pagination.pageSize, emptyFilters);
  };
  const permissionLabel = (type: 'scope' | 'status', value: string) => {
    const values = type === 'scope' ? permissionScopes : permissionStatuses;
    return t(`stockInformation.${type}.${values.includes(value) ? value : 'UNKNOWN'}`);
  };
  const columns: ColumnsType<ActiveStockItem> = [
    { title: t('stockInformation.columns.code'), dataIndex: 'code', key: 'code', width: 132 },
    { title: t('stockInformation.columns.name'), dataIndex: 'name', key: 'name', width: 160, ellipsis: true },
    { title: t('stockInformation.columns.market'), dataIndex: 'market', key: 'market', width: 90 },
    { title: t('stockInformation.columns.stableRank'), dataIndex: 'stableRank', key: 'stableRank', width: 120, align: 'right', render: (value?: number) => value ?? t('stockInformation.noRanking') },
    { title: t('stockInformation.columns.permissionScope'), dataIndex: 'permissionScope', key: 'permissionScope', width: 120, render: (value: string) => permissionLabel('scope', value) },
    { title: t('stockInformation.columns.permissionStatus'), dataIndex: 'permissionStatus', key: 'permissionStatus', width: 120, render: (value: string) => permissionLabel('status', value) },
    { title: t('stockInformation.columns.price'), dataIndex: 'price', key: 'price', width: 120, align: 'right', render: formatPrice },
    {
      title: t('stockInformation.columns.changePercent'),
      dataIndex: 'changePercent',
      key: 'changePercent',
      width: 120,
      align: 'right',
      render: (value?: number) => <Text type={changeType(value)}>{formatPercent(value)}</Text>,
    },
    {
      title: t('stockInformation.columns.volume'),
      dataIndex: 'volume',
      key: 'volume',
      width: 130,
      align: 'right',
      render: (value: number | undefined, item: ActiveStockItem) => (
        <span title={formatQuantity(value)}>{item.volumeDisplay || formatQuantity(value)}</span>
      ),
    },
    {
      title: t('stockInformation.columns.amount'),
      dataIndex: 'amount',
      key: 'amount',
      width: 140,
      align: 'right',
      render: (value: number | undefined, item: ActiveStockItem) => (
        <span title={formatAmount(value)}>{item.amountDisplay || formatAmount(value)}</span>
      ),
    },
    { title: t('stockInformation.columns.updateTime'), dataIndex: 'updateTime', key: 'updateTime', width: 130, align: 'center', render: formatDate },
  ];

  const emptyDescription = loadFailed ? t('stockInformation.loadError') : t('stockInformation.empty');

  return (
    <div className="app-page stock-information-page">
      <Card
        className="surface-card stock-information-card"
        title={t('stockInformation.tableTitle')}
        extra={(
          <div className="stock-information-metadata">
            <Text type="secondary">{t('stockInformation.snapshot', { date: formatDate(metadata.asOfDate) })}</Text>
            <Text type="secondary">{t('stockInformation.rankingDate', { date: metadata.rankingDate ? formatDate(metadata.rankingDate) : t('stockInformation.noRanking') })}</Text>
            <Text type="secondary">{t('stockInformation.executionDate', { date: metadata.executionDate ? formatDate(metadata.executionDate) : t('stockInformation.noRanking') })}</Text>
            <Text type="secondary">{t('stockInformation.modelId', { model: metadata.modelId || t('stockInformation.noRanking') })}</Text>
          </div>
        )}
      >
        <div className="stock-information-toolbar">
          <form
            className="stock-information-search"
            noValidate
            onSubmit={(event) => {
              event.preventDefault();
              submitSearch();
            }}
          >
            <Input
              allowClear
              value={filters.keyword}
              aria-label={t('stockInformation.searchPlaceholder')}
              placeholder={t('stockInformation.searchPlaceholder')}
              prefix={<SearchOutlined aria-hidden="true" />}
              onChange={(event) => setFilters({ ...filters, keyword: event.target.value })}
            />
            <Input
              inputMode="decimal" value={filters.minPrice}
              aria-label={t('stockInformation.minPrice')} placeholder={t('stockInformation.minPrice')}
              status={priceError ? 'error' : undefined}
              onChange={(event) => setFilters({ ...filters, minPrice: event.target.value })}
            />
            <Input
              inputMode="decimal" value={filters.maxPrice}
              aria-label={t('stockInformation.maxPrice')} placeholder={t('stockInformation.maxPrice')}
              status={priceError ? 'error' : undefined}
              onChange={(event) => setFilters({ ...filters, maxPrice: event.target.value })}
            />
            <Select
              aria-label={t('stockInformation.columns.permissionScope')}
              value={filters.permissionScope}
              onChange={(value) => setFilters({ ...filters, permissionScope: value })}
              options={[{ value: '', label: t('stockInformation.allScopes') }, ...permissionScopes.map((value) => ({ value, label: permissionLabel('scope', value) }))]}
            />
            <Select
              aria-label={t('stockInformation.columns.permissionStatus')}
              value={filters.permissionStatus}
              onChange={(value) => setFilters({ ...filters, permissionStatus: value })}
              options={[{ value: '', label: t('stockInformation.allStatuses') }, ...permissionStatuses.map((value) => ({ value, label: permissionLabel('status', value) }))]}
            />
            <div className="stock-information-actions">
              <Tooltip title={t('common.search')}>
                <Button htmlType="submit" type="primary" icon={<SearchOutlined />} aria-label={t('common.search')} />
              </Tooltip>
              <Button onClick={resetSearch}>{t('stockInformation.reset')}</Button>
              <Tooltip title={t('common.refresh')}>
                <Button icon={<ReloadOutlined />} aria-label={t('common.refresh')} loading={loading}
                  onClick={() => void loadStocks(pagination.current, pagination.pageSize, submittedFilters)} />
              </Tooltip>
            </div>
            {priceError && <Text className="stock-information-price-error" type="danger" role="alert">{t('stockInformation.priceError')}</Text>}
          </form>
        </div>

        <div className="stock-information-desktop">
          <Table
            rowKey="code"
            size="middle"
            columns={columns}
            dataSource={stocks}
            loading={loading}
            scroll={{ x: 1382 }}
            pagination={{
              current: pagination.current,
              pageSize: pagination.pageSize,
              total: pagination.total,
              showSizeChanger: true,
              pageSizeOptions: [10, 20, 50],
              showTotal: (total) => t('stockInformation.total', { total }),
              onChange: (page, pageSize) => {
                const nextPage = pageSize === pagination.pageSize ? page : 1;
                void loadStocks(nextPage, pageSize, submittedFilters);
              },
            }}
            locale={{ emptyText: <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description={emptyDescription} /> }}
          />
        </div>
        <div className="stock-information-mobile" aria-busy={loading}>
          {loading ? (
            Array.from({ length: 5 }, (_, index) => (
              <div className="stock-information-mobile-skeleton" key={index}>
                <Skeleton active title={{ width: '45%' }} paragraph={{ rows: 2 }} />
              </div>
            ))
          ) : stocks.length > 0 ? (
            stocks.map((stock) => (
              <article className="stock-information-mobile-item" key={stock.code}>
                <div className="stock-information-mobile-primary">
                  <span className="stock-information-mobile-identity">
                    <strong>{stock.name || stock.code}</strong>
                    <span>{stock.code} · {stock.market || '-'}</span>
                  </span>
                  <span className="stock-information-mobile-quote">
                    <span className="stock-information-mobile-price-label">{t('stockInformation.columns.price')}</span>
                    <strong>{formatPrice(stock.price)}</strong>
                    <Text type={changeType(stock.changePercent)}>{formatPercent(stock.changePercent)}</Text>
                  </span>
                </div>
                <dl className="stock-information-mobile-details">
                  <div><dt>{t('stockInformation.columns.stableRank')}</dt><dd>{stock.stableRank ?? t('stockInformation.noRanking')}</dd></div>
                  <div><dt>{t('stockInformation.columns.permissionScope')}</dt><dd>{permissionLabel('scope', stock.permissionScope)}</dd></div>
                  <div><dt>{t('stockInformation.columns.permissionStatus')}</dt><dd>{permissionLabel('status', stock.permissionStatus)}</dd></div>
                  <div><dt>{t('stockInformation.columns.volume')}</dt><dd>{stock.volumeDisplay || formatQuantity(stock.volume)}</dd></div>
                  <div><dt>{t('stockInformation.columns.amount')}</dt><dd>{stock.amountDisplay || formatAmount(stock.amount)}</dd></div>
                  <div><dt>{t('stockInformation.columns.updateTime')}</dt><dd>{formatDate(stock.updateTime)}</dd></div>
                </dl>
              </article>
            ))
          ) : (
            <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description={emptyDescription} />
          )}
          {pagination.total > 0 && (
            <Pagination
              className="stock-information-mobile-pagination"
              current={pagination.current}
              pageSize={pagination.pageSize}
              total={pagination.total}
              showSizeChanger={false}
              showLessItems
              onChange={(page) => void loadStocks(page, pagination.pageSize, submittedFilters)}
            />
          )}
        </div>
      </Card>
    </div>
  );
};

export default StockInformation;
// AI_GENERATE_END ---
