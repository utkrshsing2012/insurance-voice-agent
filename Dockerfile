FROM python:3.13-slim
# PostgreSQL refuses to run as root.
RUN useradd --create-home app
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY premium_agent premium_agent
USER app
CMD ["python", "-m", "premium_agent.web"]
