FROM python:3.11-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

# 先装依赖，利用 Docker 层缓存
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# 拷贝应用包（含 templates/ 与 static/）
COPY dnsdrill ./dnsdrill

EXPOSE 8000

# 演练会话保存在进程内存中，固定单 worker；多线程处理页面与 API 请求
CMD ["gunicorn", "-w", "1", "-k", "gthread", "--threads", "8", \
     "-b", "0.0.0.0:8000", "--timeout", "30", "dnsdrill.web:create_app()"]
