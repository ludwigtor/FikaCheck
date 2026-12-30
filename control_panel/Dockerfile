# Built with the repo root as build context (see docker-compose.yml)
# so the API can share src/ modules with the reviewer.
FROM python:3.13-slim

WORKDIR /app

# Copy requirements first for caching
COPY control_panel/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Copy shared modules and backend code
COPY src/ ./src/
COPY control_panel/api.py .

# Expose port
EXPOSE 8080

# Run FastAPI
CMD ["python", "api.py"]
