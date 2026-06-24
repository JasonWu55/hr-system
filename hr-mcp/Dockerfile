FROM python:3.12-slim

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY server.py .

EXPOSE 8000

# Configure via env: MCP_BEARER (auth token), HR_API_URL (downstream HR API base URL)
CMD ["python", "server.py"]
