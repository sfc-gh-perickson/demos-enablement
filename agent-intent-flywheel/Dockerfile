# Agent Flywheel app: the React UI is built in a Node stage, then served by the FastAPI server.
#   docker build -t agent-flywheel .
#   docker run --rm -p 9000:9000 -v ~/.snowflake:/home/flywheel/.snowflake:ro \
#     -e SNOWFLAKE_CONNECTION=<connection> -e FLYWHEEL_DB=<database> [-e FLYWHEEL_SCHEMA=<schema>] \
#     -e FLYWHEEL_WAREHOUSE=<warehouse> agent-flywheel
# The deploy scripts run in the same image (snowflake-connector-python, no Snowflake CLI needed), e.g.
#   docker run --rm -v ~/.snowflake:/home/flywheel/.snowflake:ro -e SNOWFLAKE_CONNECTION=<connection> \
#     -e FLYWHEEL_DB=<database> -e FLYWHEEL_WAREHOUSE=<warehouse> agent-flywheel python scripts/deploy.py --no-agent
# Cortex Code (expected-answer drafting, Improve) runs inside Snowflake, so no Cortex Code CLI is installed here.

FROM node:20-slim AS web
WORKDIR /web
COPY app/web/package.json app/web/package-lock.json ./
RUN npm ci --include=dev
COPY app/web/ ./
RUN npm run build

FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 HOST=0.0.0.0 PORT=9000
WORKDIR /srv
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt
COPY app/ app/
COPY sql/ sql/
COPY scripts/ scripts/
COPY config/env.example.yaml config/
COPY --from=web /web/dist app/web/dist
RUN useradd --create-home flywheel && mkdir -p /home/flywheel/.snowflake && chown -R flywheel /srv /home/flywheel
USER flywheel
EXPOSE 9000
CMD ["python", "app/server.py"]
