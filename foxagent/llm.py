import datetime
import time

import requests

from . import config


def llm_call_deadline(llm_deadline_at: float, cap_sec: float, min_sec: float = 2.0) -> float | None:
    """Повертає ліміт часу для одного LLM-виклику з урахуванням бюджету всього запуску."""
    left = llm_deadline_at - time.monotonic()
    if left <= min_sec:
        return None
    return min(float(cap_sec), left)


def is_fast_gemini_model(model: str) -> bool:
    """lite-моделі Gemini швидко відповідають; не-lite thinking-моделі можуть думати 15+ с."""
    return "lite" in (model or "").lower()


def call_gemini(
    prompt: str,
    model: str | None = None,
    max_output_tokens: int = 2048,
    timeout: int = 35,
) -> tuple[str | None, str | None]:
    if not config.GEMINI_API_KEY:
        return None, "GEMINI_API_KEY не задано"

    target_model = (model or config.GEMINI_MODEL).strip()
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{target_model}:generateContent"
    payload = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {
            "temperature": 0.2,
            "maxOutputTokens": max_output_tokens,
        },
    }
    try:
        r = requests.post(
            url,
            headers={
                "x-goog-api-key": config.GEMINI_API_KEY,
                "Content-Type": "application/json",
            },
            json=payload,
            timeout=timeout,
        )
    except requests.RequestException as exc:
        return None, f"Мережева помилка Gemini ({target_model}): {exc.__class__.__name__}"

    if r.status_code != 200:
        err_msg = ""
        try:
            err_msg = r.json().get("error", {}).get("message", "")
        except ValueError:
            pass
        return None, f"Gemini HTTP {r.status_code} ({target_model}): {err_msg[:200]}"

    try:
        data = r.json()
        candidates = data.get("candidates") or []
        if not candidates:
            return None, "Gemini повернув порожній список candidates"
        parts = candidates[0].get("content", {}).get("parts") or []
        text = "".join(
            p.get("text", "") for p in parts if isinstance(p, dict) and not p.get("thought")
        ).strip()
        if not text:
            fr = candidates[0].get("finishReason")
            think = (data.get("usageMetadata") or {}).get("thoughtsTokenCount")
            return None, f"Порожня відповідь ({target_model}, finish={fr}, think={think})"
        return text, None
    except (ValueError, KeyError, IndexError, TypeError) as exc:
        return None, f"Помилка розбору відповіді Gemini: {exc}"


def call_gemini_chain(
    prompt: str,
    models: list[str],
    max_output_tokens: int = 2048,
    timeout: int = 35,
    task_label: str = "llm",
    retry_503_first: bool = False,
    retry_delay_sec: int = 5,
    deadline_sec: float | None = None,
    slow_timeout: float | None = None,
    fast_reserve_sec: float = 0.0,
) -> tuple[str | None, str | None, str | None]:
    if not config.GEMINI_API_KEY:
        return None, None, "GEMINI_API_KEY не задано"

    errors: list[str] = []
    started = time.monotonic()

    def remaining() -> float | None:
        if deadline_sec is None:
            return None
        return deadline_sec - (time.monotonic() - started)

    for idx, model in enumerate(models):
        fast_model = is_fast_gemini_model(model)
        has_fast_fallback = any(is_fast_gemini_model(m) for m in models[idx + 1:])
        attempts = 2 if (retry_503_first and idx == 0) else 1
        for attempt in range(attempts):
            rem = remaining()
            if rem is not None and rem <= 1.0:
                errors.append(f"Вичерпано ліміт часу ({deadline_sec:g} с) для {task_label}")
                return None, None, " | ".join(errors)
            base_timeout = float(timeout)
            if slow_timeout is not None and not fast_model:
                base_timeout = max(base_timeout, float(slow_timeout))
            allowed = base_timeout if rem is None else min(base_timeout, rem)
            # Повільна thinking-модель не має з'їдати весь бюджет: залишаємо час
            # на швидку lite-модель, яка стоїть далі в ланцюжку.
            if (
                rem is not None
                and not fast_model
                and has_fast_fallback
                and fast_reserve_sec > 0
            ):
                budget_for_slow = rem - float(fast_reserve_sec)
                if budget_for_slow <= 1.0:
                    now_s = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                    print(
                        f"[LLM WARN {now_s}] {task_label}: {model} пропущено — замало часу "
                        f"в бюджеті (резерв {fast_reserve_sec:g} с для швидкої fallback-моделі)"
                    )
                    errors.append(
                        f"Пропущено ({model}): замало часу в бюджеті "
                        f"(резерв {fast_reserve_sec:g} с для швидкої моделі)"
                    )
                    break
                allowed = min(allowed, budget_for_slow)
            call_timeout = max(1.0, allowed)
            text, err = call_gemini(
                prompt,
                model=model,
                max_output_tokens=max_output_tokens,
                timeout=call_timeout,
            )
            now_s = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            if text:
                suffix = f" (attempt {attempt + 1})" if attempt > 0 else ""
                print(f"[LLM OK {now_s}] {task_label} model={model}{suffix}")
                return text, model, None
            err_txt = err or f"Порожня відповідь ({model})"
            if attempt == 0 and attempts > 1 and "HTTP 503" in err_txt:
                rem = remaining()
                if rem is not None and rem <= retry_delay_sec + 1.0:
                    errors.append(err_txt)
                    return None, None, " | ".join(errors)
                print(f"[LLM WARN {now_s}] {task_label} {err_txt} — повтор через {retry_delay_sec} с")
                time.sleep(retry_delay_sec)
                continue
            errors.append(err_txt)
            if idx + 1 < len(models):
                print(f"[LLM WARN {now_s}] {task_label} failed ({err_txt}) — перехід на {models[idx + 1]}")
            break
    return None, None, " | ".join(errors) if errors else "Немає доступних моделей"
