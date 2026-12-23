# مجلس القراء — عامل تشغيل طويل (long polling) بدون بورت عام
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    TZ=Africa/Cairo

WORKDIR /app

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

# قاعدة البيانات والنسخ الاحتياطية وملفات الكاش تُكتب داخل /data
# حتى تبقى بعد كل إعادة نشر (اربط وحدة تخزين Volume على /data)
ENV DATABASE_URL=sqlite+aiosqlite:////data/majlis.db \
    WEBHOOK_ENABLED=false
RUN mkdir -p /data && rm -rf /app/majlis-al-qurra/data && ln -s /data /app/majlis-al-qurra/data

# python -m bot.main يجب أن يُنفَّذ من داخل مجلد المشروع حيث توجد حزمة bot
WORKDIR /app/majlis-al-qurra

CMD ["python", "-m", "bot.main"]
