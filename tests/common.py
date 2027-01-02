"""Shared test stubs and constants for Greenely Energy unit tests."""

from __future__ import annotations

import asyncio
from datetime import datetime
from enum import IntEnum, StrEnum
from pathlib import Path
import sys
import types
from unittest.mock import MagicMock
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

STOCKHOLM = ZoneInfo("Europe/Stockholm")
HELSINKI = ZoneInfo("Europe/Helsinki")


def install_ha_stubs() -> None:
    """Install minimal Home Assistant stubs when running outside an HA venv."""
    if "httpx" not in sys.modules:
        httpx_mod = types.ModuleType("httpx")

        class HTTPError(Exception):
            pass

        class Codes:
            ok = 200

        class AsyncClient:
            async def get(self, *args, **kwargs):
                raise NotImplementedError

            async def post(self, *args, **kwargs):
                raise NotImplementedError

        httpx_mod.HTTPError = HTTPError  # type: ignore[attr-defined]
        httpx_mod.codes = Codes  # type: ignore[attr-defined]
        httpx_mod.Response = object  # type: ignore[attr-defined]
        httpx_mod.AsyncClient = AsyncClient  # type: ignore[attr-defined]
        httpx_mod.get = MagicMock()  # type: ignore[attr-defined]
        httpx_mod.post = MagicMock()  # type: ignore[attr-defined]
        sys.modules["httpx"] = httpx_mod

    if "homeassistant" in sys.modules:
        return

    def _pkg(name: str) -> types.ModuleType:
        mod = types.ModuleType(name)
        mod.__path__ = []  # type: ignore[attr-defined]
        sys.modules[name] = mod
        return mod

    _pkg("homeassistant")
    _pkg("homeassistant.components")
    _pkg("homeassistant.components.diagnostics")
    _pkg("homeassistant.components.recorder")
    _pkg("homeassistant.components.sensor")
    _pkg("homeassistant.helpers")
    _pkg("homeassistant.util")

    # homeassistant.components.diagnostics
    diag_mod = sys.modules["homeassistant.components.diagnostics"]
    diag_mod.REDACTED = "**REDACTED**"  # type: ignore[attr-defined]

    def async_redact_data(data, to_redact):
        if isinstance(data, dict):
            return {
                key: (
                    diag_mod.REDACTED
                    if key in to_redact
                    else async_redact_data(value, to_redact)
                )
                for key, value in data.items()
            }
        if isinstance(data, list):
            return [async_redact_data(item, to_redact) for item in data]
        return data

    diag_mod.async_redact_data = async_redact_data  # type: ignore[attr-defined]

    # homeassistant.const
    const_mod = types.ModuleType("homeassistant.const")

    class UnitOfEnergy:
        KILO_WATT_HOUR = "kWh"

    class Platform:
        SENSOR = "sensor"

    const_mod.UnitOfEnergy = UnitOfEnergy  # type: ignore[attr-defined]
    const_mod.Platform = Platform  # type: ignore[attr-defined]
    const_mod.CONF_EMAIL = "email"  # type: ignore[attr-defined]
    const_mod.CONF_PASSWORD = "password"  # type: ignore[attr-defined]
    sys.modules["homeassistant.const"] = const_mod

    # homeassistant.core
    core_mod = types.ModuleType("homeassistant.core")

    class SupportsResponse(StrEnum):
        NONE = "none"
        OPTIONAL = "optional"
        ONLY = "only"

    class ServiceCall:
        def __init__(
            self, domain: str = "", service: str = "", data: dict | None = None
        ) -> None:
            self.domain = domain
            self.service = service
            self.data = dict(data or {})

    class _FakeServiceRegistry:
        def __init__(self) -> None:
            self._services: dict[tuple[str, str], tuple] = {}

        def async_register(
            self,
            domain: str,
            service: str,
            service_func,
            schema=None,
            supports_response: SupportsResponse = SupportsResponse.NONE,
        ) -> None:
            self._services[(domain, service)] = (
                service_func,
                schema,
                supports_response,
            )

        def has_service(self, domain: str, service: str) -> bool:
            return (domain, service) in self._services

        async def async_call(
            self,
            domain: str,
            service: str,
            service_data: dict | None = None,
            *,
            blocking: bool = False,
            return_response: bool = False,
        ):
            service_func, _schema, _supports = self._services[(domain, service)]
            call = ServiceCall(domain, service, service_data)
            return await service_func(call)

    class _FakeConfigEntries:
        def __init__(self) -> None:
            self._entries: dict[str, object] = {}

        def async_entries(self, domain: str | None = None) -> list:
            if domain is None:
                return list(self._entries.values())
            return [
                entry
                for entry in self._entries.values()
                if getattr(entry, "domain", None) == domain
            ]

        def async_get_entry(self, entry_id: str):
            return self._entries.get(entry_id)

        def async_update_entry(
            self,
            entry,
            *,
            data=None,
            options=None,
            unique_id=None,
        ) -> bool:
            changed = False
            if data is not None:
                entry.data = dict(data)
                changed = True
            if options is not None:
                entry.options = dict(options)
                changed = True
            if unique_id is not None:
                entry.unique_id = unique_id
                changed = True
            return changed

    class HomeAssistant:
        def __init__(self):
            self.config = types.SimpleNamespace(currency="SEK", language="en")
            self._time_change_listeners = []
            self.services = _FakeServiceRegistry()
            self.config_entries = _FakeConfigEntries()

        async def async_add_executor_job(self, func, *args):
            return func(*args)

        def async_create_task(self, coro):
            try:
                loop = asyncio.get_running_loop()
                return loop.create_task(coro)
            except RuntimeError:
                coro.close()
                return None

    core_mod.HomeAssistant = HomeAssistant  # type: ignore[attr-defined]
    core_mod.ServiceCall = ServiceCall  # type: ignore[attr-defined]
    core_mod.ServiceResponse = dict  # type: ignore[attr-defined]
    core_mod.SupportsResponse = SupportsResponse  # type: ignore[attr-defined]
    core_mod.callback = lambda fn: fn  # type: ignore[attr-defined]
    sys.modules["homeassistant.core"] = core_mod

    # homeassistant.data_entry_flow
    def_mod = types.ModuleType("homeassistant.data_entry_flow")

    class AbortFlow(Exception):
        def __init__(self, reason: str) -> None:
            super().__init__(reason)
            self.reason = reason

    def_mod.AbortFlow = AbortFlow  # type: ignore[attr-defined]
    sys.modules["homeassistant.data_entry_flow"] = def_mod

    # homeassistant.config_entries
    ce_mod = types.ModuleType("homeassistant.config_entries")

    class ConfigEntryState(StrEnum):
        LOADED = "loaded"
        NOT_LOADED = "not_loaded"

    class ConfigEntry:
        def __class_getitem__(cls, _item):
            return cls

        def async_create_background_task(
            self, hass, target, name: str, eager_start: bool = False
        ):
            try:
                loop = asyncio.get_running_loop()
                task = loop.create_task(target, name=name)
            except RuntimeError:
                target.close()
                return None
            bg_tasks = getattr(self, "_background_tasks", None)
            if bg_tasks is None:
                bg_tasks = set()
                self._background_tasks = bg_tasks
            bg_tasks.add(task)
            task.add_done_callback(bg_tasks.discard)
            return task

    class ConfigFlow:
        def __init_subclass__(cls, *, domain=None, **kwargs):
            super().__init_subclass__(**kwargs)
            cls.domain = domain

        def __init__(self):
            self.hass = None
            self.unique_id = None
            self._reauth_entry = None
            self._reconfigure_entry = None
            self._configured_unique_ids: set[str] = set()

        async def async_set_unique_id(self, unique_id):
            self.unique_id = unique_id

        def _async_current_ids(self, include_ignore: bool = True):
            return set(self._configured_unique_ids)

        def _abort_if_unique_id_configured(self):
            if (
                self.unique_id is not None
                and self.unique_id in self._configured_unique_ids
            ):
                raise AbortFlow("already_configured")
            return None

        def _get_reauth_entry(self):
            return self._reauth_entry

        def _get_reconfigure_entry(self):
            return self._reconfigure_entry

        def add_suggested_values_to_schema(self, data_schema, suggested_values):
            if not suggested_values:
                return data_schema
            vol_mod = sys.modules["voluptuous"]
            updated = {}
            for marker, validator in data_schema.items():
                key = getattr(marker, "schema", marker)
                if key in suggested_values and suggested_values[key] is not None:
                    new_marker = vol_mod.Required(
                        key,
                        default=getattr(marker, "default", None),
                        description={"suggested_value": suggested_values[key]},
                    )
                    updated[new_marker] = validator
                else:
                    updated[marker] = validator
            return updated

        def async_abort(self, *, reason):
            return {"type": "abort", "reason": reason}

        def async_update_reload_and_abort(
            self, entry, *, data_updates=None, reason="reauth_successful"
        ):
            if data_updates:
                entry.data = {**entry.data, **data_updates}
            return {
                "type": "abort",
                "reason": reason,
                "entry": entry,
                "data_updates": data_updates,
            }

        def async_show_form(
            self,
            *,
            step_id,
            data_schema,
            errors=None,
            description_placeholders=None,
        ):
            return {
                "type": "form",
                "step_id": step_id,
                "data_schema": data_schema,
                "errors": errors or {},
                "description_placeholders": description_placeholders or {},
            }

        def async_create_entry(self, *, title, data, options=None):
            return {
                "type": "create_entry",
                "title": title,
                "data": data,
                "options": options,
            }

    class OptionsFlow:
        config_entry = None

        def add_suggested_values_to_schema(self, data_schema, suggested_values):
            if not suggested_values:
                return data_schema
            vol_mod = sys.modules["voluptuous"]
            updated = {}
            for marker, validator in data_schema.items():
                key = getattr(marker, "schema", marker)
                if key in suggested_values and suggested_values[key] is not None:
                    new_marker = vol_mod.Required(
                        key,
                        default=getattr(marker, "default", None),
                        description={"suggested_value": suggested_values[key]},
                    )
                    updated[new_marker] = validator
                else:
                    updated[marker] = validator
            return updated

        def async_show_form(self, *, step_id, data_schema, errors=None):
            return {
                "type": "form",
                "step_id": step_id,
                "data_schema": data_schema,
                "errors": errors or {},
            }

        def async_create_entry(self, *, data, title=""):
            return {"type": "create_entry", "title": title, "data": data}

    class OptionsFlowWithReload(OptionsFlow):
        pass

    ce_mod.ConfigEntry = ConfigEntry  # type: ignore[attr-defined]
    ce_mod.ConfigEntryState = ConfigEntryState  # type: ignore[attr-defined]
    ce_mod.ConfigFlow = ConfigFlow  # type: ignore[attr-defined]
    ce_mod.ConfigFlowResult = dict  # type: ignore[attr-defined]
    ce_mod.OptionsFlow = OptionsFlow  # type: ignore[attr-defined]
    ce_mod.OptionsFlowWithReload = OptionsFlowWithReload  # type: ignore[attr-defined]
    sys.modules["homeassistant.config_entries"] = ce_mod

    # homeassistant.loader
    loader_mod = types.ModuleType("homeassistant.loader")

    async def _async_get_integration(hass, domain: str):
        version = getattr(hass, "_integration_version", "1.3.5")
        return types.SimpleNamespace(domain=domain, version=version)

    loader_mod.async_get_integration = _async_get_integration  # type: ignore[attr-defined]
    sys.modules["homeassistant.loader"] = loader_mod

    # homeassistant.exceptions
    exc_mod = types.ModuleType("homeassistant.exceptions")

    class HomeAssistantError(Exception):
        def __init__(
            self,
            *args,
            translation_domain: str | None = None,
            translation_key: str | None = None,
            translation_placeholders: dict | None = None,
        ) -> None:
            super().__init__(*args or ([translation_key] if translation_key else []))
            self.translation_domain = translation_domain
            self.translation_key = translation_key
            self.translation_placeholders = translation_placeholders

    class ServiceValidationError(HomeAssistantError):
        pass

    class ConfigEntryNotReady(HomeAssistantError):
        pass

    class ConfigEntryAuthFailed(HomeAssistantError):
        pass

    exc_mod.HomeAssistantError = HomeAssistantError  # type: ignore[attr-defined]
    exc_mod.ServiceValidationError = ServiceValidationError  # type: ignore[attr-defined]
    exc_mod.ConfigEntryNotReady = ConfigEntryNotReady  # type: ignore[attr-defined]
    exc_mod.ConfigEntryAuthFailed = ConfigEntryAuthFailed  # type: ignore[attr-defined]
    sys.modules["homeassistant.exceptions"] = exc_mod

    # homeassistant.util.dt
    dt_mod = types.ModuleType("homeassistant.util.dt")
    dt_mod.get_default_time_zone = lambda: STOCKHOLM  # type: ignore[attr-defined]
    dt_mod.now = lambda tz=None: datetime.now(tz or STOCKHOLM)  # type: ignore[attr-defined]

    async def _async_get_time_zone(time_zone_str: str):
        try:
            return ZoneInfo(time_zone_str)
        except (ZoneInfoNotFoundError, ValueError, KeyError):
            return None

    dt_mod.async_get_time_zone = _async_get_time_zone  # type: ignore[attr-defined]
    sys.modules["homeassistant.util.dt"] = dt_mod
    sys.modules["homeassistant.util"].dt = dt_mod  # type: ignore[attr-defined]

    # homeassistant.util.unit_conversion
    uc_mod = types.ModuleType("homeassistant.util.unit_conversion")

    class EnergyConverter:
        UNIT_CLASS = "energy"

    uc_mod.EnergyConverter = EnergyConverter  # type: ignore[attr-defined]
    sys.modules["homeassistant.util.unit_conversion"] = uc_mod

    # homeassistant.components.recorder
    rec_mod = sys.modules["homeassistant.components.recorder"]

    class _FakeRecorder:
        async def async_add_executor_job(self, func, *args):
            return func(*args)

    rec_mod.get_instance = lambda hass: _FakeRecorder()  # type: ignore[attr-defined]

    # homeassistant.components.recorder.models
    rec_models = types.ModuleType("homeassistant.components.recorder.models")

    class StatisticMeanType(IntEnum):
        NONE = 0
        ARITHMETIC = 1
        CIRCULAR = 2

    def StatisticData(**kwargs):
        return dict(kwargs)

    def StatisticMetaData(**kwargs):
        return dict(kwargs)

    rec_models.StatisticMeanType = StatisticMeanType  # type: ignore[attr-defined]
    rec_models.StatisticData = StatisticData  # type: ignore[attr-defined]
    rec_models.StatisticMetaData = StatisticMetaData  # type: ignore[attr-defined]
    sys.modules["homeassistant.components.recorder.models"] = rec_models

    # homeassistant.components.recorder.statistics
    rec_stats = types.ModuleType("homeassistant.components.recorder.statistics")
    rec_stats.async_add_external_statistics = MagicMock()  # type: ignore[attr-defined]
    rec_stats.get_last_statistics = MagicMock(return_value={})  # type: ignore[attr-defined]
    rec_stats.statistics_during_period = MagicMock(return_value={})  # type: ignore[attr-defined]
    sys.modules["homeassistant.components.recorder.statistics"] = rec_stats

    # homeassistant.helpers.update_coordinator
    uc_coord = types.ModuleType("homeassistant.helpers.update_coordinator")

    class UpdateFailed(HomeAssistantError):
        pass

    class DataUpdateCoordinator:
        def __class_getitem__(cls, _item):
            return cls

        def __init__(
            self, hass, logger, *, name, update_interval=None, config_entry=None
        ):
            self.hass = hass
            self.logger = logger
            self.name = name
            self.update_interval = update_interval
            self.config_entry = config_entry
            self.data = None
            self.last_update_success = True
            self._listeners = []

        def async_add_listener(self, update_callback):
            self._listeners.append(update_callback)

            def _remove():
                if update_callback in self._listeners:
                    self._listeners.remove(update_callback)

            return _remove

        def async_update_listeners(self):
            for update_callback in list(self._listeners):
                update_callback()

        async def async_request_refresh(self):
            return await self.async_refresh()

        async def async_refresh(self):
            try:
                self.data = await self._async_update_data()
            except UpdateFailed:
                self.last_update_success = False
                raise
            self.last_update_success = True
            return self.data

        async def async_config_entry_first_refresh(self):
            try:
                self.data = await self._async_update_data()
            except UpdateFailed as err:
                self.last_update_success = False
                raise ConfigEntryNotReady(str(err)) from err
            self.last_update_success = True
            return self.data

        async def async_shutdown(self):
            return None

    class CoordinatorEntity:
        def __class_getitem__(cls, _item):
            return cls

        def __init__(self, coordinator):
            self.coordinator = coordinator

        @property
        def available(self) -> bool:
            return bool(self.coordinator.last_update_success)

    uc_coord.UpdateFailed = UpdateFailed  # type: ignore[attr-defined]
    uc_coord.DataUpdateCoordinator = DataUpdateCoordinator  # type: ignore[attr-defined]
    uc_coord.CoordinatorEntity = CoordinatorEntity  # type: ignore[attr-defined]
    sys.modules["homeassistant.helpers.update_coordinator"] = uc_coord

    # homeassistant.components.sensor
    sensor_mod = sys.modules["homeassistant.components.sensor"]

    class SensorDeviceClass:
        ENERGY = "energy"
        ENUM = "enum"

    class SensorStateClass:
        MEASUREMENT = "measurement"
        TOTAL = "total"
        TOTAL_INCREASING = "total_increasing"

    from dataclasses import dataclass

    @dataclass(frozen=True, kw_only=True)
    class SensorEntityDescription:
        key: str
        translation_key: str | None = None
        device_class: str | None = None
        native_unit_of_measurement: str | None = None
        state_class: str | None = None
        options: list[str] | None = None
        suggested_display_precision: int | None = None
        entity_registry_enabled_default: bool = True

    class SensorEntity:
        entity_description: SensorEntityDescription | None = None
        _attr_name = None
        _attr_has_entity_name = False
        _attr_translation_key = None
        _attr_icon = None
        _attr_unique_id = None
        _attr_device_class = None
        _attr_native_unit_of_measurement = None
        _attr_options = None
        _attr_state_class = None
        _attr_suggested_display_precision = None
        _attr_native_value = None
        _attr_device_info = None
        _attr_entity_registry_enabled_default = True
        _entity_component_unrecorded_attributes = frozenset()
        _unrecorded_attributes = frozenset()
        _combined_unrecorded_attributes = frozenset()

        def __init_subclass__(cls, **kwargs):
            super().__init_subclass__(**kwargs)
            cls._combined_unrecorded_attributes = (
                cls._entity_component_unrecorded_attributes
                | cls._unrecorded_attributes
            )

        @property
        def entity_registry_enabled_default(self):
            if self.entity_description is not None:
                return self.entity_description.entity_registry_enabled_default
            return self._attr_entity_registry_enabled_default

        @property
        def name(self):
            return self._attr_name

        @property
        def has_entity_name(self):
            return self._attr_has_entity_name

        @property
        def translation_key(self):
            if self._attr_translation_key is not None:
                return self._attr_translation_key
            if self.entity_description is not None:
                return self.entity_description.translation_key
            return None

        @property
        def native_value(self):
            return self._attr_native_value

        @property
        def state_class(self):
            if self._attr_state_class is not None:
                return self._attr_state_class
            if self.entity_description is not None:
                return self.entity_description.state_class
            return None

        @property
        def device_class(self):
            if self._attr_device_class is not None:
                return self._attr_device_class
            if self.entity_description is not None:
                return self.entity_description.device_class
            return None

        @property
        def native_unit_of_measurement(self):
            if self._attr_native_unit_of_measurement is not None:
                return self._attr_native_unit_of_measurement
            if self.entity_description is not None:
                return self.entity_description.native_unit_of_measurement
            return None

        @property
        def options(self):
            if self._attr_options is not None:
                return self._attr_options
            if self.entity_description is not None:
                return self.entity_description.options
            return None

        @property
        def suggested_display_precision(self):
            if self._attr_suggested_display_precision is not None:
                return self._attr_suggested_display_precision
            if self.entity_description is not None:
                return self.entity_description.suggested_display_precision
            return None

        @property
        def unique_id(self):
            return self._attr_unique_id

    sensor_mod.SensorDeviceClass = SensorDeviceClass  # type: ignore[attr-defined]
    sensor_mod.SensorStateClass = SensorStateClass  # type: ignore[attr-defined]
    sensor_mod.SensorEntity = SensorEntity  # type: ignore[attr-defined]
    sensor_mod.SensorEntityDescription = SensorEntityDescription  # type: ignore[attr-defined]

    # homeassistant.helpers.device_registry & entity_platform & config_validation
    dr_mod = types.ModuleType("homeassistant.helpers.device_registry")

    class DeviceEntryType:
        SERVICE = "service"

    class DeviceInfo(dict):
        pass

    dr_mod.DeviceEntryType = DeviceEntryType  # type: ignore[attr-defined]
    dr_mod.DeviceInfo = DeviceInfo  # type: ignore[attr-defined]
    sys.modules["homeassistant.helpers.device_registry"] = dr_mod

    er_mod = types.ModuleType("homeassistant.helpers.entity_registry")

    class _FakeEntityRegistry:
        def __init__(self) -> None:
            self.entities: dict[str, object] = {}
            self.removed: list[str] = []

        def async_remove(self, entity_id: str) -> None:
            self.removed.append(entity_id)
            self.entities.pop(entity_id, None)

    def _get_entity_registry(hass):
        reg = getattr(hass, "_entity_registry", None)
        if reg is None:
            reg = _FakeEntityRegistry()
            hass._entity_registry = reg
        return reg

    def _entries_for_config_entry(registry, config_entry_id: str) -> list:
        return [
            ent
            for ent in list(registry.entities.values())
            if getattr(ent, "config_entry_id", None) == config_entry_id
        ]

    er_mod.async_get = _get_entity_registry  # type: ignore[attr-defined]
    er_mod.async_entries_for_config_entry = _entries_for_config_entry  # type: ignore[attr-defined]
    sys.modules["homeassistant.helpers.entity_registry"] = er_mod
    sys.modules["homeassistant.helpers"].entity_registry = er_mod  # type: ignore[attr-defined]

    httpx_helper_mod = types.ModuleType("homeassistant.helpers.httpx_client")

    def _get_async_client(hass, verify_ssl: bool = True):
        client = getattr(hass, "_httpx_client", None)
        if client is None:
            client = MagicMock()
            hass._httpx_client = client
        return client

    httpx_helper_mod.get_async_client = _get_async_client  # type: ignore[attr-defined]
    sys.modules["homeassistant.helpers.httpx_client"] = httpx_helper_mod
    sys.modules["homeassistant.helpers"].httpx_client = httpx_helper_mod  # type: ignore[attr-defined]

    ep_mod = types.ModuleType("homeassistant.helpers.entity_platform")
    ep_mod.AddEntitiesCallback = object  # type: ignore[attr-defined]
    sys.modules["homeassistant.helpers.entity_platform"] = ep_mod

    event_mod = types.ModuleType("homeassistant.helpers.event")

    def async_track_time_change(
        hass, action, *, hour=None, minute=None, second=None
    ):
        entry = (action, {"hour": hour, "minute": minute, "second": second})
        listeners = getattr(hass, "_time_change_listeners", None)
        if listeners is not None:
            listeners.append(entry)

        def _unsub():
            if listeners is not None and entry in listeners:
                listeners.remove(entry)

        return _unsub

    event_mod.async_track_time_change = async_track_time_change  # type: ignore[attr-defined]
    sys.modules["homeassistant.helpers.event"] = event_mod

    typing_mod = types.ModuleType("homeassistant.helpers.typing")
    typing_mod.ConfigType = dict  # type: ignore[attr-defined]
    sys.modules["homeassistant.helpers.typing"] = typing_mod

    cv_mod = types.ModuleType("homeassistant.helpers.config_validation")
    cv_mod.config_entry_only_config_schema = lambda domain: {"config_entry_only": domain}  # type: ignore[attr-defined]
    sys.modules["homeassistant.helpers.config_validation"] = cv_mod
    sys.modules["homeassistant.helpers"].config_validation = cv_mod  # type: ignore[attr-defined]

    # homeassistant.helpers.selector
    sel_mod = types.ModuleType("homeassistant.helpers.selector")

    class TextSelectorType:
        EMAIL = "email"
        PASSWORD = "password"
        TEXT = "text"

    class TextSelectorConfig:
        def __init__(self, *, type=TextSelectorType.TEXT, autocomplete=None):
            self.type = type
            self.autocomplete = autocomplete

    class TextSelector:
        def __init__(self, config=None):
            self.config = config or TextSelectorConfig()

    class SelectSelectorMode:
        DROPDOWN = "dropdown"
        LIST = "list"

    def SelectOptionDict(*, value: str, label: str) -> dict[str, str]:
        return {"value": value, "label": label}

    class SelectSelectorConfig:
        def __init__(self, *, options, mode=SelectSelectorMode.DROPDOWN):
            self.options = list(options)
            self.mode = mode

    class SelectSelector:
        def __init__(self, config):
            self.config = config

    class NumberSelectorMode:
        BOX = "box"
        SLIDER = "slider"

    class NumberSelectorConfig:
        def __init__(self, *, min=None, max=None, step=None, mode=None):
            self.min = min
            self.max = max
            self.step = step
            self.mode = mode

    class NumberSelector:
        def __init__(self, config):
            self.config = config

    class BooleanSelector:
        def __init__(self, config=None):
            self.config = config

    sel_mod.TextSelectorType = TextSelectorType  # type: ignore[attr-defined]
    sel_mod.TextSelectorConfig = TextSelectorConfig  # type: ignore[attr-defined]
    sel_mod.TextSelector = TextSelector  # type: ignore[attr-defined]
    sel_mod.SelectSelectorMode = SelectSelectorMode  # type: ignore[attr-defined]
    sel_mod.SelectOptionDict = SelectOptionDict  # type: ignore[attr-defined]
    sel_mod.SelectSelectorConfig = SelectSelectorConfig  # type: ignore[attr-defined]
    sel_mod.SelectSelector = SelectSelector  # type: ignore[attr-defined]
    sel_mod.NumberSelectorMode = NumberSelectorMode  # type: ignore[attr-defined]
    sel_mod.NumberSelectorConfig = NumberSelectorConfig  # type: ignore[attr-defined]
    sel_mod.NumberSelector = NumberSelector  # type: ignore[attr-defined]
    sel_mod.BooleanSelector = BooleanSelector  # type: ignore[attr-defined]
    sys.modules["homeassistant.helpers.selector"] = sel_mod

    if "voluptuous" not in sys.modules:
        vol_mod = types.ModuleType("voluptuous")

        class _Marker:
            def __init__(self, schema, default=None, description=None):
                self.schema = schema
                self.default = default
                self.description = description

            def __hash__(self):
                return hash((self.schema, self.default))

            def __eq__(self, other):
                return isinstance(other, _Marker) and (self.schema, self.default) == (
                    other.schema,
                    other.default,
                )

        vol_mod.Schema = lambda x: x  # type: ignore[attr-defined]
        vol_mod.Required = lambda x, **kw: _Marker(x, kw.get("default"), kw.get("description"))  # type: ignore[attr-defined]
        vol_mod.Optional = lambda x, **kw: _Marker(x, kw.get("default"), kw.get("description"))  # type: ignore[attr-defined]
        vol_mod.In = lambda container: ("in", container)  # type: ignore[attr-defined]
        vol_mod.Any = lambda *x: ("any", x)  # type: ignore[attr-defined]
        vol_mod.All = lambda *x: x  # type: ignore[attr-defined]
        vol_mod.Coerce = lambda x: x  # type: ignore[attr-defined]
        vol_mod.Range = lambda **kw: kw  # type: ignore[attr-defined]
        sys.modules["voluptuous"] = vol_mod


install_ha_stubs()
