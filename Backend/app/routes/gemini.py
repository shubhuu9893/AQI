"""Gemini Q&A with city-level environmental context."""

from __future__ import annotations

import json
import logging
import threading
import time

import httpx
from fastapi import APIRouter, Depends, Header, Query
from google import genai
from google.genai import errors as genai_errors
from google.genai import types as genai_types
from sqlalchemy.orm import Session

from ..config import get_settings
from ..database import get_db
from ..services.city_metrics import aggregate_city_metrics

router = APIRouter(prefix="/gemini", tags=["Gemini"])
logger = logging.getLogger(__name__)
_response_cache: dict[str, dict] = {}
_response_cache_lock = threading.Lock()
_RESPONSE_CACHE_LIMIT = 256
_GEMINI_TIMEOUT_MS = 25_000
_GEMINI_FALLBACK_MODEL = "gemini-3.5-flash-lite"


def _log_request(request_id: str, event: str, **fields) -> None:
    logger.info("gemini_chat %s", json.dumps({"request_id": request_id, "event": event, **fields}, sort_keys=True))


def _build_prompt(question: str, city: str | None, metrics: dict | None) -> str:
    ctx = (
        f"Current environmental metrics for {city} (city average across available stations; "
        f"the source does not provide a measurement averaging period): {metrics}"
        if (metrics and city and city != "World")
        else "Global environmental overview; do not invent current readings."
    )
    return (
        "You are AirHealth Assistant, an expert environmental and air quality assistant.\n"
        "Explain air quality, pollutant levels (PM2.5, PM10, NO2, O3, CO, SO2), and health impacts "
        "in clean, clear, professional language.\n"
        "The application uses the US EPA AQI bands: 0-50 Good, 51-100 Moderate, "
        "101-150 Unhealthy for Sensitive Groups, 151-200 Unhealthy, 201-300 Very Unhealthy, 301+ Hazardous.\n"
        "Report PM2.5, PM10, NO2, SO2 and O3 in µg/m³ and CO in mg/m³ when those units are supplied. "
        "Do not call a pollutant value a health threshold, and do not invent an averaging period.\n"
        "IMPORTANT FORMATTING INSTRUCTION: Do NOT use markdown symbols such as asterisks (*** or **) or heading hashtags (##, ###). "
        "Format headers simply with plain text lines or standard capitalization, and use clean bullet dashes (-) without bold asterisks.\n"
        f"{ctx}\n\nUser question: {question}"
    )


def _fallback_answer(question: str, city: str | None, metrics: dict | None) -> str:
    if not metrics:
        return "Live AI is unavailable, and no current environmental data is available to answer this question. Please retry later."

    city_label = city if city and city != "World" else "the selected area"
    aqi = metrics.get("aqi")
    if aqi is None:
        aqi_text = "AQI is unavailable"
    else:
        aqi_band = "Good" if aqi <= 50 else "Moderate" if aqi <= 100 else "Unhealthy for Sensitive Groups" if aqi <= 150 else "Unhealthy" if aqi <= 200 else "Very Unhealthy" if aqi <= 300 else "Hazardous"
        aqi_text = f"AQI {aqi:.2f} ({aqi_band} under the US EPA index)"
    readings = []
    for key, label, unit in (("pm25", "PM2.5", "µg/m³"), ("pm10", "PM10", "µg/m³"), ("no2", "NO2", "µg/m³"), ("so2", "SO2", "µg/m³"), ("o3", "O3", "µg/m³"), ("co", "CO", "mg/m³")):
        value = metrics.get(key)
        if value is not None:
            readings.append(f"{label} {value:.2f} {unit}")
    period = "The source does not provide an averaging period, so these readings are not health thresholds."
    normalized_question = question.lower()
    if "outdoor" in normalized_question or "exposure" in normalized_question or "reduce" in normalized_question:
        advice = "Reduce prolonged strenuous outdoor activity, keep windows closed during pollution peaks, and use a well-fitting mask outdoors when exposure cannot be avoided."
        return f"Live AI is unavailable. For {city_label}, {aqi_text}. {advice} Current readings: {', '.join(readings) or 'pollutant readings unavailable'}. {period}"
    if "mean" in normalized_question or "aqi" in normalized_question or "safe" in normalized_question:
        advice = "AQI is a health-oriented index: higher values indicate greater pollution and health concern. Sensitive people should take extra care as AQI rises."
        return f"Live AI is unavailable. For {city_label}, {aqi_text}. {advice} Current readings: {', '.join(readings) or 'pollutant readings unavailable'}. {period}"
    return f"Live AI is unavailable. Today's available summary for {city_label}: {aqi_text}; {', '.join(readings) or 'pollutant readings unavailable'}. {period}"


def _extract_gemini_text(response) -> str:
    text = getattr(response, "text", None)
    if isinstance(text, str) and text.strip():
        return text.strip()

    candidates = getattr(response, "candidates", None) or []
    for candidate in candidates:
        content = getattr(candidate, "content", None)
        parts = getattr(content, "parts", None) or []
        combined = "".join(
            getattr(part, "text", "") or "" for part in parts
        ).strip()
        if combined:
            return combined
    return ""


def _generate_with_model(client: genai.Client, model: str, prompt: str, request_id: str) -> str:
    response = client.models.generate_content(
        model=model,
        contents=prompt,
    )
    candidates = getattr(response, "candidates", None) or []
    finish_reason = (
        str(getattr(candidates[0], "finish_reason", "unknown"))
        if candidates
        else "none"
    )
    text = _extract_gemini_text(response)
    _log_request(
        request_id or "internal",
        "provider_raw_response",
        model=model,
        candidate_count=len(candidates),
        finish_reason=finish_reason,
        response_chars=len(text),
        extracted_text_preview=text[:200],
    )
    if not text:
        raise RuntimeError("Gemini returned an empty response")
    return text


def _call_gemini(prompt: str, request_id: str = "") -> str:
    settings = get_settings()
    if not settings.gemini_api_key:
        raise RuntimeError("Gemini API key not configured")

    client = genai.Client(
        api_key=settings.gemini_api_key,
        http_options=genai_types.HttpOptions(timeout=_GEMINI_TIMEOUT_MS),
    )
    try:
        return _generate_with_model(client, settings.gemini_model, prompt, request_id)
    except (httpx.TimeoutException, TimeoutError, genai_errors.APIError) as exc:
        code = getattr(exc, "code", None)
        is_transient = isinstance(exc, (httpx.TimeoutException, TimeoutError)) or code in (429, 503, 504)
        if is_transient and settings.gemini_model != _GEMINI_FALLBACK_MODEL:
            logger.warning(
                "gemini_primary_model_retry request_id=%s primary_model=%s code=%s fallback_model=%s",
                request_id,
                settings.gemini_model,
                code,
                _GEMINI_FALLBACK_MODEL,
            )
            return _generate_with_model(client, _GEMINI_FALLBACK_MODEL, prompt, request_id)
        raise


@router.post("/ask", summary="Ask Gemini a question with context")
def ask_gemini_endpoint(
    question: str = Query(..., min_length=1, description="The user's question to be answered by Gemini"),
    city: str | None = Query(None, description="Optional city name to provide context"),
    x_request_id: str | None = Header(None, alias="X-Request-ID"),
    db: Session = Depends(get_db),
):
    request_id = x_request_id or f"server-{time.time_ns()}"
    with _response_cache_lock:
        cached = _response_cache.get(request_id)
    if cached is not None:
        _log_request(request_id, "duplicate", outcome=cached.get("source", "unknown"))
        return cached

    started = time.perf_counter()
    metrics = None
    if city:
        try:
            metrics = aggregate_city_metrics(db, city)
            if all(v is None for v in metrics.values()):
                metrics = None
        except Exception as exc:
            _log_request(request_id, "metrics_error", error_type=type(exc).__name__)
            metrics = None

    prompt = _build_prompt(question, city, metrics)
    error_reason: str | None = None
    try:
        answer_text = _call_gemini(prompt, request_id=request_id)
        source = "gemini"
        _log_request(
            request_id,
            "provider_complete",
            status="success",
            response_chars=len(answer_text),
            latency_ms=round((time.perf_counter() - started) * 1000, 1),
        )
    except (httpx.TimeoutException, TimeoutError) as exc:
        error_reason = "provider_timeout"
        answer_text = _fallback_answer(question, city, metrics)
        source = "fallback"
        logger.warning("gemini_timeout request_id=%s err=%s", request_id, exc)
        _log_request(request_id, "fallback", reason=error_reason, latency_ms=round((time.perf_counter() - started) * 1000, 1))
    except httpx.ConnectError as exc:
        error_reason = "provider_unreachable"
        answer_text = _fallback_answer(question, city, metrics)
        source = "fallback"
        logger.warning("gemini_unreachable request_id=%s err=%s", request_id, exc)
        _log_request(request_id, "fallback", reason=error_reason, latency_ms=round((time.perf_counter() - started) * 1000, 1))
    except genai_errors.APIError as exc:
        status = getattr(exc, "code", None)
        if status == 429:
            error_reason = "provider_rate_limited"
        else:
            error_reason = f"provider_api_error_{status or 'unknown'}"
        answer_text = _fallback_answer(question, city, metrics)
        source = "fallback"
        logger.error("gemini_api_error request_id=%s code=%s message=%s", request_id, status, getattr(exc, "message", str(exc)))
        _log_request(request_id, "fallback", reason=error_reason, provider_status=status, latency_ms=round((time.perf_counter() - started) * 1000, 1))
    except httpx.HTTPStatusError as exc:
        status = exc.response.status_code
        error_reason = "provider_rate_limited" if status == 429 else f"provider_http_{status}"
        answer_text = _fallback_answer(question, city, metrics)
        source = "fallback"
        logger.error("gemini_http_error request_id=%s status=%s", request_id, status)
        _log_request(request_id, "fallback", reason=error_reason, provider_status=status, latency_ms=round((time.perf_counter() - started) * 1000, 1))
    except httpx.HTTPError as exc:
        error_reason = f"provider_{type(exc).__name__}"
        answer_text = _fallback_answer(question, city, metrics)
        source = "fallback"
        logger.error("gemini_transport_error request_id=%s err=%s", request_id, exc)
        _log_request(request_id, "fallback", reason=error_reason, latency_ms=round((time.perf_counter() - started) * 1000, 1))
    except RuntimeError as exc:
        if str(exc) == "Gemini API key not configured":
            error_reason = "missing_api_key"
        elif str(exc) == "Gemini returned malformed JSON":
            error_reason = "malformed_provider_json"
        else:
            error_reason = "empty_provider_response"
        answer_text = _fallback_answer(question, city, metrics)
        source = "fallback"
        logger.warning("gemini_runtime_error request_id=%s reason=%s", request_id, error_reason)
        _log_request(request_id, "fallback", reason=error_reason, latency_ms=round((time.perf_counter() - started) * 1000, 1))
    except Exception as exc:
        error_reason = f"unexpected_{type(exc).__name__}"
        answer_text = _fallback_answer(question, city, metrics)
        source = "fallback"
        logger.exception("gemini_unexpected_error request_id=%s", request_id)
        _log_request(request_id, "fallback", reason=error_reason, latency_ms=round((time.perf_counter() - started) * 1000, 1))

    response = {
        "success": source == "gemini",
        "answer": answer_text,
        "source": source,
        "request_id": request_id,
    }
    if error_reason is not None:
        response["error"] = error_reason
    with _response_cache_lock:
        if len(_response_cache) >= _RESPONSE_CACHE_LIMIT:
            _response_cache.pop(next(iter(_response_cache)))
        _response_cache[request_id] = response
    return response
