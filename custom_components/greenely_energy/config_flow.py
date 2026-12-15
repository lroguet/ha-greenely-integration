"""Config flow for Greenely integration."""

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
    GREENELY_PRICES,
    GREENELY_STATISTICS_BACKFILL_DAYS,
)

_LOGGER = logging.getLogger(__name__)

def _build_credentials_schema(default_email: str | None = None) -> vol.Schema:
    """Build the email/password schema used by user and reauth steps."""
    email_field = (
        vol.Required(CONF_EMAIL, default=default_email)
        if default_email is not None
        else vol.Required(CONF_EMAIL)
    )
    return vol.Schema(
        {
            email_field: TextSelector(
                TextSelectorConfig(type=TextSelectorType.EMAIL, autocomplete="email")
            ),
            vol.Required(CONF_PASSWORD): TextSelector(
                TextSelectorConfig(
                    type=TextSelectorType.PASSWORD, autocomplete="current-password"
                )
            ),
        }
    )


STEP_USER_DATA_SCHEMA = _build_credentials_schema()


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
        label = f"Facility {facility_id}"
    if facility.get("is_primary") is True:
        label = f"{label} (Primary)"
    return label


def format_entry_title(facility: dict[str, Any]) -> str:
    """Build a concise config entry title for the selected facility."""
    facility_id = str(facility["id"])
    street = str(facility.get("street") or "").strip()
    if street:
        return f"Greenely Energy ({street})"
    return f"Greenely Energy Facility {facility_id}"


class GreenelyHub:
    """Helper to authenticate and list facilities from Greenely."""

    def __init__(self, hass: HomeAssistant, email: str, password: str) -> None:
        self.hass = hass
        self.api = GreenelyApi(email, password)

    async def authenticate_and_fetch_facilities(self) -> list[dict[str, Any]]:
        """Authenticate with Greenely and return all facilities on the account."""
        try:
            await self.hass.async_add_executor_job(self.api.ensure_auth)
            facilities = await self.hass.async_add_executor_job(
                self.api.get_facility_ids
            )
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
    """Handle a two-step config flow for Greenely (credentials -> facility)."""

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

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Step 1: Collect Greenely email and password, then fetch facilities."""
        errors: dict[str, str] = {}
        if user_input is not None:
            email = user_input[CONF_EMAIL].strip()
            password = user_input[CONF_PASSWORD]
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
                _LOGGER.exception("Unexpected exception during Greenely setup")
                errors["base"] = "unknown"
            else:
                self._email = email
                self._password = password
                self._facilities = facilities
                return await self.async_step_facility()

        default_email = (
            user_input.get(CONF_EMAIL) if user_input is not None else None
        )
        return self.async_show_form(
            step_id="user",
            data_schema=_build_credentials_schema(default_email),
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
                return self.async_create_entry(
                    title=format_entry_title(facility),
                    data={
                        CONF_EMAIL: self._email,
                        CONF_PASSWORD: self._password,
                        GREENELY_FACILITY_ID: stored_facility_id,
                    },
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

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        """Handle reauthentication when Greenely credentials become invalid."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Prompt the user to enter updated Greenely credentials."""
        reauth_entry = self._get_reauth_entry()
        errors: dict[str, str] = {}

        if user_input is not None:
            email = user_input[CONF_EMAIL].strip()
            password = user_input[CONF_PASSWORD]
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
                _LOGGER.exception("Unexpected exception during Greenely reauth")
                errors["base"] = "unknown"
            else:
                configured_facility_id = reauth_entry.data.get(GREENELY_FACILITY_ID)
                if configured_facility_id is None:
                    configured_facility_id = reauth_entry.options.get(
                        GREENELY_FACILITY_ID
                    )
                if configured_facility_id is None:
                    configured_facility_id = getattr(reauth_entry, "unique_id", None)
                facility_ids = {str(f["id"]).strip() for f in facilities}
                if (
                    configured_facility_id is not None
                    and str(configured_facility_id).strip() not in facility_ids
                ):
                    return self.async_abort(reason="wrong_account")

                return self.async_update_reload_and_abort(
                    reauth_entry,
                    data_updates={
                        CONF_EMAIL: email,
                        CONF_PASSWORD: password,
                    },
                )

        default_email = (
            user_input[CONF_EMAIL]
            if user_input is not None and CONF_EMAIL in user_input
            else reauth_entry.data.get(CONF_EMAIL, "")
        )
        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=_build_credentials_schema(default_email),
            errors=errors,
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
                        min=1,
                        max=3650,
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
