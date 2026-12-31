"""Test setup: enable custom integrations; no configuration.yaml (the MQTT mock would otherwise read one)."""
from unittest.mock import patch

import pytest

pytest_plugins = "pytest_homeassistant_custom_component"


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(request):
    if "recorder_mock" in request.fixturenames:          # the recorder has to be set up before hass
        request.getfixturevalue("recorder_mock")
    request.getfixturevalue("enable_custom_integrations")
    yield


@pytest.fixture(autouse=True)
def no_configuration_yaml():
    with patch("homeassistant.config.async_hass_config_yaml", return_value={}):
        yield


@pytest.fixture
def expected_lingering_timers() -> bool:
    """HA's MQTT mock leaves its own periodic timer behind; the tests check our cleanup explicitly (_unload)."""
    return True
