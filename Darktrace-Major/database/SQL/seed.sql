-- Sample data for DEV/testing. Run AFTER schema.sql (re-runnable).
-- password_hash is a dummy placeholder, NOT a real hash.
INSERT INTO users (usr_id, username, email, password_hash, role, mfa_enabled) VALUES
  ('usr_001','admin',   'admin@darktrace.local',   '$2b$12$DUMMYHASHDUMMYHASHDUMMYHASHDUMMYHASHDUMMYHASHDUMMYHA','sysadmin',true),
  ('usr_002','analyst1','analyst1@darktrace.local','$2b$12$DUMMYHASHDUMMYHASHDUMMYHASHDUMMYHASHDUMMYHASHDUMMYHA','analyst',false),
  ('usr_003','invest1', 'invest1@darktrace.local', '$2b$12$DUMMYHASHDUMMYHASHDUMMYHASHDUMMYHASHDUMMYHASHDUMMYHA','investigator',false)
ON CONFLICT DO NOTHING;

INSERT INTO source (source_id, name, source_type, onion_addr, auth_ref, crawl_policy, created_by) VALUES
  ('src_001','Local Dev Forum','forum','http://localhost:9000/dev-source','auth_rec_001',
   '{"max_depth":2,"rate_limit_rps":1}','usr_001')
ON CONFLICT DO NOTHING;

INSERT INTO crawl_job (job_id, intent_id, source_id, kind) VALUES
  ('job_001','ci_001','src_001','manual')
ON CONFLICT DO NOTHING;

INSERT INTO alerts (alert_id, title, severity, details, source_id, job_id, created_by) VALUES
  ('alr_001','Leaked credentials for corp domain','high','Dump of 1,200 credentials found.','src_001','job_001','usr_002'),
  ('alr_002','Malware listing targeting banks','critical','Loader advertised on forum.','src_001','job_001','usr_002'),
  ('alr_003','Brand mention in paste site','low','Low-confidence brand mention.','src_001','job_001','usr_002')
ON CONFLICT DO NOTHING;

INSERT INTO iocs (ioc_id, ioc_type, value) VALUES
  ('ioc_001','domain','evil-example.test'),
  ('ioc_002','ip','203.0.113.10'),
  ('ioc_003','email','dropper@evil-example.test')
ON CONFLICT DO NOTHING;
INSERT INTO alert_iocs VALUES ('alr_001','ioc_001'),('alr_001','ioc_003'),('alr_002','ioc_001'),('alr_002','ioc_002')
ON CONFLICT DO NOTHING;

INSERT INTO alert_history (alert_id, old_status, new_status, changed_by, note) VALUES
  ('alr_001','new','under_review','usr_002','Picked up for triage');
UPDATE alerts SET status='under_review', reviewed_by='usr_002', reviewed_at=now() WHERE alert_id='alr_001';

INSERT INTO cases (case_id, title, description, priority, owner_id) VALUES
  ('case_001','Credential leak - corp domain','Investigate leak and scope exposure','high','usr_003')
ON CONFLICT DO NOTHING;
INSERT INTO case_alerts (case_id, alert_id, linked_by) VALUES ('case_001','alr_001','usr_003') ON CONFLICT DO NOTHING;
INSERT INTO investigations (investigation_id, case_id, title, lead_id) VALUES
  ('inv_001','case_001','Initial scoping','usr_003') ON CONFLICT DO NOTHING;

-- move id sequences past the hand-inserted ids
SELECT setval('usr_id_seq', 3), setval('src_id_seq', 1), setval('job_id_seq', 1),
       setval('alr_id_seq', 3), setval('ioc_id_seq', 3),
       setval('case_id_seq', 1), setval('inv_id_seq', 1);
