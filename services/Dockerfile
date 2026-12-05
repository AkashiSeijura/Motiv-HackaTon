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
COPY services/agent/answer_check.py ./services/agent/answer_check.py
COPY services/nlu ./services/nlu
CMD ["uvicorn", "services.nlu.main:app", "--host", "0.0.0.0", "--port", "8000"]

FROM base AS stand-mock
COPY dev/stand ./dev/stand
CMD ["uvicorn", "dev.stand.main:app", "--host", "0.0.0.0", "--port", "8080"]

FROM base AS tests
COPY contracts ./contracts
COPY services ./services
COPY dev/stand ./dev/stand
COPY eval ./eval
CMD ["sh", "-ec", "python -m unittest discover -v -s eval && python -m unittest -v eval.smoke"]
