"""WXR WeChat env -> Hermes GatewayConfig bridge."""
from __future__ import annotations

from gateway.platform_env import EnvCred, env_home_channel, strip_slash

ENV_ENABLE_CREDENTIALS = ("WXR_SENDAPI_URL",)


def _wxr_row(config) -> None:
    from gateway.config import Platform

    EnvCred(
        Platform("wxr_wechat"),
        (("WXR_SENDAPI_URL",),),
        token="WXR_TOKEN",
        optional_stripped=(
            ("base_url", "WXR_SENDAPI_URL", strip_slash),
            ("dm_policy", "WXR_DM_POLICY", str.lower),
            ("group_policy", "WXR_GROUP_POLICY", str.lower),
            ("allow_from", "WXR_ALLOWED_USERS"),
            ("group_allow_from", "WXR_GROUP_ALLOWED_USERS"),
        ),
    )(config)


def _wxr_home(config) -> None:
    from gateway.config import Platform

    env_home_channel(config, Platform("wxr_wechat"), "WXR_HOME_CHANNEL", strip=True)


ENV_OVERRIDES = (_wxr_row, _wxr_home)

AUTHZ = {
    "allowed_users_env": "WXR_ALLOWED_USERS",
    "allow_all_env": "WXR_ALLOW_ALL_USERS",
    "own_policy_env": ("WXR_DM_POLICY", "WXR_GROUP_POLICY"),
    "allowlist_suppresses_pairing": True,
}
