import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

from src.services.whatsapp.sender.interactive import send_button_message


def test_button_message_sends_to_resolved_lid():
    client = MagicMock()
    response = MagicMock(ID="button-message-123")
    client.send_message.return_value = response
    lid = MagicMock(User="265811264585911", Server="lid")

    with patch("src.services.whatsapp.sender.interactive._ensure_client", return_value=client), \
         patch("src.services.whatsapp.sender.interactive.apply_pre_send", new_callable=AsyncMock), \
         patch("src.services.whatsapp.sender.interactive._save_to_history", new_callable=AsyncMock), \
         patch("src.services.whatsapp.sender.interactive._dispatch_sent_event", new_callable=AsyncMock), \
         patch("src.services.whatsapp.sender.interactive.resolve_direct_target", return_value=lid) as resolve:
        result = asyncio.run(send_button_message(
            "555185867410@s.whatsapp.net",
            "Pagamento realizado?",
            [{"type": "quick_reply", "buttonText": "Sim", "id": "sim"}],
        ))

    assert result is response
    resolve.assert_called_once()
    assert client.send_message.call_args.args[0] is lid
