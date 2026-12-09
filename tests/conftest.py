"""Shared fixtures for the Hermes Conversation tests."""

# pytest-homeassistant-custom-component (phacc) has no release for Home Assistant 2026.12 yet; the
# newest one (0.13.375, built from HA 2026.10.4) is installed with --no-deps. Its plugin module is
# loaded here instead of through its entry point so these few lines can run first:
# - phacc patches JSON/recorder/time before any other HA import, so keep its import order;
# - HA 2026.12 moved `_clear_logger_overwrites` to `homeassistant.components.logger.helpers`.
from pytest_homeassistant_custom_component import patch_json  # noqa: F401  isort:skip
from pytest_homeassistant_custom_component import patch_recorder  # noqa: F401  isort:skip
from pytest_homeassistant_custom_component import patch_time  # noqa: F401  isort:skip

import homeassistant.components.logger as ha_logger  # noqa: E402

if not hasattr(ha_logger, "_clear_logger_overwrites"):  # pragma: no branch
    from homeassistant.components.logger.helpers import _clear_logger_overwrites  # noqa: E402

    ha_logger._clear_logger_overwrites = _clear_logger_overwrites

pytest_plugins = ["pytest_homeassistant_custom_component.plugins"]

import pytest  # noqa: E402
from homeassistant.const import CONF_API_KEY, CONF_MODEL, CONF_URL, CONF_VERIFY_SSL  # noqa: E402
from homeassistant.core import HomeAssistant  # noqa: E402
from homeassistant.setup import async_setup_component  # noqa: E402
from pytest_homeassistant_custom_component.common import MockConfigEntry  # noqa: E402

from custom_components.hermes_conversation.const import DEFAULT_OPTIONS, DOMAIN, SUBENTRY_CONVERSATION  # noqa: E402

from .fake_hermes import API_KEY, FakeHermes  # noqa: E402


@pytest.fixture
async def fake(socket_enabled: None, aiohttp_server) -> FakeHermes:
    """A fake Hermes API server listening on localhost; ``fake.url`` ends in ``/v1``."""
    hermes = FakeHermes()
    server = await aiohttp_server(hermes.app())
    hermes.url = str(server.make_url("/v1"))
    return hermes


@pytest.fixture(autouse=True)
async def auto_enable_custom_integrations(hass: HomeAssistant, enable_custom_integrations: None) -> None:
    """Load custom_components/hermes_conversation; the conversation component needs `homeassistant`."""
    assert await async_setup_component(hass, "homeassistant", {})


AGENT_ID = "agent-1"


def agent_subentry(title: str = "hermes-agent", subentry_id: str = AGENT_ID, **settings) -> dict:
    """Subentry data for one conversation agent with the default settings, changed by ``settings``."""
    return {
        "data": {**DEFAULT_OPTIONS, **settings},
        "subentry_id": subentry_id,
        "subentry_type": SUBENTRY_CONVERSATION,
        "title": title,
        "unique_id": None,
    }


def update_agent(hass: HomeAssistant, entry: MockConfigEntry, subentry_id: str = AGENT_ID, **settings) -> None:
    """Change settings of an agent, as its settings form does."""
    subentry = entry.subentries[subentry_id]
    hass.config_entries.async_update_subentry(entry, subentry, data={**subentry.data, **settings})


@pytest.fixture
def config_entry(hass: HomeAssistant, fake: FakeHermes) -> MockConfigEntry:
    """A config entry for the fake server with one agent, added to hass (not set up)."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="hermes-agent",
        unique_id=fake.url,
        version=2,
        data={CONF_URL: fake.url, CONF_API_KEY: API_KEY, CONF_VERIFY_SSL: True, CONF_MODEL: "hermes-agent"},
        subentries_data=[agent_subentry()],
    )
    entry.add_to_hass(hass)
    return entry


@pytest.fixture
async def setup_entry(hass: HomeAssistant, config_entry: MockConfigEntry) -> MockConfigEntry:
    """The config entry, set up."""
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    return config_entry
