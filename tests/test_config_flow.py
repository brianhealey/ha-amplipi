"""Setting up."""

from ipaddress import ip_address

from homeassistant.config_entries import SOURCE_USER, SOURCE_ZEROCONF
from homeassistant.const import CONF_HOST, CONF_PORT
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers.service_info.zeroconf import ZeroconfServiceInfo

from custom_components.amplipi.const import DOMAIN

from .conftest import UID


def found(host, port, uid=UID):
    return ZeroconfServiceInfo(
        ip_address=ip_address(host),
        ip_addresses=[ip_address(host)],
        port=port,
        hostname=f"amplipi-{uid}.local.",
        type="_amplipi._tcp.local.",
        name="amplipi._amplipi._tcp.local.",
        properties={"uid": uid} if uid else {},
    )


async def test_discovered_and_confirmed(hass, amplipi):
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_ZEROCONF},
        data=found(amplipi.host, amplipi.port),
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "confirm"
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == UID
    assert result["data"] == {CONF_HOST: amplipi.host, CONF_PORT: amplipi.port}


async def test_new_address_is_followed(hass, amplipi, entry):
    hass.config_entries.async_update_entry(
        entry, data={CONF_HOST: "10.0.0.9", CONF_PORT: 80}
    )
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_ZEROCONF},
        data=found(amplipi.host, amplipi.port),
    )
    assert result["reason"] == "already_configured"
    assert entry.data == {CONF_HOST: amplipi.host, CONF_PORT: amplipi.port}


async def test_discovery_of_something_else(hass, amplipi):
    for info in (
        found(amplipi.host, amplipi.port, ""),
        found(amplipi.host, amplipi.port, "other"),
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": SOURCE_ZEROCONF}, data=info
        )
        assert result["type"] is FlowResultType.ABORT
        assert result["reason"] == "not_amplipi"


async def test_typed_address_with_errors_first(hass, amplipi, unused_tcp_port):
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: "127.0.0.1", CONF_PORT: unused_tcp_port}
    )
    assert result["errors"] == {"base": "cannot_connect"}

    good = {CONF_HOST: amplipi.host, CONF_PORT: amplipi.port}
    uid = amplipi.state["info"].pop("uid")
    result = await hass.config_entries.flow.async_configure(result["flow_id"], good)
    assert result["errors"] == {"base": "not_amplipi"}

    amplipi.state["info"]["uid"] = uid
    result = await hass.config_entries.flow.async_configure(result["flow_id"], good)
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_reconfigure_refuses_another_unit(hass, amplipi, setup):
    good = {CONF_HOST: amplipi.host, CONF_PORT: amplipi.port}
    result = await setup.start_reconfigure_flow(hass)
    amplipi.state["info"]["uid"] = "another"
    result = await hass.config_entries.flow.async_configure(result["flow_id"], good)
    assert result["reason"] == "different_amplipi"

    amplipi.state["info"]["uid"] = UID
    result = await setup.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], good)
    assert result["reason"] == "reconfigure_successful"
    await hass.async_block_till_done()
