-- DEV ONLY: drops every DarkTrace table. Then re-run schema.sql.
DROP VIEW IF EXISTS v_alerts_with_iocs, v_alert_severity_summary;
DROP TABLE IF EXISTS audit_log, siem_forwards, reports, blockchain_anchors,
  evidence_custody_log, evidence, investigations, case_alerts, cases,
  alert_history, alert_iocs, iocs, alerts, refresh_tokens, login_history,
  crawl_job, source, users CASCADE;
DROP SEQUENCE IF EXISTS usr_id_seq, src_id_seq, job_id_seq, alr_id_seq, ioc_id_seq,
  case_id_seq, inv_id_seq, evd_id_seq, anc_id_seq, rpt_id_seq;
DROP FUNCTION IF EXISTS set_updated_at();
