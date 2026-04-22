.PHONY: dev test seed demo lint

# install deps
install:
	uv sync --all-extras

# run API server
dev:
	PYTHONPATH=. uv run --python 3.11 python -m uvicorn api.main:app --reload --host 0.0.0.0 --port 8080

# run tests
test:
	PYTHONPATH=. uv run --python 3.11 python -m pytest tests/ -v

# seed testnet (connect, check account, approve builder code)
seed:
	PYTHONPATH=. uv run --python 3.11 python -m scripts.seed_testnet

# run demo scenario (offline, shows pricing + strategies)
demo:
	PYTHONPATH=. uv run --python 3.11 python -m scripts.demo_scenario

# lint
lint:
	uv run --python 3.11 ruff check .
	uv run --python 3.11 --all-extras python -m mypy core/ --ignore-missing-imports

# format
fmt:
	uv run --python 3.11 ruff format .
