"""Focused tests for Gemini request handling and deterministic fallbacks."""

import httpx

from Backend.app.routes import gemini


class _Db:
    pass


def _metrics():
    return {
        "aqi": 85.07,
        "pm25": 37.13,
        "pm10": 61.82,
        "no2": None,
        "so2": None,
        "co": None,
        "o3": None,
        "temperature": None,
        "humidity": None,
        "wind_speed": None,
        "risk_score": None,
    }


def setup_function():
    gemini._response_cache.clear()


def test_successful_ai_response(monkeypatch):
    monkeypatch.setattr(gemini, "aggregate_city_metrics", lambda db, city: _metrics())
    monkeypatch.setattr(gemini, "_call_gemini", lambda prompt, request_id="": "Gemini response")

    response = gemini.ask_gemini_endpoint("What does my AQI mean?", "Pune", "req-success", _Db())

    assert response["success"] is True
    assert response["answer"] == "Gemini response"
    assert response["source"] == "gemini"
    assert response["request_id"] == "req-success"


def test_timeout_returns_one_data_grounded_fallback(monkeypatch):
    monkeypatch.setattr(gemini, "aggregate_city_metrics", lambda db, city: _metrics())
    monkeypatch.setattr(gemini, "_call_gemini", lambda prompt, request_id="": (_ for _ in ()).throw(httpx.ReadTimeout("slow")))

    response = gemini.ask_gemini_endpoint("Explain air quality", "Pune", "req-timeout", _Db())

    assert response["success"] is False
    assert response["error"] == "provider_timeout"
    assert response["source"] == "fallback"
    assert response["answer"].count("AQI 85.07") == 1
    assert "37.13 µg/m³" in response["answer"]


def test_fallback_answers_different_questions(monkeypatch):
    monkeypatch.setattr(gemini, "aggregate_city_metrics", lambda db, city: _metrics())
    monkeypatch.setattr(gemini, "_call_gemini", lambda prompt, request_id="": (_ for _ in ()).throw(httpx.ReadTimeout("slow")))

    aqi = gemini.ask_gemini_endpoint("What does my current AQI mean?", "Pune", "req-aqi", _Db())["answer"]
    exposure = gemini.ask_gemini_endpoint("How can I reduce outdoor exposure?", "Pune", "req-exposure", _Db())["answer"]
    today = gemini.ask_gemini_endpoint("Explain today's air quality.", "Pune", "req-today", _Db())["answer"]

    assert "health-oriented index" in aqi
    assert "windows closed" in exposure
    assert "Today's available summary" in today


def test_provider_error_returns_fallback(monkeypatch):
    monkeypatch.setattr(gemini, "aggregate_city_metrics", lambda db, city: _metrics())
    request = httpx.Request("POST", "https://example.test")
    response = httpx.Response(429, request=request)
    monkeypatch.setattr(gemini, "_call_gemini", lambda prompt, request_id="": (_ for _ in ()).throw(httpx.HTTPStatusError("quota", request=request, response=response)))

    result = gemini.ask_gemini_endpoint("Are pollutants elevated?", "Pune", "req-quota", _Db())

    assert result["success"] is False
    assert result["error"] == "provider_rate_limited"
    assert result["source"] == "fallback"
    assert "Live AI is unavailable" in result["answer"]


def test_duplicate_request_returns_cached_response(monkeypatch):
    calls = []
    monkeypatch.setattr(gemini, "aggregate_city_metrics", lambda db, city: _metrics())
    monkeypatch.setattr(gemini, "_call_gemini", lambda prompt, request_id="": calls.append(prompt) or "Only once")

    first = gemini.ask_gemini_endpoint("Current AQI?", "Pune", "req-duplicate", _Db())
    second = gemini.ask_gemini_endpoint("Current AQI?", "Pune", "req-duplicate", _Db())

    assert first == second
    assert len(calls) == 1


def test_empty_provider_response_is_not_reported_as_success(monkeypatch):
    class _FakeModels:
        def generate_content(self, model, contents):
            return type("Resp", (), {"text": "   ", "candidates": []})()

    class _FakeClient:
        def __init__(self, **kwargs):
            self.models = _FakeModels()

    monkeypatch.setattr(gemini, "get_settings", lambda: type("Settings", (), {"gemini_api_key": "configured", "gemini_model": "test-model"})())
    monkeypatch.setattr(gemini.genai, "Client", _FakeClient)
    monkeypatch.setattr(gemini, "aggregate_city_metrics", lambda db, city: _metrics())

    result = gemini.ask_gemini_endpoint("Current AQI?", "Pune", "req-empty", _Db())
    assert result["success"] is False
    assert result["error"] == "empty_provider_response"
    assert result["source"] == "fallback"
    assert "Live AI is unavailable" in result["answer"]


def test_genai_api_error_rate_limit_returns_fallback(monkeypatch):
    class _FakeModels:
        def generate_content(self, model, contents):
            raise gemini.genai_errors.ClientError(429, {"error": {"message": "Rate limit exceeded"}})

    class _FakeClient:
        def __init__(self, **kwargs):
            self.models = _FakeModels()

    monkeypatch.setattr(gemini, "get_settings", lambda: type("Settings", (), {"gemini_api_key": "configured", "gemini_model": "test-model"})())
    monkeypatch.setattr(gemini.genai, "Client", _FakeClient)
    monkeypatch.setattr(gemini, "aggregate_city_metrics", lambda db, city: _metrics())

    result = gemini.ask_gemini_endpoint("Current AQI?", "Pune", "req-sdk-429", _Db())
    assert result["success"] is False
    assert result["error"] == "provider_rate_limited"
    assert result["source"] == "fallback"


def test_504_retries_with_fallback_model(monkeypatch):
    seen_models = []

    class _FakeModels:
        def generate_content(self, model, contents):
            seen_models.append(model)
            if model == "gemini-3.6-flash":
                raise gemini.genai_errors.ServerError(504, {"error": {"message": "Deadline expired"}})
            return type("Resp", (), {"text": "Fallback model response", "candidates": []})()

    class _FakeClient:
        def __init__(self, **kwargs):
            self.models = _FakeModels()

    monkeypatch.setattr(gemini, "get_settings", lambda: type("Settings", (), {"gemini_api_key": "configured", "gemini_model": "gemini-3.6-flash"})())
    monkeypatch.setattr(gemini.genai, "Client", _FakeClient)
    monkeypatch.setattr(gemini, "aggregate_city_metrics", lambda db, city: _metrics())

    result = gemini.ask_gemini_endpoint("Which pollutants are currently elevated?", "Pune", "req-sdk-504", _Db())
    assert seen_models == ["gemini-3.6-flash", "gemini-3.5-flash-lite"]
    assert result["success"] is True
    assert result["source"] == "gemini"
    assert result["answer"] == "Fallback model response"
