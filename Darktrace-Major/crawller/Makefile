.PHONY: install test lint cov demo benchmark run-mock worker beat

PY ?= python

install:
	$(PY) -m pip install -r requirements-dev.txt

lint:
	$(PY) -m ruff check .

test:
	$(PY) -m pytest

cov:
	$(PY) -m pytest --cov=src --cov-report=term-missing

demo:
	$(PY) scripts/demo.py

benchmark:
	$(PY) scripts/benchmark.py

run-mock:
	$(PY) scripts/mock_backend.py

worker:
	celery -A src.crawler.queue.celery_app worker -Q crawl,health,scheduler -l INFO

beat:
	celery -A src.crawler.queue.celery_app beat -l INFO
