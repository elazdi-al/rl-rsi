# Build from the repository root: docker build -t rl-rsi-gate:1 -f gate/Dockerfile .
# Tasks copy the result into their verifier image: COPY --from=rl-rsi-gate:1 /gate /gate
FROM ubuntu:24.04@sha256:008173c23f95b170204355c12626cb5a965d779a7e1283b09e9cffbb1bf33ca3 AS build
RUN apt-get update && apt-get install -y --no-install-recommends binutils ca-certificates curl git \
    && rm -rf /var/lib/apt/lists/*
ENV ELAN_HOME=/opt/elan PATH=/opt/elan/bin:$PATH
COPY lean/lean-toolchain /src/lean-toolchain
RUN curl -sSfL https://raw.githubusercontent.com/leanprover/elan/master/elan-init.sh \
    | sh -s -- -y --no-modify-path --default-toolchain "$(cat /src/lean-toolchain)"
COPY lean/ /src/
RUN cd /src && lake build receipt && strip -o /receipt .lake/build/bin/receipt

FROM scratch
COPY --from=build /receipt /gate/receipt
COPY gate/gate.py /gate/gate.py
