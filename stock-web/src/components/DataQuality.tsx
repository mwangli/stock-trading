// AI_GENERATE_START
import { useEffect, useState } from 'react';
import { useTranslation } from 'react-i18next';
import request from '@shared/utils/request';
import { readApiData, type ApiResponse } from '@shared/utils/api';
import './DataQuality.css';

interface DataQualityData {
  referenceDate: string | null;
  dailyLatestDate: string | null;
  rankingDate: string | null;
  executionDate: string | null;
  modelId: string | null;
  stockSnapshotDate: string | null;
  expectedCount: number | null;
  availableCount: number | null;
  missingCount: number | null;
}

const validDate = (value: string | null | undefined): value is string => {
  if (!value || !/^\d{4}-\d{2}-\d{2}$/.test(value)) return false;
  const parsed = new Date(`${value}T00:00:00Z`);
  return !Number.isNaN(parsed.getTime()) && parsed.toISOString().slice(0, 10) === value;
};

const dateStatus = (date: string | null | undefined, reference: string | null | undefined) => {
  if (!validDate(date) || !validDate(reference)) return 'unknown';
  return date < reference ? 'beforeReference' : 'updated';
};

const coverageStatus = (data: DataQualityData | null) => {
  const expected = data?.expectedCount;
  const available = data?.availableCount;
  const missing = data?.missingCount;
  if (!validDate(data?.referenceDate) || typeof expected !== 'number' || typeof available !== 'number' || typeof missing !== 'number'
      || !Number.isInteger(expected) || !Number.isInteger(available) || !Number.isInteger(missing)
      || expected <= 0 || available < 0 || missing < 0 || available + missing !== expected) return 'unknown';
  return missing === 0 ? 'complete' : 'needsVerification';
};

let pendingRequest: Promise<DataQualityData | null> | null = null;

const loadDataQuality = () => {
  if (!pendingRequest) {
    pendingRequest = (async () => {
      const response = await request.get('/market/data-quality') as ApiResponse<DataQualityData | null>;
      return readApiData(response, 'Data quality request failed');
    })().finally(() => { pendingRequest = null; });
  }
  return pendingRequest;
};

const DataQuality = () => {
  const { t } = useTranslation();
  const [data, setData] = useState<DataQualityData | null>(null);
  const [state, setState] = useState<'loading' | 'ready' | 'error'>('loading');

  useEffect(() => {
    let active = true;
    const load = async () => {
      try {
        const result = await loadDataQuality();
        if (active) {
          setData(result);
          setState('ready');
        }
      } catch {
        if (active) setState('error');
      }
    };
    void load();
    return () => { active = false; };
  }, []);

  const value = (item: string | number | null | undefined) => item == null || item === '' ? t('dataQuality.unknown') : item;

  if (state === 'loading') return <div className="data-quality-message" role="status">{t('common.loading')}</div>;
  if (state === 'error') return <div className="data-quality-message" role="alert">{t('dataQuality.loadError')}</div>;

  return (
    <div className="app-page data-quality-page">
      <section className="data-quality-summary" aria-label={t('layout.dataQuality')}>
        <div><span>{t('dataQuality.referenceDate')}</span><strong>{value(data?.referenceDate)}</strong></div>
        <div><span>{t('dataQuality.dailyLatestDate')}</span><strong>{value(data?.dailyLatestDate)}</strong><span>{t(`dataQuality.${dateStatus(data?.dailyLatestDate, data?.referenceDate)}`)}</span></div>
        <div><span>{t('dataQuality.rankingDate')}</span><strong>{value(data?.rankingDate)}</strong><span>{t(`dataQuality.${dateStatus(data?.rankingDate, data?.referenceDate)}`)}</span></div>
        <div className="data-quality-coverage">
          <span>{t('dataQuality.coverage')}: {t(`dataQuality.${coverageStatus(data)}`)}</span>
          <strong>{t('dataQuality.available')} {value(data?.availableCount)} / {t('dataQuality.expected')} {value(data?.expectedCount)}</strong>
          <span>{t('dataQuality.missing')} {value(data?.missingCount)}</span>
        </div>
      </section>
      <p className="data-quality-note">{t('dataQuality.missingNote')}</p>
      <section className="data-quality-details">
        <h2>{t('dataQuality.details')}</h2>
        <div className="data-quality-table-scroll" data-no-page-swipe>
          <table>
            <thead><tr><th scope="col">{t('dataQuality.category')}</th><th scope="col">{t('dataQuality.date')}</th><th scope="col">{t('dataQuality.information')}</th></tr></thead>
            <tbody>
              <tr><th scope="row">{t('dataQuality.stock')}</th><td>{value(data?.stockSnapshotDate)}</td><td>{t('dataQuality.snapshotDate')}</td></tr>
              <tr><th scope="row">{t('dataQuality.daily')}</th><td>{value(data?.dailyLatestDate)}</td><td>{t('dataQuality.available')} {value(data?.availableCount)} / {t('dataQuality.expected')} {value(data?.expectedCount)}; {t('dataQuality.missing')} {value(data?.missingCount)}</td></tr>
              <tr><th scope="row">{t('dataQuality.ranking')}</th><td>{value(data?.rankingDate)}</td><td>{t('dataQuality.modelId')}: {value(data?.modelId)}<br />{t('dataQuality.executionDate')}: {value(data?.executionDate)}</td></tr>
            </tbody>
          </table>
        </div>
      </section>
    </div>
  );
};

export default DataQuality;
// AI_GENERATE_END
