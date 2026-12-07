FROM ubuntu:24.04@sha256:008173c23f95b170204355c12626cb5a965d779a7e1283b09e9cffbb1bf33ca3
RUN apt-get update && apt-get install -y --no-install-recommends python3 ca-certificates curl libatomic1 \
    && rm -rf /var/lib/apt/lists/* \
    && curl -fsSL https://files.pythonhosted.org/packages/b9/54/dd730b32ea14ea797530a4479b2ed46a6fb250f682a9cfb997e968bf0261/networkx-3.4.2-py3-none-any.whl -o /tmp/nx.whl \
    && echo 'df5d4365b724cf81b8c6a7312509d0c22386097011ad1abe274afd5e9d3bbc5f  /tmp/nx.whl' | sha256sum -c - \
    && python3 -m zipfile -e /tmp/nx.whl /usr/local/lib/python3.12/dist-packages && rm /tmp/nx.whl
COPY adapters/*.py /opt/timing/adapters/
COPY run.py /opt/timing/run.py
ENTRYPOINT ["python3", "-I", "-u", "/opt/timing/run.py"]
