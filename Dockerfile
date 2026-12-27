# مجلس القراء — عامل تشغيل طويل (long polling) بدون بورت عام
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    TZ=Africa/Cairo

WORKDIR /app

# ffmpeg/ffprobe: ضغط التلاوات الطويلة التي تتجاوز حد تيليجرام (50 ميجابايت).
# بدونهما كان كل إرسال لسورة طويلة يفشل بخطأ عام عند المستخدم.
# openssh-client: نفق احتياطي عبر localhost.run حين يتعذّر cloudflared
RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg openssh-client ca-certificates \
    && rm -rf /var/lib/apt/lists/* \
    && ffmpeg -version | head -n 1 \
    && ffprobe -version | head -n 1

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
