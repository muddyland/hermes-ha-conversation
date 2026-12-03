"""Tests for the request context line: which satellite, device and area a request came from."""

from __future__ import annotations

import pytest
from homeassistant.components import conversation
from homeassistant.core import Context, HomeAssistant
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.hermes_conversation.const import DEFAULT_INSTRUCTIONS

from .fake_hermes import FakeHermes

ENTITY_ID = "conversation.hermes_agent"
SATELLITE = "assist_satellite.kitchen_voice_pe_assist_satellite"


@pytest.fixture
def satellite_entry(hass: HomeAssistant) -> MockConfigEntry:
    """The config entry of the integration that owns the satellite (ESPHome in real life)."""
    entry = MockConfigEntry(domain="esphome", title="Kitchen Voice PE")
    entry.add_to_hass(hass)
    return entry


@pytest.fixture
def kitchen(hass: HomeAssistant) -> ar.AreaEntry:
    """The Kitchen area."""
    return ar.async_get(hass).async_create("Kitchen")


@pytest.fixture
def satellite_device(hass: HomeAssistant, satellite_entry: MockConfigEntry) -> dr.DeviceEntry:
    """The satellite's device, without an area of its own."""
    return dr.async_get(hass).async_get_or_create(
        config_entry_id=satellite_entry.entry_id,
        identifiers={("esphome", "kitchen-voice-pe")},
        name="Kitchen Voice PE",
    )


def _register_satellite(
    hass: HomeAssistant,
    satellite_entry: MockConfigEntry,
    device: dr.DeviceEntry | None,
    *,
    area_id: str | None = None,
    friendly_name: str | None = "Kitchen HA Voice",
) -> None:
    entity_registry = er.async_get(hass)
    entity = entity_registry.async_get_or_create(
        "assist_satellite",
        "esphome",
        "kitchen-voice-pe-satellite",
        suggested_object_id="kitchen_voice_pe_assist_satellite",
        config_entry=satellite_entry,
        device_id=device.id if device else None,
        has_entity_name=True,
        original_name="Assist satellite",  # HA only lets entities with a name of their own have an area
    )
    assert entity.entity_id == SATELLITE
    if area_id:
        entity_registry.async_update_entity(SATELLITE, area_id=area_id)
    hass.states.async_set(SATELLITE, "idle", {"friendly_name": friendly_name} if friendly_name else {})


async def _converse(hass: HomeAssistant, **kwargs) -> None:
    await conversation.async_converse(hass, "What's the weather?", None, Context(), agent_id=ENTITY_ID, **kwargs)


async def test_satellite_with_name_area_and_device(
    hass: HomeAssistant,
    fake: FakeHermes,
    setup_entry: MockConfigEntry,
    satellite_entry: MockConfigEntry,
    satellite_device: dr.DeviceEntry,
    kitchen: ar.AreaEntry,
) -> None:
    """A voice request names the satellite entity, its friendly name, area, device and language."""
    _register_satellite(hass, satellite_entry, satellite_device, area_id=kitchen.id)
    await _converse(hass, satellite_id=SATELLITE, device_id=satellite_device.id, language="en")
    assert fake.requests[0]["instructions"] == (
        f"{DEFAULT_INSTRUCTIONS}\n\n"
        f'Request context: Home Assistant satellite {SATELLITE} ("Kitchen HA Voice"), area Kitchen, '
        "device Kitchen Voice PE, language en."
    )


async def test_text_request_without_satellite_or_device_gets_no_context(
    hass: HomeAssistant, fake: FakeHermes, setup_entry: MockConfigEntry
) -> None:
    """Typed in the Assist dialog (no satellite, no device): the instructions are left as they are."""
    await _converse(hass, language="en")
    assert fake.requests[0]["instructions"] == DEFAULT_INSTRUCTIONS


async def test_device_without_satellite_uses_the_device_area(
    hass: HomeAssistant,
    fake: FakeHermes,
    setup_entry: MockConfigEntry,
    satellite_device: dr.DeviceEntry,
    kitchen: ar.AreaEntry,
) -> None:
    """A request with only a device id (no satellite entity): the device's name and area are sent."""
    dr.async_get(hass).async_update_device(satellite_device.id, area_id=kitchen.id, name_by_user="Counter speaker")
    await _converse(hass, device_id=satellite_device.id, language="nl")
    assert fake.requests[0]["instructions"].endswith(
        "\n\nRequest context: area Kitchen, device Counter speaker, language nl."
    )


async def test_satellite_inherits_area_and_device_from_its_registry_entry(
    hass: HomeAssistant,
    fake: FakeHermes,
    setup_entry: MockConfigEntry,
    satellite_entry: MockConfigEntry,
    satellite_device: dr.DeviceEntry,
    kitchen: ar.AreaEntry,
) -> None:
    """Only a satellite id: its device comes from the entity registry, the area from that device."""
    dr.async_get(hass).async_update_device(satellite_device.id, area_id=kitchen.id)
    _register_satellite(hass, satellite_entry, satellite_device)
    await _converse(hass, satellite_id=SATELLITE, language="en")
    assert fake.requests[0]["instructions"].endswith(
        f'\n\nRequest context: Home Assistant satellite {SATELLITE} ("Kitchen HA Voice"), area Kitchen, '
        "device Kitchen Voice PE, language en."
    )


async def test_unknown_satellite_and_device_keep_only_what_is_known(
    hass: HomeAssistant, fake: FakeHermes, setup_entry: MockConfigEntry
) -> None:
    """A satellite id with no state or registry entry is still named; an unknown device id is left out."""
    await _converse(hass, satellite_id="assist_satellite.gone", device_id="no-such-device", language="en")
    assert fake.requests[0]["instructions"].endswith(
        "\n\nRequest context: Home Assistant satellite assist_satellite.gone, language en."
    )


async def test_device_that_resolves_to_nothing_gets_no_context(
    hass: HomeAssistant, fake: FakeHermes, setup_entry: MockConfigEntry
) -> None:
    """No satellite, and a device id that is unknown or has no name or area: no line with only a language."""
    untitled = MockConfigEntry(domain="esphome", title="")  # new devices are named after the entry title
    untitled.add_to_hass(hass)
    nameless = dr.async_get(hass).async_get_or_create(
        config_entry_id=untitled.entry_id, identifiers={("esphome", "nameless")}
    )
    assert not nameless.name
    await _converse(hass, device_id="no-such-device", language="en")
    await _converse(hass, device_id=nameless.id, language="en")
    assert [request["instructions"] for request in fake.requests] == [DEFAULT_INSTRUCTIONS, DEFAULT_INSTRUCTIONS]


async def test_send_context_off_sends_no_context(
    hass: HomeAssistant,
    fake: FakeHermes,
    config_entry: MockConfigEntry,
    satellite_entry: MockConfigEntry,
    satellite_device: dr.DeviceEntry,
    kitchen: ar.AreaEntry,
) -> None:
    """With the Send request context option off, a satellite request gets only the instructions."""
    hass.config_entries.async_update_entry(config_entry, options={**config_entry.options, "send_context": False})
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    _register_satellite(hass, satellite_entry, satellite_device, area_id=kitchen.id)
    await _converse(hass, satellite_id=SATELLITE, device_id=satellite_device.id, language="en")
    assert fake.requests[0]["instructions"] == DEFAULT_INSTRUCTIONS


async def test_context_comes_after_instructions_and_extra_system_prompt(
    hass: HomeAssistant,
    fake: FakeHermes,
    setup_entry: MockConfigEntry,
    satellite_entry: MockConfigEntry,
    satellite_device: dr.DeviceEntry,
    kitchen: ar.AreaEntry,
) -> None:
    """HA's extra system prompt (e.g. from assist_satellite.start_conversation) is kept, the context follows."""
    _register_satellite(hass, satellite_entry, satellite_device, area_id=kitchen.id, friendly_name=None)
    await _converse(
        hass,
        satellite_id=SATELLITE,
        device_id=satellite_device.id,
        language="en",
        extra_system_prompt="You asked whether the garage door should be closed.",
    )
    assert fake.requests[0]["instructions"] == (
        f"{DEFAULT_INSTRUCTIONS}\n\nYou asked whether the garage door should be closed.\n\n"
        f"Request context: Home Assistant satellite {SATELLITE}, area Kitchen, device Kitchen Voice PE, language en."
    )


async def test_satellite_entity_area_wins_over_its_device_area(
    hass: HomeAssistant,
    fake: FakeHermes,
    setup_entry: MockConfigEntry,
    satellite_entry: MockConfigEntry,
    satellite_device: dr.DeviceEntry,
    kitchen: ar.AreaEntry,
) -> None:
    """An area set on the satellite entity itself is where the user is, not the device's area."""
    hallway = ar.async_get(hass).async_create("Hallway")
    dr.async_get(hass).async_update_device(satellite_device.id, area_id=hallway.id)
    _register_satellite(hass, satellite_entry, satellite_device, area_id=kitchen.id)
    await _converse(hass, satellite_id=SATELLITE, device_id=satellite_device.id, language="en")
    assert ", area Kitchen, " in fake.requests[0]["instructions"]
