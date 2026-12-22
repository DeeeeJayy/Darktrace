-- Ready-to-use queries mapped to API endpoints (use $1,$2... params in backend).
-- Core users/source/crawl_job CRUD already lives in backend/db_utils.py.

-- POST /auth/token: after verifying hash, log the attempt
-- INSERT INTO login_history (usr_id,username_attempted,success,failure_reason,ip_address,user_agent) VALUES ($1,$2,$3,$4,$5,$6);
-- UPDATE users SET last_login_at=now() WHERE usr_id=$1;

-- GET /dashboard/summary
SELECT * FROM v_alert_severity_summary;

-- GET /alerts (latest first)
SELECT * FROM v_alerts_with_iocs ORDER BY detected_at DESC LIMIT 50;

-- Review an alert -> run both in ONE transaction
-- BEGIN;
--   INSERT INTO alert_history (alert_id,old_status,new_status,changed_by,note)
--     SELECT alert_id,status,$2,$3,$4 FROM alerts WHERE alert_id=$1;
--   UPDATE alerts SET status=$2, reviewed_by=$3, reviewed_at=now() WHERE alert_id=$1;
-- COMMIT;

-- Threat history of one alert
SELECT h.changed_at, h.old_status, h.new_status, u.username AS changed_by, h.note
FROM alert_history h LEFT JOIN users u ON u.usr_id = h.changed_by
WHERE h.alert_id = 'alr_001'
ORDER BY h.changed_at DESC;

-- GET /sources
SELECT * FROM source WHERE status='active';

-- Brute-force check: failed logins per IP in last 15 min
SELECT ip_address, COUNT(*) AS failures
FROM login_history
WHERE success=false AND attempted_at > now() - interval '15 minutes'
GROUP BY ip_address HAVING COUNT(*) >= 5;

-- IOCs seen in more than one alert (correlation)
SELECT i.ioc_type, i.value, COUNT(*) AS alert_count
FROM iocs i JOIN alert_iocs ai USING (ioc_id)
GROUP BY i.ioc_id HAVING COUNT(*) > 1;

-- Source trace: alerts raised per source
SELECT s.source_id, s.name, COUNT(a.alert_id) AS alerts
FROM source s LEFT JOIN alerts a ON a.source_id = s.source_id GROUP BY s.source_id;
