FROM python:3.12-slim-bookworm
WORKDIR /app
ENV PYTHONUNBUFFERED=1 PIP_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple PLAYWRIGHT_DOWNLOAD_HOST=https://npmmirror.com/mirrors/playwright TZ=Asia/Shanghai
RUN pip install --no-cache-dir playwright==1.49.0 flask==3.1.0 Pillow==12.2.0 \
 && playwright install --with-deps --no-shell chromium \
 && rm -rf /var/lib/apt/lists/*
COPY app/server.py app/identity.py app/contacts.py app/chat_actions.py app/login_view.py app/avatars.py app/plans.py /app/
COPY app/static /app/static
EXPOSE 8800
CMD ["python", "/app/server.py"]
