.PHONY: start stop setup lint format type-check test check-all

# 起動
start:
	@./start.sh

# 停止
stop:
	@pkill -f "uvicorn app.main:app" 2>/dev/null || true
	@pkill -f "next dev" 2>/dev/null || true
	@echo "停止しました"

# 初回セットアップ
setup:
	@./setup.sh

# Lint (backend: ruff + mypy, frontend: eslint)
# backend ツールはプロジェクト venv 経由で呼ぶ（グローバル PATH 上の別バージョンとの
# 不整合を避ける。venv に dev 依存・型スタブが揃っている前提）
lint:
	@echo "=== Backend: ruff check ==="
	cd backend && ruff check .
	@echo "=== Backend: mypy ==="
	cd backend && venv/bin/python -m mypy app/
	@echo "=== Frontend: eslint ==="
	cd frontend && npx eslint . --ext .ts,.tsx

# Format (backend: ruff format, frontend: prettier)
format:
	@echo "=== Backend: ruff format ==="
	cd backend && ruff format .
	@echo "=== Frontend: prettier ==="
	cd frontend && npx prettier --write "**/*.{ts,tsx,js,jsx,json,css,md}"

# Type check (backend: mypy)
type-check:
	@echo "=== Backend: mypy ==="
	cd backend && venv/bin/python -m mypy app/

# Test (backend: pytest)
test:
	@echo "=== Backend: pytest ==="
	cd backend && venv/bin/python -m pytest tests/ -v

# Run all checks
check-all: lint type-check test
	@echo "=== All checks passed ==="
