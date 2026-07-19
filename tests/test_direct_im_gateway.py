from __future__ import annotations

from center.backend.app.im.gateway import qq_event_to_inbound, wechat_update_to_inbound


def test_qq_gateway_only_converts_c2c_direct_messages() -> None:
    message = qq_event_to_inbound(
        "imc_000001",
        {
            "t": "C2C_MESSAGE_CREATE",
            "d": {
                "id": "qq-msg-1",
                "content": "查看异常",
                "author": {"user_openid": "openid-1", "username": "张三"},
            },
        },
    )

    assert message == {
        "connection_id": "imc_000001",
        "event_id": "qq-msg-1",
        "sender_id": "openid-1",
        "sender_name": "张三",
        "conversation_id": "openid-1",
        "text": "查看异常",
        "context_token": "qq-msg-1",
    }
    assert qq_event_to_inbound("imc_000001", {"t": "GROUP_AT_MESSAGE_CREATE", "d": {}}) is None


def test_wechat_gateway_only_converts_direct_ilink_updates() -> None:
    message = wechat_update_to_inbound(
        "imc_000002",
        {
            "message_id": "wx-msg-1",
            "from_user_id": "wx-user-1",
            "from_user_name": "李四",
            "context_token": "context-token-1",
            "message_type": "text",
            "text": {"content": "批准 apr_000001"},
        },
    )

    assert message == {
        "connection_id": "imc_000002",
        "event_id": "wx-msg-1",
        "sender_id": "wx-user-1",
        "sender_name": "李四",
        "conversation_id": "wx-user-1",
        "text": "批准 apr_000001",
        "context_token": "context-token-1",
    }
    assert wechat_update_to_inbound("imc_000002", {"message_type": "image"}) is None
