PY ?= python

.PHONY: help venv install env up down build logs migrate revision test cov lint typecheck fmt samples clean

help:
	@echo "make venv      - create .venv with Python 3.12"
	@echo "make install   - install project + dev dependencies"
	@echo "make env       - copy .env.example to .env if missing"
	@echo "make up        - docker compose up --build"
	@echo "make down      - docker compose down"
	@echo "make migrate   - alembic upgrade head"
	@echo "make test      - run pytest"
	@echo "make cov       - run pytest with coverage report"
	@echo "make lint      - ruff check"
	@echo "make typecheck - mypy app"

venv:
	py -3.12 -m venv .venv

install:
	$(PY) -m pip install -e ".[dev]"

env:
	@if [ ! -f .env ]; then cp .env.example .env; fi

up:
	docker compose up --build

down:
	docker compose down

build:
	docker compose build

logs:
	docker compose logs -f app

migrate:
	$(PY) -m alembic upgrade head

revision:
	$(PY) -m alembic revision --autogenerate -m "$(m)"

test:
	$(PY) -m pytest

cov:
	$(PY) -m pytest --cov=app --cov-report=term-missing --cov-report=xml

lint:
	$(PY) -m ruff check app tests

typecheck:
	$(PY) -m mypy app

fmt:
	$(PY) -m ruff format app tests

samples:
	$(PY) sample_data/generate_samples.py

clean:
	rm -rf .pytest_cache .ruff_cache .mypy_cache .coverage htmlcov coverage.xml
