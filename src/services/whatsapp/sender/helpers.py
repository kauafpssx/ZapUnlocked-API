import asyncio
import json
import random
import re
import time
from google.protobuf.json_format import ParseDict

from src.services.whatsapp import state as _wa_state
from src.services.whatsapp import storage
from src.utils.logger import logger


def build_jid(phone_or_jid: str):
    """Build a proper neonize JID from a phone number or full JID string.

    Accepts:
      - Phone number: "5511999999999" → @s.whatsapp.net
      - Group JID:    "120363XXXXXXXX@g.us" → @g.us (group)
      - Full JID:     "5511999999999@s.whatsapp.net" → @s.whatsapp.net
    """
    from neonize.utils.jid import build_jid as neonize_build_jid

    clean = phone_or_jid.replace(" ", "").replace("+", "")
    if "@" in clean:
        user, server = clean.split("@", 1)
        if server == "lid":
            return neonize_build_jid(user, "lid")
        if server in ("g.us", "s.whatsapp.net", "broadcast"):
            return neonize_build_jid(user, server)
        # unknown suffix — default to s.whatsapp.net
        return neonize_build_jid(user, "s.whatsapp.net")
    return neonize_build_jid(clean, "s.whatsapp.net")


def resolve_direct_target(client, target_jid):
    """Prefer the current LID so PN->LID session migration cannot lose delivery."""
    if getattr(target_jid, "Server", None) != "s.whatsapp.net":
        return target_jid

    try:
        users = client.get_user_info(target_jid)
        if users:
            lid = users[0].UserInfo.LID
            if getattr(lid, "User", None) and getattr(lid, "Server", None) == "lid":
                logger.debug("Resolved recipient PN={} to LID={}", target_jid.User, lid.User)
                return lid
    except Exception as exc:
        logger.warning("Could not resolve recipient {} to LID; using PN: {}", target_jid.User, exc)

    return target_jid


def _ensure_client(session_id: str = "1"):
    client = _wa_state.get_client(session_id)
    if not client or not _wa_state.get_is_ready(session_id):
        raise Exception("WhatsApp is not connected.")
    return client


async def _save_to_history(jid: str, message_content: dict, res, session_id: str = "1"):
    try:
        if not res or not hasattr(res, "ID"):
            return

        phone = jid.split("@")[0]
        msg_dict = {
            "key": {
                "remoteJid": jid,
                "fromMe": True,
                "id": res.ID
            },
            "messageTimestamp": int(time.time()),
            "pushName": "You",
            "message": message_content
        }
        await storage.add_message_to_history(phone, msg_dict, session_id)
    except Exception:
        pass


async def _dispatch_sent_event(jid: str, event_type: str, res, session_id: str = "1"):
    try:
        if not res or not hasattr(res, "ID"):
            return

        from src.services.webhooks.dispatcher import dispatch_event
        from src.services.stats import increment
        phone = jid.split("@")[0]

        increment("messages_sent", session_id=session_id)
        payload = {"to": phone, "type": event_type, "messageId": res.ID}
        await dispatch_event("message.sent", payload, session_id)
        await dispatch_event(f"message.sent.{event_type}", payload, session_id)
        try:
            from src.repositories.message_status import record_sent
            record_sent(session_id, res.ID, jid)
        except Exception as e:
            logger.debug(f"message_status record_sent failed: {e}")
    except Exception as e:
        logger.error(f"Failed to dispatch message.sent: {e}")


def _parse_delay(val) -> float:
    if val is None:
        return 0.0
    if isinstance(val, (int, float)):
        return float(max(0.0, min(15.0, val)))
    m = re.match(r'^(\d+(?:\.\d+)?)-(\d+(?:\.\d+)?)$', str(val).strip())
    if m:
        lo, hi = float(m.group(1)), float(m.group(2))
        return round(random.uniform(min(lo, hi), max(lo, hi)), 3)
    try:
        return float(max(0.0, min(15.0, float(val))))
    except Exception:
        return 0.0


async def apply_pre_send(jid: str, options: dict, client) -> None:
    if not options:
        return
    delay_typing = options.get("delay_typing")
    delay_message = options.get("delay_message")
    if delay_typing:
        secs = _parse_delay(delay_typing)
        if secs > 0:
            try:
                from neonize.utils.enum import ChatPresence, ChatPresenceMedia
                jid_obj = build_jid(jid)
                await asyncio.to_thread(
                    client.send_chat_presence, jid_obj, ChatPresence.CHAT_PRESENCE_COMPOSING, ChatPresenceMedia.CHAT_PRESENCE_MEDIA_TEXT
                )
                await asyncio.sleep(secs)
                await asyncio.to_thread(
                    client.send_chat_presence, jid_obj, ChatPresence.CHAT_PRESENCE_PAUSED, ChatPresenceMedia.CHAT_PRESENCE_MEDIA_TEXT
                )
            except Exception as e:
                logger.warning(f"send_chat_presence failed: {e}")
    if delay_message:
        secs = _parse_delay(delay_message)
        if secs > 0:
            await asyncio.sleep(secs)


def _build_context_info(quoted_dict: dict, mentioned: list = None):
    """Rebuild a ContextInfo proto from a history dictionary, with optional @mentions."""
    from neonize.proto.waE2E.WAWebProtobufsE2E_pb2 import ContextInfo, Message

    mentioned_jids = []
    if mentioned:
        for phone in mentioned:
            clean = str(phone).replace("+", "").replace(" ", "").replace("-", "")
            if "@" not in clean:
                clean = f"{clean}@s.whatsapp.net"
            mentioned_jids.append(clean)

    if not quoted_dict and not mentioned_jids:
        return None

    if not quoted_dict:
        return ContextInfo(mentionedJID=mentioned_jids)

    try:
        key = quoted_dict.get("key", {})
        msg_id = key.get("id")
        remote_jid = key.get("remoteJid")
        from_me = key.get("fromMe", False)

        participant = quoted_dict.get("participant")
        if not participant and remote_jid:
            if not remote_jid.endswith("@g.us"):
                if not from_me:
                    participant = remote_jid

        content_dict = quoted_dict.get("message", {})
        msg_proto = ParseDict(content_dict, Message())

        return ContextInfo(
            stanzaID=msg_id,
            participant=participant,
            quotedMessage=msg_proto,
            mentionedJID=mentioned_jids,
        )
    except Exception as e:
        logger.error(f"Failed to reconstruct ContextInfo for quote: {e}")
        if mentioned_jids:
            return ContextInfo(mentionedJID=mentioned_jids)
        return None


def _build_message_info(quoted_dict: dict):
    """Rebuild a Neonize Message (with Info and Payload) proto from a history dictionary."""
    from neonize.proto.Neonize_pb2 import Message as NeonizeMessage, MessageInfo, MessageSource, JID as NeonizeJID
    from neonize.proto.waE2E.WAWebProtobufsE2E_pb2 import Message as WAMessage

    if not quoted_dict:
        return None

    try:
        key = quoted_dict.get("key", {})
        msg_id = key.get("id")
        remote_jid_str = key.get("remoteJid", "")
        from_me = key.get("fromMe", False)

        chat_jid_obj = build_jid(remote_jid_str)
        source = MessageSource(
            Chat=NeonizeJID(
                User=chat_jid_obj.User,
                Server=chat_jid_obj.Server,
                RawAgent=0,
                Device=0,
                Integrator=0
            ),
            Sender=NeonizeJID(
                User=chat_jid_obj.User,
                Server=chat_jid_obj.Server,
                RawAgent=0,
                Device=0,
                Integrator=0
            ),
            SenderAlt=NeonizeJID(User="", Server="", RawAgent=0, Device=0, Integrator=0),
            RecipientAlt=NeonizeJID(User="", Server="", RawAgent=0, Device=0, Integrator=0),
            BroadcastListOwner=NeonizeJID(User="", Server="", RawAgent=0, Device=0, Integrator=0),
            IsFromMe=from_me,
            IsGroup=remote_jid_str.endswith("@g.us")
        )
        info = MessageInfo(
            ID=msg_id,
            MessageSource=source,
            ServerID=0,
            Type="",
            Pushname="",
            Timestamp=0,
            Category="",
            Multicast=False,
            MediaType="",
            Edit=""
        )

        content_dict = quoted_dict.get("message", {})
        msg_proto = ParseDict(content_dict, WAMessage())

        return NeonizeMessage(
            Info=info,
            Message=msg_proto,
            IsEphemeral=False,
            IsViewOnce=False,
            IsViewOnceV2=False,
            IsViewOnceV2Extension=False,
            IsDocumentWithCaption=False,
            IsLottieSticker=False,
            IsEdit=False,
            UnavailableRequestID="",
            RetryCount=0
        )
    except Exception as e:
        logger.error(f"Failed to reconstruct Neonize Message for quote: {e}")
        return None
