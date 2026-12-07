"""云音乐配置流程：不再填写外部 API 地址。"""

from __future__ import annotations

import logging
import time
from typing import Any
from urllib.parse import quote

import voluptuous as vol

from homeassistant.config_entries import ConfigEntry, ConfigFlow, OptionsFlow
from homeassistant.core import callback
from homeassistant.data_entry_flow import FlowResult
from homeassistant.helpers.selector import selector

from .api import LoginFailed, NeteaseError
from .const import (
    CONF_BILIBILI_FALLBACK,
    CONF_MEDIA_PLAYERS,
    CONF_PROXY,
    CONF_QUALITY,
    DEFAULT_BILIBILI_FALLBACK,
    DEFAULT_PROXY,
    DEFAULT_QUALITY,
    DOMAIN,
    NAME,
    QR_IMAGE_URL,
    QR_STATUS_EXPIRED,
    QR_STATUS_OK,
    QR_STATUS_WAIT_CONFIRM,
    QR_TTL,
    QUALITY_OPTIONS,
)
from .runtime import CloudMusicRuntime

_LOGGER = logging.getLogger(__name__)


def _quality_selector() -> dict[str, Any]:
    return {
        "select": {
            "options": [
                {"value": value, "label": label}
                for value, label in QUALITY_OPTIONS.items()
            ],
            "mode": "dropdown",
        }
    }


def _players_selector() -> dict[str, Any]:
    return {"entity": {"domain": "media_player", "multiple": True}}


class CloudMusicConfigFlow(ConfigFlow, domain=DOMAIN):
    VERSION = 4

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        if self._async_current_entries():
            return self.async_abort(reason="single_instance_allowed")

        if user_input is not None:
            return self.async_create_entry(
                title=NAME,
                data={},
                options={
                    CONF_QUALITY: user_input.get(CONF_QUALITY, DEFAULT_QUALITY),
                    CONF_MEDIA_PLAYERS: user_input.get(CONF_MEDIA_PLAYERS) or [],
                    CONF_PROXY: user_input.get(CONF_PROXY, DEFAULT_PROXY),
                },
            )

        schema = vol.Schema(
            {
                vol.Required(CONF_QUALITY, default=DEFAULT_QUALITY): selector(
                    _quality_selector()
                ),
                vol.Optional(CONF_MEDIA_PLAYERS, default=[]): selector(
                    _players_selector()
                ),
            }
        )
        return self.async_show_form(step_id="user", data_schema=schema)

    @staticmethod
    @callback
    def async_get_options_flow(entry: ConfigEntry) -> "CloudMusicOptionsFlow":
        return CloudMusicOptionsFlow()


class CloudMusicOptionsFlow(OptionsFlow):
    @property
    def runtime(self) -> CloudMusicRuntime:
        return self.config_entry.runtime_data

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        menu = ["settings", "login", "login_qr"]
        if self.runtime.logged_in:
            menu.append("logout")
        return self.async_show_menu(step_id="init", menu_options=menu)

    async def async_step_settings(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        options = self.config_entry.options
        if user_input is not None:
            return self.async_create_entry(
                title="", data={**options, **user_input}
            )

        schema = vol.Schema(
            {
                vol.Optional(
                    CONF_MEDIA_PLAYERS,
                    default=options.get(CONF_MEDIA_PLAYERS, []),
                ): selector(_players_selector()),
                vol.Required(
                    CONF_QUALITY, default=options.get(CONF_QUALITY, DEFAULT_QUALITY)
                ): selector(_quality_selector()),
                vol.Optional(
                    CONF_PROXY, default=options.get(CONF_PROXY, DEFAULT_PROXY)
                ): selector({"boolean": {}}),
                vol.Optional(
                    CONF_BILIBILI_FALLBACK,
                    default=options.get(
                        CONF_BILIBILI_FALLBACK, DEFAULT_BILIBILI_FALLBACK
                    ),
                ): selector({"boolean": {}}),
            }
        )
        return self.async_show_form(step_id="settings", data_schema=schema)

    async def async_step_login(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        return self.async_show_menu(
            step_id="login",
            menu_options=["login_qr", "login_phone", "login_email", "login_cookie"],
        )

    async def async_step_login_qr(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """扫码登录：表单里展示二维码，提交即查询扫码结果。"""
        errors: dict[str, str] = {}
        client = self.runtime.client
        assert client is not None

        key = await self._async_qr_key()
        if user_input is not None:
            try:
                result = await client.async_qr_check(key)
            except NeteaseError as err:
                _LOGGER.warning("扫码登录检查失败：%s", err)
                errors["base"] = "api_failed"
            else:
                code = int(result.get("code") or 0)
                if code == QR_STATUS_OK:
                    account = result.get("account") or await client.async_account()
                    if account is not None:
                        await self.runtime.async_set_account(account)
                        self.runtime.qr.update(key=None, time=0.0, url="")
                        return self.async_create_entry(
                            title="", data=self.config_entry.options
                        )
                    errors["base"] = "login_failed"
                elif code == QR_STATUS_WAIT_CONFIRM:
                    errors["base"] = "qr_wait_confirm"
                elif code == QR_STATUS_EXPIRED:
                    errors["base"] = "qr_expired"
                    key = await self._async_qr_key(refresh=True)
                else:
                    errors["base"] = "qr_wait_scan"

        url = f"https://music.163.com/login?codekey={key}"
        return self.async_show_form(
            step_id="login_qr",
            data_schema=vol.Schema({}),
            errors=errors,
            description_placeholders={
                "qr_image": QR_IMAGE_URL.format(quote(url, safe="")),
                "qr_url": url,
            },
        )

    async def _async_qr_key(self, refresh: bool = False) -> str:
        """复用未过期的二维码 key，避免每次进入表单都换一张图。"""
        client = self.runtime.client
        assert client is not None
        qr = self.runtime.qr
        now = time.time()
        key = str(qr.get("key") or "")
        expired = now - float(qr.get("time") or 0) > QR_TTL
        if refresh or not key or expired:
            key = await client.async_qr_key()
            qr.update(
                key=key,
                time=now,
                url=f"https://music.163.com/login?codekey={key}",
            )
        return key

    async def async_step_login_phone(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            try:
                await self.runtime.async_login_cellphone(
                    user_input["phone"], user_input["password"]
                )
            except LoginFailed as err:
                _LOGGER.warning("手机号登录失败：%s", err)
                errors["base"] = "login_failed"
            except NeteaseError as err:
                _LOGGER.warning("手机号登录接口异常：%s", err)
                errors["base"] = "api_failed"
            else:
                return self.async_create_entry(title="", data=self.config_entry.options)

        schema = vol.Schema(
            {
                vol.Required("phone"): str,
                vol.Required("password"): selector({"text": {"type": "password"}}),
            }
        )
        return self.async_show_form(
            step_id="login_phone", data_schema=schema, errors=errors
        )

    async def async_step_login_email(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            try:
                await self.runtime.async_login_email(
                    user_input["email"], user_input["password"]
                )
            except LoginFailed as err:
                _LOGGER.warning("邮箱登录失败：%s", err)
                errors["base"] = "login_failed"
            except NeteaseError as err:
                _LOGGER.warning("邮箱登录接口异常：%s", err)
                errors["base"] = "api_failed"
            else:
                return self.async_create_entry(title="", data=self.config_entry.options)

        schema = vol.Schema(
            {
                vol.Required("email"): str,
                vol.Required("password"): selector({"text": {"type": "password"}}),
            }
        )
        return self.async_show_form(
            step_id="login_email", data_schema=schema, errors=errors
        )

    async def async_step_login_cookie(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            try:
                await self.runtime.async_login_cookie(user_input["cookie"])
            except LoginFailed as err:
                _LOGGER.warning("Cookie 登录失败：%s", err)
                errors["base"] = "login_failed"
            except NeteaseError as err:
                _LOGGER.warning("Cookie 登录接口异常：%s", err)
                errors["base"] = "api_failed"
            else:
                return self.async_create_entry(title="", data=self.config_entry.options)

        schema = vol.Schema(
            {
                vol.Required("cookie"): selector(
                    {"text": {"multiline": True, "type": "text"}}
                )
            }
        )
        return self.async_show_form(
            step_id="login_cookie", data_schema=schema, errors=errors
        )

    async def async_step_logout(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        if user_input is not None:
            await self.runtime.async_logout()
            return self.async_create_entry(title="", data=self.config_entry.options)
        return self.async_show_form(step_id="logout", data_schema=vol.Schema({}))
