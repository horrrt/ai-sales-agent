# The sandbox MCP tool server for the Fleet agent. Build from the repo root (the server reads data/).
#   docker build -t sales-tools . && docker run -p 8080:8080 sales-tools
FROM python:3.12-slim
COPY --from=ghcr.io/astral-sh/uv:0.5 /uv /usr/local/bin/uv
WORKDIR /app
COPY mcp/pyproject.toml mcp/uv.lock mcp/
RUN cd mcp && uv sync --frozen --no-dev --no-install-project
COPY mcp/ mcp/
COPY data/ data/
# The tools read loss reasons and the interaction schema from schemas/ at import time.
COPY schemas/ schemas/
# The deployed sandbox's leads are the 12 simulated prospects (simulator/personas): real-looking research, a
# homepage screenshot each, and LLM replies to the emails actually sent. Their addresses are .sandbox.test.
COPY simulator/ simulator/
ENV SALES_LEADS=personas
# The deployed sandbox runs on the fictional demo customer (Kvitto), so no TODO brief blocks outreach.
RUN cp data/customer_brief.demo.json data/customer_brief.json
# The deployed team is the demo team plus our real Slack salesperson (rep-4). Tests and evals keep reps.demo.json.
RUN cp data/reps.deploy.json data/reps.json
ENV HOST=0.0.0.0 PORT=8080
EXPOSE 8080
WORKDIR /app/mcp
CMD ["uv", "run", "--frozen", "--no-dev", "python", "-m", "sales_tools.server"]
