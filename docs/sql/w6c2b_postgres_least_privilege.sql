-- =============================================================================
-- AirGuard AI W6c2b2a｜PostgreSQL 最小權限角色與 Schema Migration 分離 SQL 草稿
-- =============================================================================
-- 注意：
-- 1. 本檔僅為 W6c2b2b 經專案負責人書面核准後於受控雲端資料庫（如 Neon Free）手動建立
--    最小權限角色之參考草稿；W6c2b2a 階段未建立任何雲端資料庫，僅於 GitHub Actions
--    暫時性 PostgreSQL 16 容器驗證對應權限隔離契約。
-- 2. 請將 <STRONG_PASSWORD_*> 替換為高熵隨機密碼並只存放於對應伺服器 Secrets：
--    - airguard_migrator   ：僅部署／遷移期手動執行 ensure_schema()，絕不掛載於線上 API 或排程
--    - airguard_collector  ：僅供每小時 AQX_P_432 收集器使用（AIRGUARD_POSTGRES_AUTO_MIGRATE=false）
--    - airguard_api_reader ：僅供 Vercel FastAPI 後端唯讀查詢使用（AIRGUARD_POSTGRES_AUTO_MIGRATE=false）
-- 3. 正式非本機連線一律強制 sslmode=require（由 PostgresHourlyObservationStore 自動強化）。
-- =============================================================================

-- 1) 建立三組最小權限角色（請依目標雲端供應商調整角色建立語法）
CREATE ROLE airguard_migrator LOGIN PASSWORD '<STRONG_PASSWORD_MIGRATOR>';
CREATE ROLE airguard_collector LOGIN PASSWORD '<STRONG_PASSWORD_COLLECTOR>';
CREATE ROLE airguard_api_reader LOGIN PASSWORD '<STRONG_PASSWORD_API_READER>';

-- 收斂預設 PUBLIC 權限，杜絕非授權建立物件
REVOKE CREATE ON SCHEMA public FROM PUBLIC;

-- 2) Migration Admin 角色（僅維護期建立／遷移表格）
GRANT USAGE, CREATE ON SCHEMA public TO airguard_migrator;

-- (由 airguard_migrator 執行 PostgresHourlyObservationStore.ensure_schema() 建表後，再套用以下授權)

-- 3) Collector Writer 角色（SELECT / INSERT / DELETE，無 CREATE / DROP / ALTER DDL 權限）
GRANT USAGE ON SCHEMA public TO airguard_collector;
GRANT SELECT, INSERT, DELETE ON TABLE hourly_pm25_observations TO airguard_collector;
GRANT SELECT, INSERT, DELETE ON TABLE hourly_ingest_audit TO airguard_collector;
GRANT SELECT ON TABLE hourly_store_schema_migrations TO airguard_collector;
GRANT USAGE, SELECT ON SEQUENCE hourly_pm25_observations_arrival_seq_seq TO airguard_collector;
GRANT USAGE, SELECT ON SEQUENCE hourly_ingest_audit_audit_id_seq TO airguard_collector;

-- 4) API Runtime Read-Only 角色（僅 SELECT，無法竄改或刪除觀測／稽核資料，無法執行 DDL）
GRANT USAGE ON SCHEMA public TO airguard_api_reader;
GRANT SELECT ON TABLE hourly_pm25_observations TO airguard_api_reader;
GRANT SELECT ON TABLE hourly_store_schema_migrations TO airguard_api_reader;
REVOKE ALL ON TABLE hourly_ingest_audit FROM airguard_api_reader;
