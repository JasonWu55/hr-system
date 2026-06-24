FROM python:3.12-slim

WORKDIR /app

# System deps kept minimal; agno + lancedb wheels are self-contained.
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Application code + RAG policy docs.
COPY . .

# Sensible container defaults (override via compose/env at runtime).
ENV OPENAI_BASE_URL="" \
    OPENAI_API_KEY="" \
    LLM_MODEL="gpt-5.2" \
    MCP_URL="http://hr-mcp:8000/mcp" \
    MCP_BEARER="local-dev-token" \
    OLLAMA_HOST="http://ollama:11434" \
    EMBED_MODEL="bge-m3" \
    AGENT_DB_PATH="/app/data/agent.db" \
    LANCEDB_PATH="/app/data/lancedb" \
    DOCS_PATH="/app/docs"

# Run the Telegram bot front-end (task 06). It fronts hr_agent.chat().
CMD ["python", "bot.py"]
