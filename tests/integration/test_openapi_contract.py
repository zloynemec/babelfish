from pathlib import Path

import yaml

from translation_service.core.config import Settings
from translation_service.main import create_app
from translation_service.providers.fake import FakeTranslatorProvider
from translation_service.services.registry import TranslatorRegistry


def test_generated_openapi_contains_documented_contract() -> None:
    registry = TranslatorRegistry()
    registry.register(FakeTranslatorProvider(name="fake"))
    schema = create_app(settings=Settings(default_translator="fake"), registry=registry).openapi()

    project_root = Path(__file__).parents[2]
    documented = yaml.safe_load((project_root / "openapi.yaml").read_text(encoding="utf-8"))

    assert set(schema["paths"]) == set(documented["paths"])
    for path, documented_path in documented["paths"].items():
        assert set(schema["paths"][path]) == set(documented_path)
        for method, documented_operation in documented_path.items():
            generated_operation = schema["paths"][path][method]
            assert generated_operation["operationId"] == documented_operation["operationId"]
            assert generated_operation["tags"] == documented_operation["tags"]
            assert set(generated_operation["responses"]) == set(documented_operation["responses"])

    for tag, operation_path, registry_path in (
        ("translation", "/v1/translate", "/v1/translators"),
        ("annotation", "/v1/annotate", "/v1/annotators"),
    ):
        assert schema["paths"][operation_path]["post"]["tags"] == [tag]
        assert schema["paths"][registry_path]["get"]["tags"] == [tag]

    for path in ("/v1/annotate", "/v1/content", "/v1/title", "/v1/translate"):
        assert (
            schema["paths"][path]["post"]["description"]
            == documented["paths"][path]["post"]["description"]
        )

    translate = schema["paths"]["/v1/translate"]["post"]
    assert translate["operationId"] == "translateText"
    assert set(translate["responses"]) == {
        "200",
        "400",
        "404",
        "413",
        "422",
        "500",
        "503",
        "504",
    }

    request_schema = schema["components"]["schemas"]["TranslateRequest"]
    assert request_schema["required"] == ["text", "target_language"]
    assert request_schema["additionalProperties"] is False
    assert request_schema["properties"]["translator_params"] == {
        "additionalProperties": True,
        "default": {},
        "title": "Translator Params",
        "type": "object",
    }

    annotate_schema = schema["components"]["schemas"]["AnnotateRequest"]
    assert annotate_schema["additionalProperties"] is False
    assert annotate_schema["oneOf"] == [
        {"required": ["url"]},
        {"required": ["html"]},
        {"required": ["text"]},
    ]
    assert annotate_schema["properties"]["annotator_params"]["default"] == {}

    response_schema = schema["components"]["schemas"]["TranslateResponse"]
    assert set(response_schema["required"]) == {
        "translation",
        "source_language",
        "target_language",
        "translator",
        "metadata",
    }

    health = schema["paths"]["/health"]["get"]
    health_schema = schema["components"]["schemas"]["HealthResponse"]
    checks_schema = schema["components"]["schemas"]["HealthChecks"]
    assert health["description"] == documented["paths"]["/health"]["get"]["description"]
    for status_code in ("200", "503"):
        assert health["responses"][status_code]["content"]["application/json"]["schema"] == {
            "$ref": "#/components/schemas/HealthResponse"
        }
    assert health_schema["required"] == ["status", "checks"]
    assert health_schema["properties"]["status"]["enum"] == ["ok", "degraded", "not_ready"]
    assert set(checks_schema["required"]) == {
        "live",
        "translator",
        "iishko",
        "translators",
        "annotators",
    }


def test_title_schema_matches_documented_limits_and_response_fields() -> None:
    generated = create_app().openapi()["components"]["schemas"]
    documented = yaml.safe_load(
        (Path(__file__).parents[2] / "openapi.yaml").read_text(encoding="utf-8")
    )["components"]["schemas"]
    for name in ("TitleRequest", "TitleResponse"):
        assert generated[name]["required"] == documented[name]["required"]
        assert set(generated[name]["properties"]) == set(documented[name]["properties"])
        assert generated[name]["additionalProperties"] is False
    assert generated["TitleRequest"]["properties"]["text"]["maxLength"] == 30_000
    assert generated["TitleResponse"]["properties"]["title"]["maxLength"] == 120
    assert set(generated["TitleMetadata"]["required"]) == {"duration_ms", "model", "fallback_used"}
    assert generated["TitleMetadata"]["additionalProperties"] is False


def test_annotation_and_title_schemas_have_no_language_fields() -> None:
    schemas = create_app().openapi()["components"]["schemas"]
    documented = yaml.safe_load(
        (Path(__file__).parents[2] / "openapi.yaml").read_text(encoding="utf-8")
    )["components"]["schemas"]
    for name in ("TitleRequest", "TitleResponse", "AnnotateRequest", "AnnotateResponse"):
        assert set(schemas[name]["properties"]) == set(documented[name]["properties"])
        assert schemas[name].get("required") == documented[name].get("required")
        assert (
            not {"language", "source_language", "target_language"}
            & schemas[name]["properties"].keys()
        )
    assert schemas["TitleRequest"]["required"] == ["text"]
    assert set(schemas["AnnotateResponse"]["required"]) == {"annotation", "annotator", "metadata"}


def test_request_validation_constraints_match_documented_contract() -> None:
    generated = create_app().openapi()["components"]["schemas"]
    documented = yaml.safe_load(
        (Path(__file__).parents[2] / "openapi.yaml").read_text(encoding="utf-8")
    )["components"]["schemas"]
    provider_name = {"type": "string", "minLength": 1, "pattern": r"\S"}
    for name, field, expected in (
        ("TranslateRequest", "translator", provider_name),
        ("AnnotateRequest", "annotator", {"anyOf": [provider_name, {"type": "null"}]}),
        ("TitleRequest", "annotator", {"anyOf": [provider_name, {"type": "null"}]}),
        ("AnnotateRequest", "url", {"type": "string"}),
        ("AnnotateRequest", "html", {"type": "string"}),
        ("AnnotateRequest", "text", {"type": "string"}),
    ):
        for schema in (generated, documented):
            constraints = schema[name]["properties"][field]
            assert {key: constraints.get(key) for key in expected} == expected

    for response, metadata in (
        ("AnnotateResponse", "AnnotationMetadata"),
        ("ContentResponse", "ContentMetadata"),
        ("TitleResponse", "TitleMetadata"),
        ("TranslateResponse", "TranslationMetadata"),
    ):
        spec = documented[response]["properties"]["metadata"]
        actual = generated[metadata]
        assert set(actual["required"]) == set(spec["required"])
        assert {"model", "fallback_used"} <= set(actual["required"])
        assert actual["properties"]["model"]["anyOf"] == spec["properties"]["model"]["anyOf"]
        assert actual["properties"]["fallback_used"]["type"] == "boolean"
        if response == "ContentResponse":
            assert "models" in actual["required"]
            assert actual["properties"]["models"]["items"] == {"type": "string"}
