import json
import pytest
from unittest.mock import patch
from shared.repositories.activity_history_repository import ActivityHistoryRepository


@pytest.fixture
def temp_history_repo(tmp_path):
    repo = ActivityHistoryRepository()
    test_file = tmp_path / "test_history.json"
    test_file.write_text("[]", encoding="utf-8")
    with patch("shared.repositories.activity_history_repository.LOCAL_HISTORY_FILE", test_file):
        yield repo, test_file


def test_record_activity_attaches_tenant_metadata(temp_history_repo):
    repo, test_file = temp_history_repo
    repo.record_activity({
        "command_id": "cmd_001",
        "voucher_type": "Sales Bill",
        "party": "Test Party",
        "amount": 5000.0,
        "company": "Company A",
        "organization_id": "org_111",
        "user_email": "user_a@test.com",
        "device_id": "dev_a",
    })

    with open(test_file, "r", encoding="utf-8") as f:
        docs = json.load(f)
    assert len(docs) == 1
    doc = docs[0]
    assert doc["organization_id"] == "org_111"
    assert doc["user_email"] == "user_a@test.com"
    assert doc["device_id"] == "dev_a"
    assert doc["party"] == "Test Party"


def test_get_recent_activities_strictly_isolated(temp_history_repo):
    repo, _ = temp_history_repo
    repo.record_activity({
        "command_id": "cmd_a",
        "party": "Party Alpha",
        "organization_id": "org_alpha",
        "user_email": "alpha@example.com",
    })
    repo.record_activity({
        "command_id": "cmd_b",
        "party": "Party Beta",
        "organization_id": "org_beta",
        "user_email": "beta@example.com",
    })

    res_a = repo.get_recent_activities(organization_id="org_alpha", user_email="alpha@example.com")
    assert len(res_a) == 1
    assert res_a[0]["party"] == "Party Alpha"

    res_b = repo.get_recent_activities(organization_id="org_beta", user_email="beta@example.com")
    assert len(res_b) == 1
    assert res_b[0]["party"] == "Party Beta"


def test_clear_activities_only_deletes_own_records(temp_history_repo):
    repo, test_file = temp_history_repo
    repo.record_activity({
        "command_id": "cmd_1",
        "party": "Party Alpha",
        "organization_id": "org_alpha",
        "user_email": "alpha@example.com",
    })
    repo.record_activity({
        "command_id": "cmd_2",
        "party": "Party Beta",
        "organization_id": "org_beta",
        "user_email": "beta@example.com",
    })

    repo.clear_activities(organization_id="org_alpha", user_email="alpha@example.com")

    with open(test_file, "r", encoding="utf-8") as f:
        local_items = json.load(f)
    assert len(local_items) == 1
    assert local_items[0]["party"] == "Party Beta"


def test_clear_activities_guards_against_empty_params(temp_history_repo):
    repo, test_file = temp_history_repo
    with patch("shared.config.get_settings") as mock_settings:
        mock_settings.return_value.user_organization_id = ""
        mock_settings.return_value.organization_id = ""
        mock_settings.return_value.user_email = ""

        repo.record_activity({
            "command_id": "cmd_keep",
            "party": "Party Keep",
            "organization_id": "org_keep",
            "user_email": "keep@example.com",
        })
        repo.clear_activities(organization_id="", user_email="")

        with open(test_file, "r", encoding="utf-8") as f:
            docs = json.load(f)
        assert len(docs) == 1
