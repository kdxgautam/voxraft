FROM python:3.15-slim-bookworm
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_NO_CACHE=1
RUN pip install --no-cache-dir uv==0.11.32
WORKDIR /app/voice_agent
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev
COPY worker.py turn_detection.py ./
RUN useradd --uid 10001 --create-home appuser
USER appuser
CMD [".venv/bin/python", "worker.py", "start"]
