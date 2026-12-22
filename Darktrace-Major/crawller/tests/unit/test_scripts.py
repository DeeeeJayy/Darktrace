"""The runnable scripts: demo, seed/load sources, init_db, resume."""
from __future__ import annotations

import json
import runpy

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from scripts import demo as demo_script
from scripts import init_db, load_sources, seed_sources
from src.registry.db import Base
from src.registry.models import Source
from src.registry.service import RegistryService


@pytest.fixture
def db(monkeypatch):
    eng = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(eng)
    Session = sessionmaker(bind=eng)
    monkeypatch.setattr(seed_sources, "SessionLocal", Session)
    monkeypatch.setattr(load_sources, "SessionLocal", Session)
    yield Session
    eng.dispose()


def test_demo_runs_end_to_end(capsys):
    demo_script._run_demo()
    out = capsys.readouterr().out
    assert "Success rate      : 100%" in out
    assert "Errors            : 0" in out and "Ingested          : 6" in out


def test_seed_sources_is_idempotent_and_does_not_mutate_module_data(db, capsys):
    before = json.dumps(seed_sources.SOURCES, sort_keys=True)
    seed_sources.main()
    seed_sources.main()
    out = capsys.readouterr().out
    assert out.count("Registered:") == 3 and out.count("Already exists:") == 3
    assert json.dumps(seed_sources.SOURCES, sort_keys=True) == before
    s = db()
    assert s.query(Source).count() == 3
    forum = s.query(Source).filter(Source.url.endswith("forum_a")).one()
    assert forum.crawl_policy["rate_ppm"] == 10 and forum.crawl_policy["respect_robots"] is True
    s.close()


def test_load_sources_honours_auth_gate(db, capsys, tmp_path):
    cfg = tmp_path / "s.json"
    cfg.write_text(json.dumps([
        {"name": "ok", "url": "http://a.test/x", "auth_ref": "AUTH-1"},
        {"name": "noauth", "url": "http://b.test/x", "auth_ref": ""},
        {"name": "badurl", "url": "ftp://c.test/x", "auth_ref": "AUTH-2"},
    ]))
    load_sources.main(str(cfg))
    assert "registered=1 skipped=1 errors=1" in capsys.readouterr().out
    s = db()
    assert [x.url for x in RegistryService(s).list_queueable_sources()] == ["http://a.test/x"]
    s.close()


def test_shipped_sources_config_is_valid(db, capsys):
    load_sources.main("config/sources.json")
    assert "registered=3 skipped=1 errors=0" in capsys.readouterr().out


def test_init_db_creates_tables(monkeypatch, capsys):
    eng = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    monkeypatch.setattr("src.registry.db.engine", eng)
    monkeypatch.setattr(init_db, "engine", eng)
    runpy.run_path("scripts/init_db.py", run_name="__main__")
    assert "Database tables created." in capsys.readouterr().out
    assert {"sources", "crawl_jobs"} <= set(Base.metadata.tables)
    eng.dispose()


def test_resume_script_reports_json(monkeypatch, capsys):
    import src.pipeline.runner as runner

    monkeypatch.setattr(runner, "resume_interrupted_crawls", lambda: {"interrupted": 0, "rerun": [], "errors": []})
    runpy.run_path("scripts/resume_crawls.py", run_name="__main__")
    assert json.loads(capsys.readouterr().out)["interrupted"] == 0
