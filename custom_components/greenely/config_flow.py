"""Config flow for Greenely integration."""

from __future__ import annotations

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

from .api import GreenelyApi
from .const import (
    DEFAULT_STATISTICS_BACKFILL_DAYS,
    DOMAIN,
    GREENELY_DAILY_PRODUCED_ELECTRICITY,
    GREENELY_ELECTRICITY_PRODUCTION,
    GREENELY_ENERGY_STATISTICS,
    GREENELY_FACILITY_ID,
    GREENELY_HOMEKIT_COMPATIBLE,
    GREENELY_PRICES,
    GREENELY_STATISTICS_BACKFILL_DAYS,
)

_LOGGER = logging.getLogger(__name__)

STEP_USER_DATA_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_EMAIL): str,
        vol.Required(CONF_PASSWORD): str,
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
        label = f"Facility {facility_id}"
    if facility.get("is_primary") is True:
        label = f"{label} (Primary)"
    return label


def format_entry_title(facility: dict[str, Any]) -> str:
    """Build a concise config entry title for the selected facility."""
    facility_id = str(facility["id"])
    street = str(facility.get("street") or "").strip()
    if street:
        return f"Greenely ({street})"
    return f"Greenely Facility {facility_id}"


class GreenelyHub:
    """Helper to authenticate and list facilities from Greenely."""

    def __init__(self, hass: HomeAssistant, email: str, password: str) -> None:
        self.hass = hass
        self.api = GreenelyApi(email, password)

    async def authenticate_and_fetch_facilities(self) -> list[dict[str, Any]]:
        """Authenticate with Greenely and return all facilities on the account."""
        if not await self.hass.async_add_executor_job(self.api.check_auth):
            raise InvalidAuth

        facilities = await self.hass.async_add_executor_job(self.api.get_facility_ids)
        if facilities is None:
            raise CannotConnect

        valid_facilities = [
            facility
            for facility in facilities
            if isinstance(facility, dict) and facility.get("id") is not None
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
        return GreenelyOptionsFlow(config_entry)

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Step 1: Collect Greenely email and password, then fetch facilities."""
        errors: dict[str, str] = {}
        if user_input is not None:
            email = user_input[CONF_EMAIL]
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

        return self.async_show_form(
            step_id="user", data_schema=STEP_USER_DATA_SCHEMA, errors=errors
        )

    async def async_step_facility(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Step 2: Let the user choose which Greenely facility to configure."""
        facility_by_id = {str(f["id"]): f for f in self._facilities}
        facility_options = {
            fid: format_facility_label(facility)
            for fid, facility in facility_by_id.items()
        }

        if user_input is not None:
            selected_id = str(user_input[GREENELY_FACILITY_ID])
            facility = facility_by_id[selected_id]

            await self.async_set_unique_id(selected_id)
            self._abort_if_unique_id_configured()

            stored_facility_id: int | str = (
                int(selected_id) if selected_id.isdigit() else selected_id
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
                    GREENELY_ELECTRICITY_PRODUCTION: False,
                    GREENELY_PRICES: True,
                    GREENELY_FACILITY_ID: stored_facility_id,
                },
            )

        primary = next(
            (f for f in self._facilities if f.get("is_primary") is True),
            self._facilities[0],
        )
        default_facility_id = str(primary["id"])

        data_schema = vol.Schema(
            {
                vol.Required(
                    GREENELY_FACILITY_ID, default=default_facility_id
                ): vol.In(facility_options),
            }
        )
        return self.async_show_form(step_id="facility", data_schema=data_schema)


class GreenelyOptionsFlow(OptionsFlow):
    """Handle an options flow for Greenely."""

    def __init__(self, config_entry: ConfigEntry) -> None:
        """Initialize Greenely options flow."""
        self._config_entry = config_entry

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Manage the Greenely options."""
        if user_input is not None:
            data = dict(user_input)
            if (
                GREENELY_FACILITY_ID not in data
                and GREENELY_FACILITY_ID in self._config_entry.options
            ):
                data[GREENELY_FACILITY_ID] = self._config_entry.options[
                    GREENELY_FACILITY_ID
                ]
            return self.async_create_entry(title="Manage Greenely", data=data)

        return self.async_show_form(
            step_id="init", data_schema=self._get_options_schema()
        )

    def _get_options_schema(self) -> vol.Schema:
        production_default = self._config_entry.options.get(
            GREENELY_ELECTRICITY_PRODUCTION,
            self._config_entry.options.get(GREENELY_DAILY_PRODUCED_ELECTRICITY, False),
        )
        return vol.Schema(
            {
                vol.Optional(
                    GREENELY_ENERGY_STATISTICS,
                    default=self._config_entry.options.get(
                        GREENELY_ENERGY_STATISTICS, True
                    ),
                ): bool,
                vol.Optional(
                    GREENELY_STATISTICS_BACKFILL_DAYS,
                    default=self._config_entry.options.get(
                        GREENELY_STATISTICS_BACKFILL_DAYS,
                        DEFAULT_STATISTICS_BACKFILL_DAYS,
                    ),
                ): vol.All(vol.Coerce(int), vol.Range(min=1, max=3650)),
                vol.Optional(
                    GREENELY_ELECTRICITY_PRODUCTION,
                    default=production_default,
                ): bool,
                vol.Optional(
                    GREENELY_PRICES,
                    default=self._config_entry.options.get(GREENELY_PRICES, True),
                ): bool,
                vol.Optional(
                    GREENELY_HOMEKIT_COMPATIBLE,
                    default=self._config_entry.options.get(
                        GREENELY_HOMEKIT_COMPATIBLE, False
                    ),
                ): bool,
            }
        )


class CannotConnect(HomeAssistantError):
    """Error to indicate we cannot connect to Greenely."""


class InvalidAuth(HomeAssistantError):
    """Error to indicate there is invalid auth."""


class NoFacilities(HomeAssistantError):
    """Error to indicate no facilities exist on the Greenely account."""
