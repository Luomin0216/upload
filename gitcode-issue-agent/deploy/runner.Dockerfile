FROM python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends git ca-certificates bash && rm -rf /var/lib/apt/lists/*
# SDK / tools 必须同一次安装，保证版本匹配。真实试运行后固定版本。
RUN pip install --no-cache-dir openhands-sdk openhands-tools
COPY sandbox/runner.py /opt/runner.py
RUN useradd -u 10001 -m agent
USER 10001:10001
ENV HOME=/tmp/agent-home PYTHONDONTWRITEBYTECODE=1
ENTRYPOINT ["python","/opt/runner.py"]
