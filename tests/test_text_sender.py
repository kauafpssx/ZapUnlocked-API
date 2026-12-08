import asyncio
from unittest.mock import MagicMock

import pytest

from src.services.whatsapp.sender.helpers import resolve_direct_target
from src.services.whatsapp.sender.text import _send_with_confirmation


def _jid(user, server):
    jid = MagicMock()
    jid.User = user
    jid.Server = server
    return jid


def test_direct_send_prefers_lid_returned_by_whatsapp():
    client = MagicMock()
    pn = _jid("5511999999999", "s.whatsapp.net")
    lid = _jid("123456789", "lid")
    client.get_user_info.return_value = [MagicMock(UserInfo=MagicMock(LID=lid))]

    assert resolve_direct_target(client, pn) is lid
    client.get_user_info.assert_called_once_with(pn)


def test_direct_send_falls_back_to_phone_jid_when_lid_lookup_fails():
    client = MagicMock()
    pn = _jid("5511999999999", "s.whatsapp.net")
    client.get_user_info.side_effect = RuntimeError("mapping unavailable")

    assert resolve_direct_target(client, pn) is pn


def test_group_send_does_not_query_lid():
    client = MagicMock()
    group = _jid("120363000000000001", "g.us")

    assert resolve_direct_target(client, group) is group
    client.get_user_info.assert_not_called()


def test_send_requires_message_id():
    client = MagicMock()
    client.send_message.return_value = None

    with pytest.raises(RuntimeError, match="missing message ID"):
        asyncio.run(_send_with_confirmation(client, MagicMock(), "hello"))


def test_send_returns_acknowledged_response():
    client = MagicMock()
    response = MagicMock()
    response.ID = "message-123"
    client.send_message.return_value = response

    assert asyncio.run(_send_with_confirmation(client, MagicMock(), "hello")) is response
