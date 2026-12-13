FROM python:3.12-slim

# 從官方映像檔取得 uv，版本與本機一致
COPY --from=ghcr.io/astral-sh/uv:0.13 /uv /uvx /bin/

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    PYTHONUNBUFFERED=1

WORKDIR /app

# 先只安裝依賴，讓原始碼變動時可沿用快取層
COPY pyproject.toml uv.lock .python-version ./
RUN uv sync --locked --no-dev --no-install-project

COPY src ./src
RUN uv sync --locked --no-dev

# 以非 root 使用者執行；/data 由 named volume 掛載，首次掛載會沿用此擁有者
RUN useradd --system --uid 10001 app && mkdir /data && chown app /data
USER app

ENV PATH="/app/.venv/bin:$PATH" \
    DB_URL="sqlite+aiosqlite:////data/cyclekeep.db"

CMD ["python", "-m", "cyclekeep"]
