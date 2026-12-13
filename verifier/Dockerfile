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
# The elan v4.1.2 release archive, by digest.
RUN case "$(uname -m)" in \
        x86_64) digest=f81c2e48c1588d4612cd2c8851947898a45ac8d72748a07dff3a5694f1cf589b ;; \
        aarch64) digest=dd69d970f615ebe74e2a54cd193f8b7471d1d5facef624808f14f290dec8ee62 ;; \
    esac \
    && curl -sSfL -o /tmp/elan.tar.gz \
        "https://github.com/leanprover/elan/releases/download/v4.1.2/elan-$(uname -m)-unknown-linux-gnu.tar.gz" \
    && echo "$digest  /tmp/elan.tar.gz" | sha256sum -c - \
    && tar -xzf /tmp/elan.tar.gz -C /tmp \
    && /tmp/elan-init -y --no-modify-path --default-toolchain "$(cat /src/lean-toolchain)"

COPY proofs/ /src/
RUN cd /src && lake build timing-verifier && strip -o /timing-verifier .lake/build/bin/timing-verifier \
    && chmod 0555 /timing-verifier

FROM scratch
COPY --from=build /timing-verifier /verifier/timing-verifier
COPY verifier/python_driver.py /verifier/python_driver.py
