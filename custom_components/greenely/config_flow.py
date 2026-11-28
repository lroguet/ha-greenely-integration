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
        vol.Optional(GREENELY_FACILITY_ID): int,
    }
)


class Greenelyhub:
    """Class to authenticate with the host."""

    def __init__(self, hass: HomeAssistant, email: str, password: str) -> None:
        self.hass = hass
        self.email = email
        self.password = password
        self.api = GreenelyApi(self.email, self.password)

    async def authenticate(self) -> bool:
        """Test if we can authenticate with the host."""
        return await self.hass.async_add_executor_job(self.api.check_auth)

    async def get_facility_id(self) -> int:
        return int(await self.hass.async_add_executor_job(self.api.get_facility_id))


async def validate_input(hass: HomeAssistant, data: dict[str, Any]) -> dict[str, Any]:
    """Validate the user input allows us to connect."""
    hub = Greenelyhub(hass, data[CONF_EMAIL], data[CONF_PASSWORD])

    if not await hub.authenticate():
        raise InvalidAuth

    facility_id = data.get(GREENELY_FACILITY_ID)
    if facility_id is None:
        facility_id = await hub.get_facility_id()

    return {
        "title": f"Greenely Facility {facility_id}",
        "facility_id": facility_id,
    }


class ConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for Greenely."""

    VERSION = 1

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
        """Handle the initial step."""
        errors: dict[str, str] = {}
        if user_input is not None:
            try:
                info = await validate_input(self.hass, user_input)
            except InvalidAuth:
                errors["base"] = "invalid_auth"
            except Exception:
                _LOGGER.exception("Unexpected exception")
                errors["base"] = "unknown"
            else:
                options = {
                    GREENELY_ENERGY_STATISTICS: True,
                    GREENELY_STATISTICS_BACKFILL_DAYS: DEFAULT_STATISTICS_BACKFILL_DAYS,
                    GREENELY_ELECTRICITY_PRODUCTION: False,
                    GREENELY_PRICES: True,
                    GREENELY_FACILITY_ID: info["facility_id"],
                }
                return self.async_create_entry(
                    title=info["title"],
                    data=user_input,
                    options=options,
                )

        return self.async_show_form(
            step_id="user", data_schema=STEP_USER_DATA_SCHEMA, errors=errors
        )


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
            return self.async_create_entry(title="Manage Greenely", data=user_input)

        return self.async_show_form(
            step_id="init", data_schema=self._get_options_schema()
        )

    def _get_options_schema(self) -> vol.Schema:
        production_default = self._config_entry.options.get(
            GREENELY_ELECTRICITY_PRODUCTION,
            self._config_entry.options.get(GREENELY_DAILY_PRODUCED_ELECTRICITY, False),
        )
        schema: dict[Any, Any] = {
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

        facility_id = self._config_entry.options.get(
            GREENELY_FACILITY_ID, self._config_entry.data.get(GREENELY_FACILITY_ID)
        )
        if facility_id is not None and str(facility_id).isdigit():
            schema[vol.Optional(GREENELY_FACILITY_ID, default=int(facility_id))] = int
        else:
            schema[vol.Optional(GREENELY_FACILITY_ID)] = int

        return vol.Schema(schema)


class InvalidAuth(HomeAssistantError):
    """Error to indicate there is invalid auth."""
