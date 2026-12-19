"""Fixtures: load the custom integration and mock the Bluetooth stack."""

import pytest


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    yield


@pytest.fixture(autouse=True)
def auto_mock_bluetooth(mock_bluetooth):
    yield
