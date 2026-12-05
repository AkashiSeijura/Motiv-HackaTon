FROM python:3.12-slim AS base
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /srv
COPY services/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

FROM base AS agent
COPY contracts ./contracts
COPY services/agent ./services/agent
CMD ["uvicorn", "services.agent.main:app", "--host", "0.0.0.0", "--port", "8000"]

FROM base AS nlu
COPY contracts ./contracts
COPY services/nlu ./services/nlu
CMD ["uvicorn", "services.nlu.main:app", "--host", "0.0.0.0", "--port", "8000"]

FROM base AS stand-mock
COPY dev/stand ./dev/stand
CMD ["uvicorn", "dev.stand.main:app", "--host", "0.0.0.0", "--port", "8080"]
