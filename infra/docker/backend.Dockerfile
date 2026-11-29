FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
  PYTHONUNBUFFERED=1

WORKDIR /workspace
ARG REQUIREMENTS
COPY data/pipelines/requirements.txt ./data/pipelines/requirements.txt
COPY ${REQUIREMENTS} ${REQUIREMENTS}
RUN pip install --no-cache-dir -r "${REQUIREMENTS}"