FROM ghcr.io/astral-sh/uv:0.13.10 AS uv
FROM public.ecr.aws/lambda/python:3.12 AS base
COPY --from=uv /uv /usr/local/bin/uv
WORKDIR /var/task
COPY pyproject.toml uv.lock ./
RUN uv export --frozen --no-dev --no-emit-project --extra documents --extra orchestration --extra retrieval --extra observability -o /tmp/runtime.txt && \
    uv pip install --python /var/lang/bin/python3.12 --target /opt/python --require-hashes -r /tmp/runtime.txt && uv cache clean
COPY backend/app ./app
COPY deploy/runtime.py .
ENV PYTHONPATH=/var/task:/opt/python HOME=/tmp PYTHONDONTWRITEBYTECODE=1
FROM base AS worker
CMD ["runtime.handler"]
FROM base AS api
COPY --from=public.ecr.aws/awsguru/aws-lambda-adapter:1.1.0 /lambda-adapter /opt/extensions/lambda-adapter
ENV AWS_LWA_INVOKE_MODE=response_stream AWS_LWA_READINESS_CHECK_PATH=/health AWS_LWA_READINESS_CHECK_HEALTHY_STATUS=200
ENTRYPOINT ["/var/lang/bin/python3.12","-m","uvicorn"]
CMD ["runtime:api","--factory","--host","0.0.0.0","--port","8080","--no-access-log"]
