"""Config flow for the Greenely Energy integration."""

from __future__ import annotations

from collections.abc import Mapping
import logging
from typing import Any

import voluptuous as vol

from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
)
from homeassistant.const import CONF_EMAIL, CONF_PASSWORD
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.httpx_client import get_async_client
from homeassistant.helpers.selector import (
    BooleanSelector,
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from .api import (
    GreenelyApi,
    GreenelyAuthError,
    GreenelyConnectionError,
    _is_valid_facility_id,
)
from .const import (
    DEFAULT_STATISTICS_BACKFILL_DAYS,
    DOMAIN,
    GREENELY_ENERGY_STATISTICS,
    GREENELY_FACILITY_ID,
    GREENELY_FACILITY_TIMEZONE,
    GREENELY_PRICES,
    GREENELY_STATISTICS_BACKFILL_DAYS,
    MAX_STATISTICS_BACKFILL_DAYS,
    MIN_STATISTICS_BACKFILL_DAYS,
)

_LOGGER = logging.getLogger(__name__)

STEP_USER_DATA_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_EMAIL): TextSelector(
            TextSelectorConfig(type=TextSelectorType.EMAIL, autocomplete="email")
        ),
        vol.Required(CONF_PASSWORD): TextSelector(
            TextSelectorConfig(
                type=TextSelectorType.PASSWORD, autocomplete="current-password"
            )
        ),
    }
)


def format_facility_label(facility: dict[str, Any]) -> str:
    """Build a human-readable dropdown label for a Greenely facility."""
    facility_id = str(facility["id"])
    address_parts = [
        str(part).strip()
        for part in (
            facility.get("street"),
            facility.get("zip_code"),
            facility.get("city"),
        )
        if part and str(part).strip()
    ]
    if address_parts:
        label = f"{', '.join(address_parts)} ({facility_id})"
    else:
        label = facility_id
    if facility.get("is_primary") is True:
        label = f"{label} ★"
    return label


def format_entry_title(facility: dict[str, Any]) -> str:
    """Build a concise config entry title for the selected facility."""
    facility_id = str(facility["id"])
    street = str(facility.get("street") or "").strip()
    if street:
        return f"Greenely Energy ({street})"
    return f"Greenely Energy Facility {facility_id}"


def _extract_facility_timezone(facility: dict[str, Any]) -> str | None:
    """Extract a non-empty IANA timezone name from a Greenely facility payload."""
    raw_tz = facility.get("timezone")
    if isinstance(raw_tz, str) and raw_tz.strip():
        return raw_tz.strip()
    return None


def _resolve_entry_facility_id(entry: ConfigEntry) -> Any:
    """Resolve the configured facility ID across data, options, and unique_id."""
    configured_facility_id = entry.data.get(GREENELY_FACILITY_ID)
    if configured_facility_id is None:
        configured_facility_id = entry.options.get(GREENELY_FACILITY_ID)
    if configured_facility_id is None:
        configured_facility_id = getattr(entry, "unique_id", None)
    return configured_facility_id


class GreenelyHub:
    """Helper to authenticate and list facilities from Greenely."""

    def __init__(self, hass: HomeAssistant, email: str, password: str) -> None:
        self.hass = hass
        self.api = GreenelyApi(
            email,
            password,
            get_async_client(hass),
            language=getattr(hass.config, "language", None),
        )

    async def authenticate_and_fetch_facilities(self) -> list[dict[str, Any]]:
        """Authenticate with Greenely and return all facilities on the account."""
        try:
            await self.api.async_ensure_auth()
            facilities = await self.api.async_get_facility_ids()
        except GreenelyAuthError as err:
            raise InvalidAuth from err
        except GreenelyConnectionError as err:
            raise CannotConnect from err
        if facilities is None:
            raise CannotConnect

        valid_facilities = [
            facility
            for facility in facilities
            if isinstance(facility, dict) and _is_valid_facility_id(facility.get("id"))
        ]
        if not valid_facilities:
            raise NoFacilities

        return valid_facilities


class GreenelyConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle config, reauth, and reconfigure flows for Greenely."""

    VERSION = 1

    def __init__(self) -> None:
        """Initialize the config flow state."""
        super().__init__()
        self._email: str = ""
        self._password: str = ""
        self._facilities: list[dict[str, Any]] = []

    @staticmethod
    @callback
    def async_get_options_flow(
        config_entry: ConfigEntry,
    ) -> GreenelyOptionsFlow:
        """Create the options flow."""
        return GreenelyOptionsFlow()

    async def _async_validate_credentials(
        self, email: str, password: str, context: str
    ) -> tuple[list[dict[str, Any]] | None, dict[str, str]]:
        """Authenticate credentials and fetch facilities, returning (facilities, errors)."""
        errors: dict[str, str] = {}
        hub = GreenelyHub(self.hass, email, password)
        try:
            facilities = await hub.authenticate_and_fetch_facilities()
        except InvalidAuth:
            errors["base"] = "invalid_auth"
        except CannotConnect:
            errors["base"] = "cannot_connect"
        except NoFacilities:
            errors["base"] = "no_facilities"
        except Exception:
            _LOGGER.exception("Unexpected exception during Greenely %s", context)
            errors["base"] = "unknown"
        else:
            return facilities, errors
        return None, errors

    def _credentials_schema(self, suggested_email: str | None = None) -> vol.Schema:
        """Return credentials schema with optional suggested email."""
        if suggested_email:
            return self.add_suggested_values_to_schema(
                STEP_USER_DATA_SCHEMA, {CONF_EMAIL: suggested_email}
            )
        return STEP_USER_DATA_SCHEMA

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Step 1: Collect Greenely email and password, then fetch facilities."""
        errors: dict[str, str] = {}
        suggested_email: str | None = None
        if user_input is not None:
            email = user_input[CONF_EMAIL].strip()
            password = user_input[CONF_PASSWORD]
            suggested_email = email
            facilities, errors = await self._async_validate_credentials(
                email, password, "setup"
            )
            if facilities is not None:
                self._email = email
                self._password = password
                self._facilities = facilities
                return await self.async_step_facility()

        return self.async_show_form(
            step_id="user",
            data_schema=self._credentials_schema(suggested_email),
            errors=errors,
        )

    async def async_step_facility(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Step 2: Let the user choose which Greenely facility to configure."""
        configured_ids = {
            str(uid) for uid in self._async_current_ids() if uid is not None
        }
        available_facilities = [
            f
            for f in self._facilities
            if str(f["id"]).strip() not in configured_ids
        ]
        facility_by_id = {str(f["id"]).strip(): f for f in self._facilities}
        errors: dict[str, str] = {}

        if user_input is not None:
            selected_id = str(user_input[GREENELY_FACILITY_ID]).strip()
            facility = facility_by_id.get(selected_id)
            if facility is not None:
                await self.async_set_unique_id(selected_id)
                self._abort_if_unique_id_configured()

                stored_facility_id: int | str = (
                    int(selected_id)
                    if selected_id.isascii() and selected_id.isdigit()
                    else selected_id
                )
                entry_data: dict[str, Any] = {
                    CONF_EMAIL: self._email,
                    CONF_PASSWORD: self._password,
                    GREENELY_FACILITY_ID: stored_facility_id,
                }
                facility_timezone = _extract_facility_timezone(facility)
                if facility_timezone is not None:
                    entry_data[GREENELY_FACILITY_TIMEZONE] = facility_timezone
                return self.async_create_entry(
                    title=format_entry_title(facility),
                    data=entry_data,
                    options={
                        GREENELY_ENERGY_STATISTICS: True,
                        GREENELY_STATISTICS_BACKFILL_DAYS: DEFAULT_STATISTICS_BACKFILL_DAYS,
                        GREENELY_PRICES: True,
                    },
                )
            errors["base"] = "unknown"

        if not available_facilities:
            return self.async_abort(reason="already_configured")

        facility_options = {
            str(facility["id"]).strip(): format_facility_label(facility)
            for facility in available_facilities
        }
        primary = next(
            (f for f in available_facilities if f.get("is_primary") is True),
            available_facilities[0],
        )
        default_facility_id = str(primary["id"]).strip()

        data_schema = vol.Schema(
            {
                vol.Required(
                    GREENELY_FACILITY_ID, default=default_facility_id
                ): SelectSelector(
                    SelectSelectorConfig(
                        options=[
                            SelectOptionDict(value=fid, label=label)
                            for fid, label in facility_options.items()
                        ],
                        mode=SelectSelectorMode.DROPDOWN,
                    )
                ),
            }
        )
        return self.async_show_form(
            step_id="facility", data_schema=data_schema, errors=errors
        )

    async def _async_update_credentials_step(
        self,
        *,
        entry: ConfigEntry,
        step_id: str,
        success_reason: str,
        context: str,
        user_input: dict[str, Any] | None,
    ) -> ConfigFlowResult:
        """Shared handler for reauth_confirm and reconfigure credential updates."""
        errors: dict[str, str] = {}
        configured_facility_id = _resolve_entry_facility_id(entry)
        existing_email = str(entry.data.get(CONF_EMAIL, ""))
        suggested_email = existing_email

        if user_input is not None:
            email = user_input[CONF_EMAIL].strip()
            password = user_input[CONF_PASSWORD]
            suggested_email = email
            facilities, errors = await self._async_validate_credentials(
                email, password, context
            )
            if facilities is not None:
                facility_ids = {str(f["id"]).strip() for f in facilities}
                if (
                    configured_facility_id is not None
                    and str(configured_facility_id).strip() not in facility_ids
                ):
                    return self.async_abort(reason="wrong_account")

                return self.async_update_reload_and_abort(
                    entry,
                    data_updates={
                        CONF_EMAIL: email,
                        CONF_PASSWORD: password,
                    },
                    reason=success_reason,
                )

        return self.async_show_form(
            step_id=step_id,
            data_schema=self._credentials_schema(suggested_email),
            errors=errors,
            description_placeholders={
                "email": existing_email,
                "facility_id": (
                    str(configured_facility_id)
                    if configured_facility_id is not None
                    else "—"
                ),
            },
        )

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        """Handle reauthentication when Greenely credentials become invalid."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Prompt the user to enter updated Greenely credentials."""
        return await self._async_update_credentials_step(
            entry=self._get_reauth_entry(),
            step_id="reauth_confirm",
            success_reason="reauth_successful",
            context="reauth",
            user_input=user_input,
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Allow the user to proactively update credentials via Reconfigure."""
        return await self._async_update_credentials_step(
            entry=self._get_reconfigure_entry(),
            step_id="reconfigure",
            success_reason="reconfigure_successful",
            context="reconfigure",
            user_input=user_input,
        )


class GreenelyOptionsFlow(OptionsFlow):
    """Handle an options flow for Greenely."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Manage the Greenely options."""
        if user_input is not None:
            data = dict(user_input)
            if GREENELY_STATISTICS_BACKFILL_DAYS in data:
                data[GREENELY_STATISTICS_BACKFILL_DAYS] = int(
                    data[GREENELY_STATISTICS_BACKFILL_DAYS]
                )
            if (
                GREENELY_FACILITY_ID not in self.config_entry.data
                and GREENELY_FACILITY_ID not in data
                and GREENELY_FACILITY_ID in self.config_entry.options
            ):
                data[GREENELY_FACILITY_ID] = self.config_entry.options[
                    GREENELY_FACILITY_ID
                ]
            return self.async_create_entry(data=data)

        return self.async_show_form(
            step_id="init", data_schema=self._get_options_schema()
        )

    def _get_options_schema(self) -> vol.Schema:
        return vol.Schema(
            {
                vol.Optional(
                    GREENELY_ENERGY_STATISTICS,
                    default=self.config_entry.options.get(
                        GREENELY_ENERGY_STATISTICS, True
                    ),
                ): BooleanSelector(),
                vol.Optional(
                    GREENELY_STATISTICS_BACKFILL_DAYS,
                    default=self.config_entry.options.get(
                        GREENELY_STATISTICS_BACKFILL_DAYS,
                        DEFAULT_STATISTICS_BACKFILL_DAYS,
                    ),
                ): NumberSelector(
                    NumberSelectorConfig(
                        min=MIN_STATISTICS_BACKFILL_DAYS,
                        max=MAX_STATISTICS_BACKFILL_DAYS,
                        step=1,
                        mode=NumberSelectorMode.BOX,
                    )
                ),
                vol.Optional(
                    GREENELY_PRICES,
                    default=self.config_entry.options.get(
                        GREENELY_PRICES,
                        self.config_entry.data.get(GREENELY_PRICES, True),
                    ),
                ): BooleanSelector(),
            }
        )


class CannotConnect(HomeAssistantError):
    """Error to indicate we cannot connect to Greenely."""


class InvalidAuth(HomeAssistantError):
    """Error to indicate there is invalid auth."""


class NoFacilities(HomeAssistantError):
    """Error to indicate no facilities exist on the Greenely account."""
