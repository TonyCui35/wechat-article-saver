FROM mcr.microsoft.com/playwright/python:v1.40.0-jammy

WORKDIR /app

# 安装依赖
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# 安装 Chromium
RUN playwright install chromium

# 复制应用代码
COPY app.py .
COPY templates templates/

# 创建数据目录
RUN mkdir -p /app/data/articles

# 环境变量
ENV DATA_DIR=/app/data
ENV PYTHONUNBUFFERED=1

# 暴露端口
EXPOSE 5000

# 启动命令
CMD ["python", "app.py"]
