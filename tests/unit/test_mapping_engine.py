"""
CtrlBooks - Unit Tests for Pure-Python Data Mapping & Transformation Engine
"""

import pytest
from shared.mapping.canonical_registry import canonical_registry
from shared.mapping.transformation_engine import transformation_engine, TransformationError
from shared.mapping.suggestion_engine import field_suggestion_engine


def test_canonical_registry_entity_support():
    supported = canonical_registry.get_supported_entity_types()
    assert "LEDGER" in supported
    assert "STOCK_ITEM" in supported
    assert "ACCOUNT_GROUP" in supported
    assert canonical_registry.is_entity_type_supported("ledger") is True
    assert canonical_registry.is_entity_type_supported("INVALID_TYPE") is False


def test_canonical_registry_fields_and_capabilities():
    c_fields = canonical_registry.get_canonical_fields("LEDGER")
    assert "name" in c_fields
    assert "closing_balance" in c_fields

    src_fields = canonical_registry.get_supported_source_fields("TALLY", "LEDGER")
    assert len(src_fields) > 0
    tgt_fields = canonical_registry.get_supported_target_fields("TALLY", "LEDGER")
    assert len(tgt_fields) > 0


def test_transformation_engine_all_types():
    assert transformation_engine.apply_transformation("Hello", "NONE") == "Hello"
    assert transformation_engine.apply_transformation("  Hello  ", "TRIM") == "Hello"
    assert transformation_engine.apply_transformation("HELLO", "LOWERCASE") == "hello"
    assert transformation_engine.apply_transformation("hello", "UPPERCASE") == "HELLO"
    assert transformation_engine.apply_transformation("1,250.50", "STRING_TO_NUMBER") == 1250.50
    assert transformation_engine.apply_transformation("100", "STRING_TO_NUMBER") == 100
    assert transformation_engine.apply_transformation(500.2, "NUMBER_TO_STRING", '{"decimals": 2}') == "500.20"
    assert transformation_engine.apply_transformation("25/08/2026", "STRING_TO_DATE") == "2026-08-25"
    assert transformation_engine.apply_transformation("2026-08-25", "DATE_TO_STRING", '{"date_format": "%d-%m-%Y"}') == "25-08-2026"
    assert transformation_engine.apply_transformation("Yes", "BOOLEAN_NORMALIZE") is True
    assert transformation_engine.apply_transformation("0", "BOOLEAN_NORMALIZE") is False
    assert transformation_engine.apply_transformation("", "DEFAULT_VALUE", '{"default_value": "N/A"}') == "N/A"

    vmap_cfg = '{"mapping": {"Male": "M", "Female": "F"}}'
    assert transformation_engine.apply_transformation("Male", "VALUE_MAP", vmap_cfg) == "M"

    concat_cfg = '{"fields": ["line1", "city"], "separator": ", "}'
    ctx = {"line1": "123 Main St", "city": "Mumbai"}
    assert transformation_engine.apply_transformation("ignored", "CONCAT", concat_cfg, record_context=ctx) == "123 Main St, Mumbai"

    split_cfg = '{"delimiter": "-", "index": 1}'
    assert transformation_engine.apply_transformation("INV-9876-2026", "SPLIT", split_cfg) == "9876"


def test_transformation_engine_invalid_type_raises():
    with pytest.raises(TransformationError):
        transformation_engine.apply_transformation("test", "INVALID_TRANS_TYPE")


def test_field_suggestion_engine():
    src_fields = [
        {"field_name": "LedgerName", "data_type": "STRING"},
        {"field_name": "Phone", "data_type": "STRING"},
        {"field_name": "OpBal", "data_type": "NUMBER"},
    ]
    tgt_fields = [
        {"field_name": "AccountName", "data_type": "STRING"},
        {"field_name": "Phone", "data_type": "STRING"},
        {"field_name": "OpeningBalance", "data_type": "NUMBER"},
    ]

    suggs = field_suggestion_engine.suggest_field_mappings("LEDGER", src_fields, tgt_fields)
    assert len(suggs) >= 2

    phone_sugg = next(s for s in suggs if s["source_field"] == "Phone")
    assert phone_sugg["confidence"] == "EXACT"

    ledger_sugg = next(s for s in suggs if s["source_field"] == "LedgerName")
    assert ledger_sugg["confidence"] == "HIGH"
    assert ledger_sugg["target_field"] == "AccountName"
