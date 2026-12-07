# Build from the repository root:
#   docker build -t rl-rsi-verifier:1 -f verifier/Dockerfile .
#
# Harbor tasks copy the compiled native Lean verifier and minimal Python driver into their verifier image:
#   COPY --from=rl-rsi-verifier:1 /verifier /verifier

FROM ubuntu:24.04@sha256:008173c23f95b170204355c12626cb5a965d779a7e1283b09e9cffbb1bf33ca3 AS build
RUN apt-get update && apt-get install -y --no-install-recommends binutils ca-certificates curl gcc git libc6-dev \
    && rm -rf /var/lib/apt/lists/*

ENV ELAN_HOME=/opt/elan PATH=/opt/elan/bin:$PATH
COPY proofs/lean-toolchain /src/lean-toolchain
RUN curl -sSfL https://raw.githubusercontent.com/leanprover/elan/master/elan-init.sh \
    | sh -s -- -y --no-modify-path --default-toolchain "$(cat /src/lean-toolchain)"

COPY proofs/ /src/
RUN cd /src && lake build timing-verifier && strip -o /timing-verifier .lake/build/bin/timing-verifier \
    && chmod 0555 /timing-verifier

FROM scratch
COPY --from=build /timing-verifier /verifier/timing-verifier
COPY verifier/python_driver.py /verifier/python_driver.py
