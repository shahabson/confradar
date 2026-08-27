# ConfRadar development targets. Run with `make <target>`.

.PHONY: dev migrate seed test revision agent agent-dry agent-review export-seed

agent:          ## check the community feeds and queue proposals for review
	uv run python -m agent run

agent-dry:      ## same, but only print what would be proposed (writes nothing)
	uv run python -m agent run --dry-run

agent-review:   ## review pending proposals in the terminal (or use /admin)
	uv run python -m agent review

dev:            ## run the site locally with auto-reload on http://localhost:8000
	uv run uvicorn app.main:app --reload --port 8000

migrate:        ## apply all pending database migrations
	uv run alembic upgrade head

revision:       ## autogenerate a new migration after editing app/models.py (usage: make revision m="add column x")
	uv run alembic revision --autogenerate -m "$(m)"

seed:           ## (re)load data/seed/*.yaml into the database
	uv run python -m app.seed

export-seed:    ## write the CURRENT database back to data/seed/*.yaml (run after edits/approvals)
	uv run python -m app.export_seed

test:           ## run the test suite
	uv run pytest -q
