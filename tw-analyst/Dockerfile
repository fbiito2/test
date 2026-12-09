# tw-analyst 的容器映像檔：給 Synology Container Manager 或任何 Docker 主機用。
# docker-compose.yml 會用這個檔案建置；用法見 README「在 Synology NAS 上常駐執行」。
ARG BASE_IMAGE=python:3.13-slim
FROM ${BASE_IMAGE}

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app
# 以可編輯模式安裝：程式從 /app 執行，設定、資料、報告的預設位置就是 /app/config、/app/data、/app/reports
COPY pyproject.toml README.md ./
COPY src ./src
RUN pip install -e ".[postgres]"
COPY config ./config

ENTRYPOINT ["twanalyst"]
CMD ["schedule"]
