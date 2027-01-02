# تشغيل البوت ٢٤ ساعة على Railway

البوت يعمل كـ **Worker**: يتصل بتليجرام بنظام long polling، فلا يحتاج دومين ولا بورت عام ولا Webhook.

## ١. متغيرات البيئة (Environment Variables)

| المتغير | القيمة | إلزامي؟ |
| --- | --- | --- |
| `BOT_TOKEN` | التوكن الجديد من @BotFather | نعم — بدونه لا يعمل البوت |
| `OWNER_ID` | آيديك الرقمي من @userinfobot | نعم — بدونه لوحة المالك مغلقة |
| `DATABASE_URL` | `sqlite+aiosqlite:////data/majlis.db` | نعم — لا تغيّر المسار |
| `DEFAULT_TIMEZONE` | `Africa/Cairo` | مستحسن |
| `DEFAULT_CITY` | `القاهرة` | مستحسن |
| `DEFAULT_COUNTRY` | `EG` | مستحسن |
| `AI_ENABLED` | `true` | اختياري |
| `OPENAI_API_KEY` | مفتاح المزوّد | اختياري — بدونه المساعد الذكي يتوقف والباقي يعمل |
| `OPENAI_BASE_URL` | `https://api.openai.com/v1` | اختياري |
| `OPENAI_MODEL` | `gpt-4o-mini` | اختياري |
| `WEBHOOK_ENABLED` | `false` | لا تغيّره |

ملاحظة: الأربع علامات في `sqlite+aiosqlite:////data/majlis.db` مقصودة — تعني مسارًا مطلقًا `/data/majlis.db`.

## ٢. وحدة تخزين دائمة (Volume)

أضف Volume واربطه بالمسار **`/data`**.

بدونها تعمل القاعدة، لكن تُفقد كل البيانات (المستخدمون، المفضلة، الإحصائيات، الإعدادات) عند كل إعادة نشر.
داخل `/data` أيضًا: النسخ الاحتياطية في `/data/backups`، وملفات الكاش.

## ٣. التشغيل

- الأمر موجود في `Dockerfile`: `python -m bot.main`.
- لا تضبط بورت ولا `PORT`، ولا تفعّل Public Networking. Railway سيرى أنه لا يوجد منفذ ويعامله كعامل خلفي.
- عند إعادة النشر: البيانات تبقى في `/data`، والبذور (seed) لا تتكرر.

## ٤. أول تشغيل — كيف تعرف أنه سليم

في اللوج يجب أن ترى:

```
INFO __main__: Seed completed: {'categories': 17, 'adhkar': 44, 'hadiths': 303, 'reciters': 74, 'haram': 417}
INFO aiogram.dispatcher: Run polling for bot @MajlsAlQurraBot id=...
INFO aiogram.dispatcher: Start polling
```

- `Seed completed` تظهر مرة واحدة عند أول تشغيل فقط (أو عند تغيير نسخة المحتوى).
- إن ظهر `ERROR: BOT_TOKEN is not set` فالمتغير `BOT_TOKEN` ناقص.
- إن ظهر `Unauthorized` فالتوكن قديم أو ملغى — اعمل `/revoke` من BotFather وضع التوكن الجديد في `BOT_TOKEN`.
- تحذير `OWNER_ID is not set` يعني أن لوحة المالك لن تفتح لأحد.

## ٥. قواعد الأمان

- لا تضع `BOT_TOKEN` أو أي مفتاح داخل المستودع أو في أي ملف — فقط في متغيرات بيئة Railway.
- ملف `.env` مستثنى في `.gitignore` و`.dockerignore`.
- إذا تغيّر التوكن: حدّث `BOT_TOKEN` في Railway ثم أعد النشر.

## ٦. ليلة الرؤية (تشغيل)

تاريخ أول رمضان متكرر في مكانين، والاتنين لازم يتغيّروا مع بعض:

- **البوت:** `KHATMA_HIJRI_OFFSET_DAYS` على Railway — بيحدّد شهر الختمة.
- **المنصة:** `wn` في `majlis/app.js` — بيحدّد العدّاد والإمساكية.

ليلة الرؤية: لو دار الإفتاء أعلنت غير ٨ فبراير، غيّر الاتنين مع بعض — الإزاحة على Railway و`wn` في المنصة.
