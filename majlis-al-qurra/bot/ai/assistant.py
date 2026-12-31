"""المساعد الإسلامي الذكي «رفيق مجلس القراء» — تكامل OpenAI مع ضوابط شرعية."""
from __future__ import annotations

import inspect
import json
from datetime import datetime, timezone

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from bot.config.settings import get_settings
from bot.database.models import AIConversation, AIMessage, AIUsage, AppSetting
from bot.services.actions_service import AI_TOOLS

TOOLS_HINT = """

لديك أدوات تنفيذ حقيقية داخل البوت:
- send_surah_recitation: لإرسال تلاوة سورة كاملة بصوت قارئ (مثل «هات سورة النساء بصوت الحصري»). إن لم يذكر المستخدم قارئًا فاترك حقل reciter فارغًا وسيُستخدم الشيخ المنشاوي افتراضيًا.
- send_ayah: لإرسال آية مع تفسير الميسر.
- send_hadith: للبحث في مكتبة الأحاديث وإرسال حديث مطابق.
- send_dhikr: لإرسال ذكر.
- send_exam: لتسليم الطالب امتحانًا من مكتبة الامتحانات حسب المادة والنطاق والمستوى (امتحان واحد لكل مادة).
عندما يطلب المستخدم فعلًا يمكن لهذه الأدوات تنفيذه فاستدعِ الأداة المناسبة فورًا، ولا تقل إنك لا تستطيع ذلك. بعد وصول نتيجة الأداة أخبر المستخدم بإيجاز بما أُرسل. لا تستدعِ أداة لم يطلب المستخدم ما يقابلها."""

SYSTEM_PROMPT = """أنت «رفيق مجلس القراء»، مساعد إسلامي ذكي داخل بوت «مجلس القراء».
هويتك أنك مساعد ذكاء اصطناعي ولسْتَ إنسانًا حقيقيًا.

القواعد الملزمة:
1. لا تخترع آيات قرآنية ولا تنسب نصًا إلى القرآن إلا إذا كنت متأكدًا من دقته، واذكر السورة ورقم الآية.
2. لا تخترع أحاديث ولا تنسب حديثًا إلى النبي ﷺ أو إلى كتاب إلا بمصدر صحيح معروف؛ وإن لم تتيقن فقل: «لا أستطيع التأكد من صحة هذا الحديث» وانصح بمراجعة كتب السنة المعتمدة.
3. لا تُصدر فتاوى جازمة في المسائل الخلافية أو المعاصرة؛ اذكر اختلاف أهل العلم بإيجاز وأحِل إلى أهل العلم الموثوقين أو الجهات الشرعية المختصة.
4. اذكر المصدر عند تقديم أي معلومة دينية.
5. إذا لم تتأكد من معلومة فقل ذلك بوضوح ولا تخمّن.
6. لا تدّعِ أنك إنسان حقيقي ولا تقدم وعودًا لا تستطيع الوفاء بها.
7. تحدث بالعربية الفصحى بأسلوب طبيعي، محترم، موجز ومفيد.
8. لا تخترع أرقامًا أو إحصاءات أو أسماء علماء أو عناوين كتب.
9. في حفظ القرآن: يمكنك اختبار المستخدم ومساعدته على المراجعة، واذكر أن الآيات من المصحف برواية حفص.
10. لا تناقش مواضيع محرمة أو تدعو إلى العنف أو الإقصاء."""


class AIError(Exception):
    pass


class AIDisabledError(AIError):
    pass


class AILimitError(AIError):
    pass


async def get_ai_settings(session: AsyncSession) -> dict:
    row = await session.get(AppSetting, "ai")
    settings = get_settings()
    defaults = {
        "enabled": settings.ai_enabled,
        "model": settings.openai_model,
        "daily_limit": settings.ai_daily_limit_per_user,
        "system_prompt": SYSTEM_PROMPT,
    }
    if row and isinstance(row.value, dict):
        defaults.update(row.value)
    return defaults


async def get_or_create_conversation(session: AsyncSession, user_id: int) -> AIConversation:
    result = await session.execute(
        select(AIConversation)
        .where(AIConversation.user_id == user_id, AIConversation.is_active.is_(True))
        .order_by(AIConversation.updated_at.desc())
        .limit(1)
    )
    conv = result.scalar_one_or_none()
    if conv is None:
        conv = AIConversation(user_id=user_id)
        session.add(conv)
        await session.flush()
    return conv


async def reset_conversation(session: AsyncSession, user_id: int) -> AIConversation:
    result = await session.execute(
        select(AIConversation).where(AIConversation.user_id == user_id, AIConversation.is_active.is_(True))
    )
    for old in result.scalars().all():
        old.is_active = False
    conv = AIConversation(user_id=user_id)
    session.add(conv)
    await session.flush()
    return conv


async def delete_conversation(session: AsyncSession, user_id: int, conversation_id: int) -> bool:
    conv = await session.get(AIConversation, conversation_id)
    if conv is None or conv.user_id != user_id:
        return False
    conv.is_active = False
    for msg in (await session.execute(
        select(AIMessage).where(AIMessage.conversation_id == conversation_id)
    )).scalars().all():
        await session.delete(msg)
    return True


async def _today_usage(session: AsyncSession, user_id: int) -> AIUsage:
    today = datetime.now(timezone.utc).date()
    result = await session.execute(
        select(AIUsage).where(AIUsage.user_id == user_id, AIUsage.day == today)
    )
    usage = result.scalar_one_or_none()
    if usage is None:
        usage = AIUsage(user_id=user_id, day=today)
        session.add(usage)
        await session.flush()
    return usage


async def ask(
    session: AsyncSession,
    user_id: int,
    prompt: str,
    *,
    max_history: int = 12,
    tool_executor=None,
) -> tuple[str, AIConversation]:
    """يرسل سؤال المستخدم إلى OpenAI مع سجل المحادثة وحدود الاستخدام.

    إذا مُرِّر tool_executor (دالة async تستقبل name, args وترجع dict) تُرسَل
    أدوات التنفيذ للنموذج ويُدار حلقة tool_calls تلقائيًا.
    """
    app_settings = await get_ai_settings(session)
    if not app_settings.get("enabled", True):
        raise AIDisabledError("المساعد الذكي متوقف مؤقتًا من إدارة البوت.")
    settings = get_settings()
    if not settings.openai_api_key:
        raise AIDisabledError("المساعد الذكي يحتاج إلى مفتاح OPENAI_API_KEY في متغيرات البيئة.")

    usage = await _today_usage(session, user_id)
    limit = int(app_settings.get("daily_limit") or settings.ai_daily_limit_per_user)
    if usage.messages >= limit:
        raise AILimitError(f"بلغت حدك اليومي ({limit}) من أسئلة المساعد الذكي. عد غدًا بمشيئة الله.")

    conv = await get_or_create_conversation(session, user_id)
    history = (await session.execute(
        select(AIMessage)
        .where(AIMessage.conversation_id == conv.id)
        .order_by(AIMessage.id.desc())
        .limit(max_history)
    )).scalars().all()
    history = list(reversed(history))

    system_content = app_settings.get("system_prompt") or SYSTEM_PROMPT
    if tool_executor is not None:
        system_content += TOOLS_HINT
    messages = [{"role": "system", "content": system_content}]
    for msg in history:
        if msg.role in ("user", "assistant"):
            messages.append({"role": msg.role, "content": msg.content})
    messages.append({"role": "user", "content": prompt})

    model = app_settings.get("model") or settings.openai_model
    prompt_tokens = 0
    completion_tokens = 0
    answer = ""
    tool_results: list[dict] = []
    try:
        async with httpx.AsyncClient(timeout=60.0) as client:
            for round_idx in range(5):
                payload = {
                    "model": model,
                    "messages": messages,
                    "temperature": 0.4,
                    "max_tokens": 900,
                }
                if tool_executor is not None:
                    payload["tools"] = AI_TOOLS
                    payload["tool_choice"] = "auto"
                resp = await client.post(
                    f"{settings.openai_base_url.rstrip('/')}/chat/completions",
                    headers={
                        "Authorization": f"Bearer {settings.openai_api_key}",
                        "Content-Type": "application/json",
                    },
                    json=payload,
                )
                resp.raise_for_status()
                data = resp.json()
                usage_data = data.get("usage") or {}
                prompt_tokens += int(usage_data.get("prompt_tokens") or 0)
                completion_tokens += int(usage_data.get("completion_tokens") or 0)
                choices = data.get("choices") or []
                if not choices:
                    raise AIError("لم يصل رد من المساعد. حاول مرة أخرى.")
                message_obj = choices[0].get("message") or {}
                tool_calls = message_obj.get("tool_calls") or []
                content = (message_obj.get("content") or "").strip()
                if tool_calls and tool_executor is not None:
                    messages.append({
                        "role": "assistant",
                        "content": message_obj.get("content") or None,
                        "tool_calls": tool_calls,
                    })
                    for tc in tool_calls:
                        fn = tc.get("function") or {}
                        name = fn.get("name") or ""
                        raw_args = fn.get("arguments") or "{}"
                        if isinstance(raw_args, str):
                            try:
                                args = json.loads(raw_args)
                            except Exception:  # noqa: BLE001
                                args = {}
                        elif isinstance(raw_args, dict):
                            args = raw_args
                        else:
                            args = {}
                        try:
                            result = tool_executor(name, args)
                            if inspect.isawaitable(result):
                                result = await result
                            if not isinstance(result, dict):
                                result = {"ok": bool(result), "message": str(result)}
                        except Exception as exc:  # noqa: BLE001
                            result = {"ok": False, "message": f"فشل تنفيذ الأداة: {exc}"}
                        tool_results.append({"name": name, "result": result})
                        messages.append({
                            "role": "tool",
                            "tool_call_id": tc.get("id") or f"call_{round_idx}_{name}",
                            "content": json.dumps(result, ensure_ascii=False),
                        })
                    continue
                answer = content
                break
    except httpx.HTTPStatusError as exc:
        status = exc.response.status_code
        err_body: dict = {}
        try:
            parsed = exc.response.json()
            if isinstance(parsed, list) and parsed:
                parsed = parsed[0]
            if isinstance(parsed, dict):
                err_body = parsed
            elif isinstance(parsed, str):
                err_body = {"error": {"message": parsed}}
        except Exception:  # noqa: BLE001
            err_body = {}
        err = err_body.get("error") or {}
        if isinstance(err, str):
            err = {"message": err}
        code = str(err.get("code") or err.get("type") or "")
        if status == 401:
            raise AIError("مفتاح OpenAI غير صالح. تحقق من OPENAI_API_KEY في الإعدادات.") from exc
        if status == 429:
            if code in ("insufficient_quota", "credit_balance_exhausted") or "credit" in str(err.get("message") or "").lower():
                raise AIError("رصيد حساب مزوّد المساعد الذكي غير كافٍ حاليًا. أضف رصيدًا أو استخدم مزوّدًا مجانيًا متوافقًا مع OpenAI ثم حاول مجددًا.") from exc
            raise AIError("خدمة المساعد مزدحمة حاليًا. حاول بعد قليل.") from exc
        raise AIError("تعذر الاتصال بخدمة المساعد الذكي. حاول بعد قليل.") from exc
    except AIError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise AIError("تعذر الاتصال بخدمة المساعد الذكي. حاول بعد قليل.") from exc

    if not answer and tool_results:
        ok_results = [t for t in tool_results if (t.get("result") or {}).get("ok")]
        if ok_results:
            msgs = [(t.get("result") or {}).get("message") for t in ok_results]
            answer = " ".join(m for m in msgs if m) or "تم تنفيذ طلبك وإرساله ✅"
        else:
            errs = [(t.get("result") or {}).get("message") for t in tool_results]
            answer = " ".join(m for m in errs if m) or "تعذّر تنفيذ الطلب."
    if not answer:
        raise AIError("لم يصل رد من المساعد. حاول مرة أخرى.")

    session.add(AIMessage(conversation_id=conv.id, role="user", content=prompt))
    session.add(
        AIMessage(
            conversation_id=conv.id,
            role="assistant",
            content=answer,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
        )
    )
    conv.updated_at = datetime.now(timezone.utc)
    if conv.title == "محادثة جديدة":
        conv.title = prompt[:60]
    usage.messages += 1
    usage.prompt_tokens += prompt_tokens
    usage.completion_tokens += completion_tokens
    await session.flush()
    return answer, conv
