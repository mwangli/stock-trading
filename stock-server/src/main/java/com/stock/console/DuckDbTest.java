package com.stock.console;

import java.sql.*;

public class DuckDbTest {
    public static void main(String[] args) throws Exception {
        String market = "d:/stock-trading4/data/market";
        try (Connection conn = DriverManager.getConnection("jdbc:duckdb:")) {
            // 1. basic 文件
            try (PreparedStatement ps = conn.prepareStatement("SELECT count(*) FROM read_parquet(?)")) {
                ps.setString(1, market + "/raw/stock/stocks.parquet");
                ResultSet rs = ps.executeQuery(); rs.next();
                System.out.println("1. basic file OK, count=" + rs.getInt(1));
            } catch (Exception e) {
                System.out.println("1. basic FAIL: " + e.getMessage());
            }

            // 2. glob 路径（旧方式，应该失败）
            try (PreparedStatement ps = conn.prepareStatement(
                "SELECT count(*) FROM read_parquet(?, hive_partitioning=true)")) {
                ps.setString(1, market + "/raw/daily/code=*/bars.parquet");
                ResultSet rs = ps.executeQuery(); rs.next();
                System.out.println("2. glob path OK, count=" + rs.getInt(1));
            } catch (Exception e) {
                System.out.println("2. glob FAIL: " + e.getMessage());
            }

            // 3. 目录路径（新方式）
            try (PreparedStatement ps = conn.prepareStatement(
                "SELECT count(*) FROM read_parquet(?, hive_partitioning=true)")) {
                ps.setString(1, market + "/raw/daily/");
                ResultSet rs = ps.executeQuery(); rs.next();
                System.out.println("3. dir path OK, count=" + rs.getInt(1));
            } catch (Exception e) {
                System.out.println("3. dir FAIL: " + e.getMessage());
            }

            // 4. indicators 目录
            try (PreparedStatement ps = conn.prepareStatement(
                "SELECT count(*) FROM read_parquet(?, hive_partitioning=true)")) {
                ps.setString(1, market + "/derived/basic/");
                ResultSet rs = ps.executeQuery(); rs.next();
                System.out.println("4. indicators dir OK, count=" + rs.getInt(1));
            } catch (Exception e) {
                System.out.println("4. indicators FAIL: " + e.getMessage());
            }

            // 5. statistics 完整查询（目录路径）
            try (PreparedStatement ps = conn.prepareStatement(
                "SELECT count(*) FROM read_parquet(?, hive_partitioning=true, union_by_name=true) " +
                "WHERE CAST(trade_date AS DATE) = CAST(? AS DATE)")) {
                ps.setString(1, market + "/raw/daily/");
                ps.setString(2, "2026-12-12");
                ResultSet rs = ps.executeQuery(); rs.next();
                System.out.println("5. statistics OK, total=" + rs.getInt(1));
            } catch (Exception e) {
                System.out.println("5. statistics FAIL: " + e.getMessage());
            }

            // 6. 带 INNER JOIN 的 instruments 查询（目录路径）
            try (PreparedStatement ps = conn.prepareStatement(
                "SELECT count(*) FROM read_parquet(?) AS inst " +
                "INNER JOIN read_parquet(?, hive_partitioning=true) AS bars " +
                "ON bars.code = inst.code AND CAST(bars.trade_date AS DATE) = CAST(? AS DATE) " +
                "WHERE inst.security_type = '1' AND coalesce(inst.status, '') IN ('', '1')")) {
                ps.setString(1, market + "/raw/stock/stocks.parquet");
                ps.setString(2, market + "/raw/daily/");
                ps.setString(3, "2026-12-12");
                ResultSet rs = ps.executeQuery(); rs.next();
                System.out.println("6. join query OK, count=" + rs.getInt(1));
            } catch (Exception e) {
                System.out.println("6. join FAIL: " + e.getMessage());
            }
        }
        System.out.println("\n=== DONE ===");
    }
}
