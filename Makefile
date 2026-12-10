.PHONY: install dev test lint migrate demo clean logs help assist

help:
	@echo ""
	@echo "  AutoApply — Makefile targets"
	@echo "  ─────────────────────────────────────────────"
	@echo "  make install   Install Python + Node deps"
	@echo "  make dev       Start all services (Docker)"
	@echo "  make test      Run backend test suite"
	@echo "  make lint      Lint backend with ruff"
	@echo "  make migrate   Run DB migrations (Alembic)"
	@echo "  make demo      Dry-run pipeline simulation"
	@echo "  make logs      Tail Docker logs"
	@echo "  make assist    Assisted apply helper (run on your Mac, opens a browser)"
	@echo "  make clean     Remove containers + volumes"
	@echo ""

install:
	cd backend && ../venv/bin/pip install -r requirements-dev.txt
	cd backend && ../venv/bin/playwright install chromium
	cd frontend && npm install

dev:
	docker-compose up --build

test:
	cd backend && ../venv/bin/python -m pytest tests/ -v --asyncio-mode=auto

lint:
	cd backend && ../venv/bin/python -m ruff check . --fix

migrate:
	cd backend && ../venv/bin/alembic upgrade head

demo:
	./venv/bin/python scripts/demo_pipeline.py --dry-run

assist:
	cd backend && ../venv/bin/python -m tools.assisted_apply

logs:
	docker-compose logs -f

clean:
	docker-compose down -v --remove-orphans
