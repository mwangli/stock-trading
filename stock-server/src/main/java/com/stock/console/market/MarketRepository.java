// AI_GENERATE_START --------------------

package com.stock.console.market;

import com.stock.console.config.ConsoleProperties;
import org.springframework.stereotype.Repository;

import java.io.BufferedReader;
import java.io.IOException;
import java.io.InputStream;
import java.io.InputStreamReader;
import java.math.BigDecimal;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.sql.Connection;
import java.sql.DriverManager;
import java.sql.PreparedStatement;
import java.sql.ResultSet;
import java.time.LocalDate;
import java.time.LocalTime;
import java.time.ZoneId;
import java.time.ZonedDateTime;
import java.time.format.DateTimeParseException;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Optional;
import java.util.regex.Pattern;

@Repository
public class MarketRepository {

    private static final Pattern CODE = Pattern.compile("(?i)(sh|sz)[.]\\d{6}");
    private static final String BASIC_RELATIVE = "raw/stock/stocks.parquet";
    private static final String LEGACY_BASIC_RELATIVE = "basic/stocks.parquet";
    private static final String DAILY_PATTERN = "raw/daily/code=*/bars.parquet";
    private static final String LEGACY_DAILY_PATTERN = "daily/code=*/bars.parquet";
    private static final String BASIC_HISTORY_PATTERN = "derived/basic/code=*/indicators.parquet";
    private static final String LEGACY_DAILY_BASIC_PATTERN = "daily_basic/trade_date=*/indicators.parquet";
    private static final String TRADING_CALENDAR_PATTERN = DAILY_PATTERN;
    private final ConsoleProperties properties;
    private volatile String latestDailyDateSource;
    private volatile long latestDailyDateModified = Long.MIN_VALUE;
    private volatile Optional<String> latestDailyDateCache;
    private volatile String tradingCalendarCacheSource;
    private volatile long tradingCalendarCacheModified = Long.MIN_VALUE;
    private volatile List<LocalDate> tradingCalendarCache = List.of();

    /**
     * 创建行情仓库并绑定控制台配置。
     *
     * @param properties 控制台配置
     */
    public MarketRepository(ConsoleProperties properties) {
        this.properties = properties;
    }

    /**
     * 返回当前基础信息和最新日线分区的可用状态。
     *
     * @return 行情数据源状态
     */
    public Map<String, Object> status() {
        String instruments = basicSource();
        if (instruments == null) {
            return Map.of(
                    "available", false,
                    "reason", "股票目录文件不存在",
                    "path", instruments);
        }
        String sql = "SELECT count(*) AS instruments, max(snapshot_date) AS as_of_date FROM read_parquet(?)";
        try (Connection connection = open(); PreparedStatement statement = connection.prepareStatement(sql)) {
            statement.setString(1, instruments);
            List<Map<String, Object>> values = rows(statement);
            Map<String, Object> summary = values.isEmpty() ? Map.of() : values.get(0);
            Map<String, Object> result = new LinkedHashMap<>();
            result.put("available", true);
            result.put("engine", "DuckDB");
            result.put("mode", "READ_ONLY");
            result.put("path", instruments);
            result.put("instruments", summary.getOrDefault("instruments", 0));
            result.put("asOfDate", summary.get("as_of_date"));
            result.put("latestDailyDate", latestDailyDate().orElse(null));
            return result;
        } catch (Exception exception) {
            return Map.of(
                    "available", false,
                    "reason", safeMessage(exception),
                    "path", instruments);
        }
    }

    /**
     * 查询股票基础信息、最新行情和日级估值指标。
     *
     * @param keyword 股票代码或名称关键字
     * @param limit 最大返回数量
     * @return 股票详情列表
     */
    public List<Map<String, Object>> instruments(String keyword, int limit) {
        String instruments = basicSource();
        Optional<String> latest = latestDailyDate();
        if (instruments == null || latest.isEmpty()) {
            return List.of();
        }
        String daily = dailySource();
        String dailyBasic = basicHistorySource();
        if (daily == null || dailyBasic == null) {
            return List.of();
        }
        String sql = """
                WITH selected_instruments AS MATERIALIZED (
                    SELECT snapshot_date, ipo_date, code, code_name, market_category,
                           trade_status, security_type, status
                    FROM read_parquet(?) AS instruments
                    WHERE instruments.security_type = '1'
                      AND coalesce(instruments.status, '') IN ('', '1')
                      AND coalesce(instruments.trade_status, '') IN ('', '1')
                      AND (? = '' OR instruments.code ILIKE ? OR instruments.code_name ILIKE ?)
                    ORDER BY instruments.code
                    LIMIT ?
                )
                SELECT instruments.snapshot_date AS as_of_date,
                       instruments.ipo_date AS listed_date,
                       instruments.code,
                       instruments.code_name AS name,
                       CASE WHEN lower(instruments.code) LIKE 'sh.%' THEN 'SH' ELSE 'SZ' END AS market,
                       instruments.market_category,
                       instruments.trade_status,
                       instruments.security_type,
                       instruments.status,
                       bars.trade_date AS update_time,
                       bars.close AS price,
                       bars.close - bars.preclose AS change_amount,
                       CASE WHEN bars.preclose IS NULL OR bars.preclose = 0 THEN NULL
                            ELSE (bars.close - bars.preclose) / bars.preclose * 100 END AS change_percent,
                       bars.volume,
                       bars.amount,
                       indicators.turnover_rate,
                       indicators.volume_ratio,
                       NULL AS total_market_value,
                       indicators.circulating_market_value
                 FROM selected_instruments AS instruments
                INNER JOIN read_parquet(?, hive_partitioning = true) AS bars
                    ON bars.code = instruments.code AND CAST(bars.trade_date AS DATE) = CAST(? AS DATE)
                LEFT JOIN read_parquet(?, hive_partitioning = true) AS indicators
                    ON indicators.code = instruments.code AND CAST(indicators.trade_date AS DATE) = CAST(? AS DATE)
                 ORDER BY instruments.code
                """;
        String value = keyword == null ? "" : keyword.trim();
        try (Connection connection = open(); PreparedStatement statement = connection.prepareStatement(sql)) {
            statement.setString(1, instruments);
            statement.setString(2, value);
            statement.setString(3, "%" + value + "%");
            statement.setString(4, "%" + value + "%");
            statement.setInt(5, Math.max(1, Math.min(limit, 500)));
            statement.setString(6, daily);
            statement.setString(7, latest.get());
            statement.setString(8, dailyBasic);
            statement.setString(9, latest.get());
            return rows(statement);
        } catch (Exception exception) {
            return List.of();
        }
    }

    /**
     * 按最新全市场日线、逐股权限和当前模型排名筛选股票并分页.
     *
     * @param keyword 股票代码或名称关键字.
     * @param page 从一开始的页码.
     * @param pageSize 每页数量.
     * @param minPrice 收盘价下限，允许为空.
     * @param maxPrice 收盘价上限，允许为空.
     * @param permissionScope 权限范围，允许为空.
     * @param permissionStatus 逐股权限状态，允许为空.
     * @return 股票分页及行情、模型日期信息.
     */
    public Map<String, Object> activeInstruments(String keyword, int page, int pageSize,
            BigDecimal minPrice, BigDecimal maxPrice, String permissionScope, String permissionStatus) {
        if (page < 1 || pageSize < 1 || pageSize > 100) {
            throw new IllegalArgumentException("分页参数无效");
        }
        if ((minPrice != null && minPrice.signum() < 0) || (maxPrice != null && maxPrice.signum() < 0)
                || (minPrice != null && maxPrice != null && minPrice.compareTo(maxPrice) > 0)) {
            throw new IllegalArgumentException("价格范围无效");
        }
        String scope = permissionScope == null ? "" : permissionScope.trim().toUpperCase(java.util.Locale.ROOT);
        String status = permissionStatus == null ? "" : permissionStatus.trim().toUpperCase(java.util.Locale.ROOT);
        if (!List.of("", "SH_MAIN", "SH_STAR", "SZ_MAIN", "SZ_GEM", "UNKNOWN").contains(scope)
                || !List.of("", "ALLOWED", "DENIED", "UNKNOWN").contains(status)) {
            throw new IllegalArgumentException("权限筛选参数无效");
        }
        String value = keyword == null ? "" : keyword.trim();
        String instruments = basicSource();
        String daily = dailySource();
        String dailyBasic = basicHistorySource();
        try (Connection connection = open()) {
            String path = properties.tradingDb().toAbsolutePath().normalize().toString()
                    .replace('\\', '/').replace("'", "''");
            try (var statement = connection.createStatement()) {
                statement.execute("ATTACH '" + path + "' AS trading (TYPE sqlite, READ_ONLY)");
            }
            String metadataSql = """
                    SELECT runtime.model_id, prediction.prediction_date, prediction.execution_date
                    FROM (SELECT 1 AS singleton) AS one
                    LEFT JOIN runtime_model AS runtime ON runtime.singleton = one.singleton
                    LEFT JOIN model_version AS version
                        ON version.model_id = runtime.model_id AND version.artifact_hash = runtime.artifact_hash
                    LEFT JOIN prediction_rank AS prediction ON prediction.id = (
                        SELECT id FROM prediction_rank
                        WHERE model_version_id = version.id
                          AND ranking_contract_version = 'full-cross-sectional-rank-v1'
                          AND contract_version = 'full-cross-sectional-rank-v4'
                          AND execution_date IS NOT NULL AND execution_date <> ''
                        ORDER BY prediction_date DESC, execution_date DESC
                        LIMIT 1
                    )
                    """;
            Map<String, Object> metadata;
            String stateUrl = "jdbc:sqlite:" + properties.tradingDb().toAbsolutePath().normalize().toUri() + "?mode=ro";
            try (Connection state = DriverManager.getConnection(stateUrl);
                    PreparedStatement statement = state.prepareStatement(metadataSql)) {
                metadata = rows(statement).get(0);
            }
            Map<String, Object> result = emptyInstrumentPage(page, pageSize, null);
            result.put("modelId", metadata.get("model_id"));
            result.put("rankingDate", metadata.get("prediction_date"));
            result.put("executionDate", metadata.get("execution_date"));
            if (instruments == null || daily == null) {
                return result;
            }
            String latest;
            try (PreparedStatement statement = connection.prepareStatement(
                    "SELECT max(CAST(trade_date AS DATE)) AS latest_date "
                            + "FROM read_parquet(?, hive_partitioning = true)")) {
                statement.setString(1, daily);
                Object date = rows(statement).get(0).get("latest_date");
                latest = date == null ? null : date.toString();
            }
            result.put("asOfDate", latest);
            if (latest == null) {
                return result;
            }
            String indicators = dailyBasic == null
                    ? "SELECT NULL AS code, NULL AS trade_date, NULL AS turnover_rate, "
                            + "NULL AS volume_ratio, NULL AS circulating_market_value WHERE false"
                    : "SELECT * FROM read_parquet(?, hive_partitioning = true)";
            String common = """
                    WITH indicators AS (
                    """ + indicators + """
                    ), joined AS (
                        SELECT instruments.snapshot_date AS as_of_date, instruments.ipo_date AS listed_date,
                               instruments.code, instruments.code_name AS name,
                               CASE WHEN lower(instruments.code) LIKE 'sh.%' THEN 'SH' ELSE 'SZ' END AS market,
                               instruments.market_category, bars.trade_date AS update_time, bars.close AS price,
                               bars.close - bars.preclose AS change_amount,
                               CASE WHEN bars.preclose IS NULL OR bars.preclose = 0 THEN NULL
                                    ELSE (bars.close - bars.preclose) / bars.preclose * 100 END AS change_percent,
                               bars.volume, bars.amount,
                               CASE WHEN bars.volume IS NULL THEN '-'
                                    WHEN abs(bars.volume) >= 100000000 THEN printf('%.2f亿', bars.volume / 100000000.0)
                                    WHEN abs(bars.volume) >= 10000 THEN printf('%.2f万', bars.volume / 10000.0)
                                    ELSE printf('%.0f', bars.volume) END AS volume_display,
                               CASE WHEN bars.amount IS NULL THEN '-'
                                    WHEN abs(bars.amount) >= 100000000 THEN printf('¥%.2f亿', bars.amount / 100000000.0)
                                    WHEN abs(bars.amount) >= 10000 THEN printf('¥%.2f万', bars.amount / 10000.0)
                                    ELSE printf('¥%.2f', bars.amount) END AS amount_display,
                               indicators.turnover_rate, indicators.volume_ratio, NULL AS total_market_value,
                               indicators.circulating_market_value, prediction.stable_rank, prediction.model_rank,
                               coalesce(permission.status, 'UNKNOWN') AS permission_status,
                               CASE WHEN upper(replace(instruments.code, '.', '')) LIKE 'SH60%' THEN 'SH_MAIN'
                                    WHEN upper(replace(instruments.code, '.', '')) LIKE 'SH68%' THEN 'SH_STAR'
                                    WHEN upper(replace(instruments.code, '.', '')) LIKE 'SZ00%' THEN 'SZ_MAIN'
                                    WHEN upper(replace(instruments.code, '.', '')) LIKE 'SZ30%' THEN 'SZ_GEM'
                                    ELSE 'UNKNOWN' END AS permission_scope
                        FROM read_parquet(?) AS instruments
                        INNER JOIN read_parquet(?, hive_partitioning = true) AS bars
                            ON bars.code = instruments.code AND CAST(bars.trade_date AS DATE) = CAST(? AS DATE)
                        LEFT JOIN indicators ON indicators.code = instruments.code
                            AND CAST(indicators.trade_date AS DATE) = CAST(? AS DATE)
                        LEFT JOIN trading.broker_stock_permission AS permission
                            ON permission.instrument = upper(replace(instruments.code, '.', ''))
                        LEFT JOIN trading.runtime_model AS runtime ON runtime.singleton = 1
                        LEFT JOIN trading.model_version AS version
                            ON version.model_id = runtime.model_id AND version.artifact_hash = runtime.artifact_hash
                        LEFT JOIN trading.prediction_rank AS prediction
                            ON prediction.model_version_id = version.id
                            AND prediction.instrument = upper(replace(instruments.code, '.', ''))
                            AND prediction.prediction_date = ? AND prediction.execution_date = ?
                            AND prediction.ranking_contract_version = 'full-cross-sectional-rank-v1'
                            AND prediction.contract_version = 'full-cross-sectional-rank-v4'
                        WHERE instruments.security_type = '1'
                          AND coalesce(instruments.status, '') IN ('', '1')
                          AND coalesce(instruments.trade_status, '') IN ('', '1')
                    ), filtered AS (
                        SELECT * FROM joined
                        WHERE (? = '' OR code ILIKE ? OR name ILIKE ? OR replace(code, '.', '') ILIKE ?)
                          AND (? IS NULL OR price >= ?)
                          AND (? IS NULL OR price <= ?)
                          AND (? = '' OR permission_scope = ?)
                          AND (? = '' OR permission_status = ?)
                    )
                    """;
            try (PreparedStatement filtered = connection.prepareStatement(
                    "CREATE TEMP TABLE active_filtered AS " + common + "SELECT * FROM filtered")) {
                bindActiveFilter(filtered, dailyBasic, instruments, daily, latest, metadata,
                        value, minPrice, maxPrice, scope, status);
                filtered.execute();
            }
            try (PreparedStatement count = connection.prepareStatement("SELECT count(*) AS total FROM active_filtered");
                    PreparedStatement data = connection.prepareStatement(
                            "SELECT * FROM active_filtered ORDER BY code LIMIT ? OFFSET ?")) {
                data.setInt(1, pageSize);
                data.setLong(2, ((long) page - 1) * pageSize);
                result.put("total", ((Number) rows(count).get(0).get("total")).longValue());
                result.put("items", rows(data));
            }
            return result;
        } catch (Exception exception) {
            throw new IllegalStateException("股票信息查询失败", exception);
        }
    }

    /**
     * 查询行情覆盖与当前模型排名日期.
     * 使用随包交易日历确定参考日，无法确定时覆盖数量保持未知.
     *
     * @return 数据质量摘要，未知字段为空.
     */
    public Map<String, Object> dataQuality() {
        Map<String, Object> result = new LinkedHashMap<>();
        for (String key : List.of("referenceDate", "dailyLatestDate", "rankingDate", "executionDate",
                "modelId", "stockSnapshotDate", "expectedCount", "availableCount", "missingCount")) {
            result.put(key, null);
        }
        LocalDate reference = qualityReferenceDate();
        result.put("referenceDate", reference == null ? null : reference.toString());
        String instruments = basicSource();
        try (Connection connection = open()) {
            String daily = qualityDailySource();
            if (instruments != null) {
                try (PreparedStatement statement = connection.prepareStatement(
                        "SELECT max(CAST(snapshot_date AS DATE)) AS snapshot_date FROM read_parquet(?)")) {
                    statement.setString(1, instruments);
                    result.put("stockSnapshotDate", dateString(rows(statement).get(0).get("snapshot_date")));
                }
            }
            if (daily != null && instruments != null && reference != null
                    && result.get("stockSnapshotDate") != null
                    && !LocalDate.parse((String) result.get("stockSnapshotDate")).isBefore(reference)) {
                String sql = """
                        WITH expected AS (
                            SELECT DISTINCT code FROM read_parquet(?)
                            WHERE security_type = '1' AND code IS NOT NULL AND code <> ''
                              AND (ipo_date IS NULL OR CAST(ipo_date AS DATE) <= CAST(? AS DATE))
                              AND (out_date IS NULL OR CAST(out_date AS DATE) >= CAST(? AS DATE))
                        ), daily AS MATERIALIZED (
                            SELECT code, max(CAST(trade_date AS DATE)) AS latest_date,
                                   bool_or(CAST(trade_date AS DATE) = CAST(? AS DATE)) AS available
                            FROM read_parquet(?, hive_partitioning = true)
                            GROUP BY code
                        )
                        SELECT (SELECT max(latest_date) FROM daily) AS latest_date,
                               count(*) AS expected_count,
                               count(daily.code) FILTER (WHERE daily.available) AS available_count
                        FROM expected LEFT JOIN daily ON expected.code = daily.code
                        """;
                try (PreparedStatement statement = connection.prepareStatement(sql)) {
                    statement.setString(1, instruments);
                    statement.setString(2, reference.toString());
                    statement.setString(3, reference.toString());
                    statement.setString(4, reference.toString());
                    statement.setString(5, daily);
                    Map<String, Object> counts = rows(statement).get(0);
                    long expected = ((Number) counts.get("expected_count")).longValue();
                    long available = ((Number) counts.get("available_count")).longValue();
                    result.put("dailyLatestDate", dateString(counts.get("latest_date")));
                    result.put("expectedCount", expected);
                    result.put("availableCount", available);
                    result.put("missingCount", expected - available);
                }
            } else if (daily != null) {
                try (PreparedStatement statement = connection.prepareStatement(
                        "SELECT max(CAST(trade_date AS DATE)) AS latest_date "
                                + "FROM read_parquet(?, hive_partitioning = true)")) {
                    statement.setString(1, daily);
                    result.put("dailyLatestDate", dateString(rows(statement).get(0).get("latest_date")));
                }
            }
            if (Files.isRegularFile(properties.tradingDb())) {
                String url = "jdbc:sqlite:" + properties.tradingDb().toAbsolutePath().normalize().toUri() + "?mode=ro";
                String sql = """
                        SELECT runtime.model_id, prediction.prediction_date, prediction.execution_date
                        FROM (SELECT 1 AS singleton) AS one
                        LEFT JOIN runtime_model AS runtime ON runtime.singleton = one.singleton
                        LEFT JOIN model_version AS version
                            ON version.model_id = runtime.model_id AND version.artifact_hash = runtime.artifact_hash
                        LEFT JOIN prediction_rank AS prediction ON prediction.id = (
                            SELECT id FROM prediction_rank
                            WHERE model_version_id = version.id
                              AND ranking_contract_version = 'full-cross-sectional-rank-v1'
                              AND contract_version = 'full-cross-sectional-rank-v4'
                              AND execution_date IS NOT NULL AND execution_date <> ''
                            ORDER BY prediction_date DESC, execution_date DESC
                            LIMIT 1
                        )
                        """;
                try (Connection state = DriverManager.getConnection(url);
                        PreparedStatement statement = state.prepareStatement(sql)) {
                    Map<String, Object> metadata = rows(statement).get(0);
                    result.put("modelId", metadata.get("model_id"));
                    result.put("rankingDate", metadata.get("prediction_date"));
                    result.put("executionDate", metadata.get("execution_date"));
                }
            }
            return result;
        } catch (Exception exception) {
            throw new IllegalStateException("数据质量查询失败", exception);
        }
    }

    /**
     * 按上海时间和随包交易日历确定最近已完成交易日.
     *
     * @return 参考日期，日历缺失或无效时为空.
     */
    private LocalDate qualityReferenceDate() {
        ZonedDateTime now = ZonedDateTime.now(ZoneId.of("Asia/Shanghai"));
        LocalDate cutoff = now.toLocalDate();
        if (now.toLocalTime().isBefore(LocalTime.of(16, 0))) {
            cutoff = cutoff.minusDays(1);
        }
        InputStream input = MarketRepository.class.getResourceAsStream("/trade_dates.txt");
        if (input == null) {
            return null;
        }
        try (BufferedReader reader = new BufferedReader(new InputStreamReader(input, StandardCharsets.UTF_8))) {
            LocalDate previous = null;
            LocalDate latest = null;
            boolean hasCutoffYear = false;
            String line;
            while ((line = reader.readLine()) != null) {
                if (line.isBlank()) {
                    continue;
                }
                LocalDate date = LocalDate.parse(line.trim());
                if (previous != null && !date.isAfter(previous)) {
                    return null;
                }
                previous = date;
                if (date.getYear() == cutoff.getYear()) {
                    hasCutoffYear = true;
                }
                if (!date.isAfter(cutoff)) {
                    latest = date;
                }
            }
            if (!hasCutoffYear || latest == null || latest.getYear() < cutoff.getYear() - 1) {
                return null;
            }
            return latest;
        } catch (IOException | DateTimeParseException exception) {
            return null;
        }
    }

    /**
     * 确认日线目录中至少存在一个分区文件.
     *
     * @return 日线通配路径，不存在文件时为空.
     * @throws Exception 目录读取失败.
     */
    private String qualityDailySource() throws Exception {
        String source = dailySource();
        if (source == null) {
            return null;
        }
        Path directory = properties.marketDir().resolve(
                marketDirectoryAvailable("raw/daily") ? "raw/daily" : "daily");
        try (var partitions = Files.newDirectoryStream(directory, "code=*")) {
            for (Path partition : partitions) {
                if (Files.isRegularFile(partition.resolve("bars.parquet"))) {
                    return source;
                }
            }
        }
        return null;
    }

    /**
     * 将查询日期转换为接口字符串.
     *
     * @param value 查询日期.
     * @return 日期字符串，未知时为空.
     */
    private String dateString(Object value) {
        return value == null ? null : value.toString();
    }

    /**
     * 读取指定股票的日线历史。
     *
     * @param code 股票代码
     * @param limit 最大返回数量
     * @return 按日期倒序的日线
     */
    public List<Map<String, Object>> dailyBars(String code, int limit) {
        String normalizedCode = requireCode(code);
        String relative = "raw/daily/code=" + normalizedCode + "/bars.parquet";
        return readBars(relative, "trade_date", limit, 1000);
    }

    /**
     * 读取指定股票的五分钟行情。
     *
     * @param code 股票代码
     * @param limit 最大返回数量
     * @return 按时间倒序的五分钟行情
     */
    public List<Map<String, Object>> minuteBars(String code, int limit) {
        String normalizedCode = requireCode(code);
        String relative = "raw/minute5/code=" + normalizedCode + "/bars.parquet";
        return readBars(relative, "bar_end", limit, 2000);
    }

    /**
     * 从当前日线历史中查询交易日历。
     *
     * @param startDate 开始日期
     * @param endDate 结束日期
     * @return 升序交易日列表
     */
    public List<LocalDate> tradingDates(LocalDate startDate, LocalDate endDate) {
        String source = tradingCalendarSource();
        if (startDate == null || endDate == null || endDate.isBefore(startDate)
                || source == null) {
            return List.of();
        }
        return cachedTradingCalendar(source).stream()
                .filter(date -> !date.isBefore(startDate) && !date.isAfter(endDate))
                .toList();
    }

    /**
     * 读取并缓存完整交易日历，数据文件更新后自动重新加载。
     *
     * @param source 交易日历数据源
     * @return 升序交易日列表
     */
    private List<LocalDate> cachedTradingCalendar(String source) {
        long modified = source.contains("*") ? Long.MIN_VALUE : lastModified(source);
        List<LocalDate> cached = tradingCalendarCache;
        if (!cached.isEmpty() && source.equals(tradingCalendarCacheSource)
                && modified == tradingCalendarCacheModified) {
            return cached;
        }
        String sql = """
                SELECT DISTINCT CAST(trade_date AS DATE) AS trade_date
                FROM read_parquet(?, hive_partitioning = true)
                ORDER BY trade_date
                """;
        try (Connection connection = open(); PreparedStatement statement = connection.prepareStatement(sql)) {
            statement.setString(1, source);
            try (ResultSet resultSet = statement.executeQuery()) {
                List<LocalDate> dates = new ArrayList<>();
                while (resultSet.next()) {
                    dates.add(LocalDate.parse(resultSet.getString("trade_date")));
                }
                List<LocalDate> result = List.copyOf(dates);
                tradingCalendarCacheSource = source;
                tradingCalendarCacheModified = modified;
                tradingCalendarCache = result;
                return result;
            }
        } catch (Exception exception) {
            return List.of();
        }
    }

    public Map<String, Object> statistics() {
        Optional<String> latest = latestDailyDate();
        if (latest.isEmpty()) {
            return Map.of("available", false, "reason", "全市场日线分区尚未生成");
        }
        String source = dailySource();
        String sql = """
                SELECT count(*) AS total,
                       sum(CASE WHEN close > preclose THEN 1 ELSE 0 END) AS advances,
                       sum(CASE WHEN close < preclose THEN 1 ELSE 0 END) AS declines,
                       sum(CASE WHEN close = preclose THEN 1 ELSE 0 END) AS unchanged,
                       coalesce(sum(amount), 0) AS total_amount,
                       coalesce(sum(volume), 0) AS total_volume
                FROM read_parquet(?, hive_partitioning = true, union_by_name = true)
                WHERE CAST(trade_date AS DATE) = CAST(? AS DATE)
                """;
        try (Connection connection = open(); PreparedStatement statement = connection.prepareStatement(sql)) {
            statement.setString(1, source);
            statement.setString(2, latest.get());
            List<Map<String, Object>> values = rows(statement);
            Map<String, Object> result = new LinkedHashMap<>(values.isEmpty() ? Map.of() : values.get(0));
            result.put("available", true);
            result.put("asOfDate", latest.get());
            return result;
        } catch (Exception exception) {
            return Map.of(
                    "available", false,
                    "reason", "市场统计读取失败",
                    "asOfDate", latest.get());
        }
    }

    /**
     * 读取最新交易日的涨跌幅排名。
     *
     * @param limit 最大返回数量
     * @return 最新日线排名
     */
    public List<Map<String, Object>> latestDailyRanking(int limit) {
        String instruments = basicSource();
        if (instruments == null) {
            return List.of();
        }

        Optional<String> latest = latestDailyDate();
        String dailySource = dailySource();
        if (latest.isEmpty() || dailySource == null) return List.of();

        String sql = """
                WITH bars AS MATERIALIZED (
                    SELECT trade_date, code, close, preclose
                    FROM read_parquet(?, hive_partitioning = true)
                    WHERE CAST(trade_date AS DATE) = CAST(? AS DATE)
                      AND preclose IS NOT NULL AND preclose <> 0
                ),
                latest_date AS (
                    SELECT max(trade_date) AS trade_date
                    FROM bars
                )
                SELECT bars.trade_date AS period,
                       bars.code AS "stockCode",
                       instruments.code_name AS "stockName",
                       bars.close AS close,
                       bars.preclose AS preclose,
                       (bars.close - bars.preclose) / bars.preclose AS "returnRate"
                FROM bars
                INNER JOIN latest_date ON bars.trade_date = latest_date.trade_date
                LEFT JOIN read_parquet(?) AS instruments ON instruments.code = bars.code
                ORDER BY "returnRate" DESC, bars.code
                LIMIT ?
                """;
        try (Connection connection = open(); PreparedStatement statement = connection.prepareStatement(sql)) {
            int parameter = 1;
            statement.setString(parameter++, dailySource);
            statement.setString(parameter++, latest.get());
            statement.setString(parameter++, instruments);
            statement.setInt(parameter, Math.max(1, Math.min(limit, 100)));
            return rows(statement);
        } catch (Exception exception) {
            return List.of();
        }
    }

    private List<Map<String, Object>> readBars(
            String relativePath, String orderColumn, int limit, int maximum) {
        if (!marketAvailable(relativePath)) {
            return List.of();
        }
        String source = marketSource(relativePath);
        String sql = "SELECT * FROM read_parquet(?) ORDER BY " + orderColumn + " DESC LIMIT ?";
        try (Connection connection = open(); PreparedStatement statement = connection.prepareStatement(sql)) {
            statement.setString(1, source);
            statement.setInt(2, Math.max(1, Math.min(limit, maximum)));
            return rows(statement);
        } catch (Exception exception) {
            return List.of();
        }
    }

    private Optional<String> latestDailyDate() {
        String source = tradingCalendarSource();
        if (source == null) {
            return Optional.empty();
        }
        long modified = source.contains("*") ? Long.MIN_VALUE : lastModified(source);
        Optional<String> cached = latestDailyDateCache;
        if (cached != null && source.equals(latestDailyDateSource)
                && modified == latestDailyDateModified) {
            return cached;
        }
        String sql = "SELECT max(CAST(trade_date AS DATE)) AS latest_date FROM read_parquet(?, hive_partitioning = true)";
        try (Connection connection = open(); PreparedStatement statement = connection.prepareStatement(sql)) {
            statement.setString(1, source);
            List<Map<String, Object>> values = rows(statement);
            Object latest = values.isEmpty() ? null : values.get(0).get("latest_date");
            Optional<String> result = latest == null ? Optional.empty() : Optional.of(latest.toString());
            latestDailyDateSource = source;
            latestDailyDateModified = modified;
            latestDailyDateCache = result;
            return result;
        } catch (Exception exception) {
            return Optional.empty();
        }
    }

    /**
     * 读取行情文件的最后修改时间，用于判断最新日期缓存是否失效。
     *
     * @param source 行情文件路径
     * @return 文件修改时间，无法读取时返回最小值
     */
    private long lastModified(String source) {
        try {
            return Files.getLastModifiedTime(Path.of(source)).toMillis();
        } catch (Exception exception) {
            return Long.MIN_VALUE;
        }
    }

    /**
     * 校验并规范化股票代码。
     *
     * @param code 原始股票代码
     * @return 小写市场代码
     * @throws IllegalArgumentException 股票代码格式错误
     */
    private String requireCode(String code) {
        String normalizedCode = code == null ? "" : code.trim().toLowerCase();
        if (!CODE.matcher(normalizedCode).matches()) {
            throw new IllegalArgumentException("股票代码格式错误");
        }
        return normalizedCode;
    }

    /**
     * 打开临时 DuckDB 查询连接。
     *
     * @return DuckDB 连接
     * @throws Exception 连接创建失败
     */
    private Connection open() throws Exception {
        return DriverManager.getConnection("jdbc:duckdb:");
    }

    /**
     * 将行情相对路径解析为绝对路径。
     *
     * @param relativePath 行情目录下的相对路径
     * @return 规范化绝对路径
     */
    private String marketSource(String relativePath) {
        return properties.marketDir().toAbsolutePath().normalize().toString().replace('\\', '/')
                + "/" + relativePath;
    }

    /**
     * 返回当前股票基础信息快照，并兼容旧单文件路径。
     *
     * @return 基础信息文件路径，不可用时返回 null
     */
    private String basicSource() {
        if (marketAvailable(BASIC_RELATIVE)) return marketSource(BASIC_RELATIVE);
        if (marketAvailable(LEGACY_BASIC_RELATIVE)) return marketSource(LEGACY_BASIC_RELATIVE);
        return null;
    }

    /**
     * 返回按股票分区的当前日线数据通配路径。
     *
     * @return 日线通配路径，不可用时返回 null
     */
    private String dailySource() {
        if (marketDirectoryAvailable("raw/daily")) return marketSource(DAILY_PATTERN);
        if (marketDirectoryAvailable("daily")) return marketSource(LEGACY_DAILY_PATTERN);
        return null;
    }

    /**
     * 返回按股票分区的当前每日指标数据通配路径。
     *
     * @return 指标通配路径，不可用时返回 null
     */
    private String basicHistorySource() {
        if (marketDirectoryAvailable("derived/basic")) return marketSource(BASIC_HISTORY_PATTERN);
        if (marketDirectoryAvailable("daily_basic")) return marketSource(LEGACY_DAILY_BASIC_PATTERN);
        return null;
    }

    /**
     * 返回计算持有天数所需的交易日历数据源，优先使用单只代表股票文件。
     *
     * @return 交易日历文件或通配路径，不可用时返回 null
     */
    private String tradingCalendarSource() {
        String[] candidates = {
                "raw/daily/code=sh.600000/bars.parquet",
                "daily/code=sh.600000/bars.parquet"
        };
        for (String candidate : candidates) {
            if (marketAvailable(candidate)) {
                return marketSource(candidate);
            }
        }
        return dailySource();
    }

    /**
     * 判断路径是否为包含行情分区的目录。
     *
     * @param relativePath 行情目录下的相对路径
     * @return 目录存在时返回 true
     */
    private boolean marketDirectoryAvailable(String relativePath) {
        return Files.isDirectory(properties.marketDir().resolve(relativePath));
    }

    /**
     * 判断行情文件是否存在且为普通文件。
     *
     * @param relativePath 行情目录下的相对路径
     * @return 文件存在时返回 true
     */
    private boolean marketAvailable(String relativePath) {
        return Files.isRegularFile(properties.marketDir().resolve(relativePath));
    }

    private List<Map<String, Object>> rows(PreparedStatement statement) throws Exception {
        try (ResultSet resultSet = statement.executeQuery()) {
            List<Map<String, Object>> result = new ArrayList<>();
            int columns = resultSet.getMetaData().getColumnCount();
            while (resultSet.next()) {
                Map<String, Object> row = new LinkedHashMap<>();
                for (int index = 1; index <= columns; index++) {
                    row.put(resultSet.getMetaData().getColumnLabel(index), resultSet.getObject(index));
                }
                result.add(row);
            }
            return result;
        }
    }

    /**
     * 为股票总数和分页查询绑定相同的筛选参数.
     *
     * @param statement 查询语句.
     * @param dailyBasic 指标文件路径，允许为空.
     * @param instruments 股票目录文件路径.
     * @param daily 日线文件路径.
     * @param latest 最新日线日期.
     * @param metadata 当前模型排名元数据.
     * @param keyword 股票关键字.
     * @param minPrice 收盘价下限.
     * @param maxPrice 收盘价上限.
     * @param scope 权限范围.
     * @param status 权限状态.
     * @return 下一个参数位置.
     * @throws Exception 参数绑定失败.
     */
    private int bindActiveFilter(PreparedStatement statement, String dailyBasic, String instruments,
            String daily, String latest, Map<String, Object> metadata, String keyword,
            BigDecimal minPrice, BigDecimal maxPrice, String scope, String status) throws Exception {
        int index = 1;
        if (dailyBasic != null) {
            statement.setString(index++, dailyBasic);
        }
        statement.setString(index++, instruments);
        statement.setString(index++, daily);
        statement.setString(index++, latest);
        statement.setString(index++, latest);
        statement.setString(index++, (String) metadata.get("prediction_date"));
        statement.setString(index++, (String) metadata.get("execution_date"));
        statement.setString(index++, keyword);
        statement.setString(index++, "%" + keyword + "%");
        statement.setString(index++, "%" + keyword + "%");
        statement.setString(index++, "%" + keyword + "%");
        statement.setBigDecimal(index++, minPrice);
        statement.setBigDecimal(index++, minPrice);
        statement.setBigDecimal(index++, maxPrice);
        statement.setBigDecimal(index++, maxPrice);
        statement.setString(index++, scope);
        statement.setString(index++, scope);
        statement.setString(index++, status);
        statement.setString(index++, status);
        return index;
    }

    private Map<String, Object> emptyInstrumentPage(int page, int pageSize, String asOfDate) {
        Map<String, Object> result = new LinkedHashMap<>();
        result.put("items", List.of());
        result.put("total", 0);
        result.put("page", Math.max(1, page));
        result.put("pageSize", Math.max(1, Math.min(pageSize, 100)));
        result.put("asOfDate", asOfDate);
        return result;
    }

    /**
     * 将异常转换为安全的中文消息。
     *
     * @param exception 查询异常
     * @return 非空异常消息
     */
    private String safeMessage(Exception exception) {
        String message = exception.getMessage();
        return message == null || message.isBlank() ? "行情数据源无法读取" : message;
    }
}
// AI_GENERATE_END --------------------
