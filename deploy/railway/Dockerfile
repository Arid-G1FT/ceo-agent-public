FROM python:3.12-slim-bookworm
WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 \
    CEO_AGENT_DB_BACKEND=sqlite CEO_AGENT_DB=/data/kernel/kernel.sqlite3 \
    CEO_AGENT_ARTIFACTS=/data/kernel/artifacts CEO_AGENT_BACKUPS=/data/kernel/backups \
    CEO_AGENT_LEDGER=/data/kernel/real-usage-ledger.json CEO_AGENT_MAX_REQUESTS=0 CEO_AGENT_MAX_TOKENS=0
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY services/ services/
COPY adapters/ adapters/
COPY packages/ packages/
COPY web-dashboard/ web-dashboard/
COPY start.py railway_scope.py deerflow_stdio.py deerflow_operator.py deerflow_channel.py ./
CMD ["python", "start.py"]
