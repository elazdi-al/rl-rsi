# Build with benchmarks/runners as context after building verifier/Dockerfile.
FROM python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016
RUN apt-get update && apt-get install -y --no-install-recommends git ca-certificates \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /repo/benchmarks/runners
COPY fetch.py algotune_runner.py ./
RUN python fetch.py algotune
RUN apt-get update && apt-get install -y --no-install-recommends build-essential cmake ninja-build \
    && rm -rf /var/lib/apt/lists/*
RUN python -m venv /repo/.cache/venvs/algotune \
    && python -c "import algotune_runner as a; print(*a.REQS, sep='\\n')" > /tmp/requirements.txt \
    && /repo/.cache/venvs/algotune/bin/pip install --no-cache-dir -r /tmp/requirements.txt
COPY *.py ./
RUN python -c "import algotune_runner as a; (a.VENV / 'algotune-reqs.txt').write_text('\\n'.join(a.REQS))"
COPY --from=rl-rsi-verifier:1 /verifier/timing-verifier /repo/proofs/.lake/build/bin/timing-verifier
COPY --from=rl-rsi-verifier:1 /verifier/python_driver.py /repo/verifier/python_driver.py
RUN mkdir -p /srv/logs && chmod 700 /srv/logs
WORKDIR /repo
