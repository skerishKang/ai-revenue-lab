"""Regression for Chat's shared PC-target transport hint."""
from _support.read_input import validate_payload


def test_chat_contract_accepts_optional_pc_device_id():
    payload = {
        "messages": [{"role": "user", "content": "hello"}],
        "tier": "admin", "skill": "auto",
        "device_id": "device_mock",
    }
    assert isinstance(validate_payload(payload), tuple)
